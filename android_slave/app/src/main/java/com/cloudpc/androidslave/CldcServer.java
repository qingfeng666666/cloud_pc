package com.cloudpc.androidslave;

import android.util.Base64;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.PushbackInputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Semaphore;

/** CLDC v1 listener. Remote execution remains unsupported on Android. */
final class CldcServer implements AutoCloseable {
    private static final java.util.concurrent.atomic.AtomicLong connectionSequence = new java.util.concurrent.atomic.AtomicLong();
    private static final String TAG = "CloudAndroidSlave";
    private static final int MAX_JSON = 2 * 1024 * 1024;
    private final InetAddress bindAddress;
    private final int port;
    private final File root;
    private final String name;
    private final Set<String> allowedHosts = new java.util.HashSet<>();
    private final ExecutorService clients = Executors.newFixedThreadPool(4);
    private final Semaphore clientSlots = new Semaphore(4);
    private final ExecutorService prefaces = Executors.newFixedThreadPool(4);
    private final Semaphore prefaceSlots = new Semaphore(16);
    private final ExecutorService dataClients = Executors.newFixedThreadPool(4);
    private final Semaphore dataSlots = new Semaphore(4);
    private final ExecutorService preparations = Executors.newFixedThreadPool(2);
    private final Semaphore preparationSlots = new Semaphore(4);
    private final BinaryChannel binary;
    private final PeerTransport peerTransport;
    private final RemoteVideoRelay remoteVideo = new RemoteVideoRelay();
    private static final ThreadLocal<String> requestId = new ThreadLocal<>();
    private final Set<Socket> activeSockets = Collections.newSetFromMap(new ConcurrentHashMap<>());
    private volatile ServerSocket listener;
    private final LocalManagementServer management;

    private final android.content.Context context;
    CldcServer(android.content.Context context, InetAddress bindAddress, int port, File root, File cacheDir,
               String name) throws IOException {
        this.context = context;
        this.bindAddress = bindAddress;
        this.port = port;
        this.root = root.getCanonicalFile();
        this.name = name;
        try {
            JsonSettings policy=new JsonSettings(context,"slave.json",new JSONObject(),null);
            allowedHosts.addAll(HostAccessConfig.effective(policy.getArray("host_ips"),policy.getArray("relay_ips")));
        } catch (Exception error) { throw new IOException("Cannot load host IP policy",error); }
        if (!this.root.isDirectory() && !this.root.mkdirs()) throw new IOException("无法创建共享目录");
        this.management = new LocalManagementServer(context, this.root, port);
        try {
            JSONArray configured = new JsonSettings(context,"slave.json",new JSONObject(),null).getArray("binary_devices");
            java.util.List<String> devices = new java.util.ArrayList<>();
            for (int i = 0; i < configured.length(); i++) devices.add(configured.getString(i));
            binary = new BinaryChannel(this.root, devices, SlaveRuntimeLog::record);
        } catch (Exception error) { throw new IOException("Cannot load binary_devices policy", error); }
        peerTransport=new PeerTransport(binary,new PeerNetwork(context,port));
    }

    void start() throws IOException {
        listener = new ServerSocket(port, 8, bindAddress);
        try { management.start(); }
        catch (IOException ex) { listener.close(); throw ex; }
        Thread acceptor = new Thread(() -> {
            while (!listener.isClosed()) {
                try {
                    Socket socket = listener.accept();
                    if (!allowedHosts.contains(socket.getInetAddress().getHostAddress())&&!peerTransport.permits(socket.getInetAddress().getHostAddress())) {
                        SlaveRuntimeLog.record("peer_rejected", "ip="+socket.getInetAddress().getHostAddress()+" policy=source_ip",null);
                        socket.close(); continue;
                    }
                    if (!prefaceSlots.tryAcquire()) { socket.close(); continue; }
                    socket.setSoTimeout(5_000);
                    activeSockets.add(socket);
                    try { prefaces.execute(() -> { try { classify(socket); } finally { prefaceSlots.release(); } }); }
                    catch (java.util.concurrent.RejectedExecutionException stopped) {
                        activeSockets.remove(socket); socket.close(); prefaceSlots.release();
                    }
                } catch (IOException error) {
                    if (!listener.isClosed()) {
                        Log.w(TAG, "accept", error);
                        SlaveRuntimeLog.record("accept_failed", "port=" + port, error);
                    }
                }
            }
        }, "cldc-accept");
        acceptor.setDaemon(true);
        acceptor.start();
        Log.i(TAG, "CLDC listening on " + bindAddress.getHostAddress() + ":" + port);
        SlaveRuntimeLog.record("cldc_listening", bindAddress.getHostAddress() + ":" + port, null);
    }

    private void classify(Socket socket) {
        Semaphore slot = null;
        try {
            PushbackInputStream prefix = new PushbackInputStream(new BufferedInputStream(socket.getInputStream()), 4);
            DataInputStream in = new DataInputStream(prefix);
            int magic = in.readInt();
            prefix.unread(new byte[]{(byte)(magic >>> 24), (byte)(magic >>> 16), (byte)(magic >>> 8), (byte)magic});
            DataOutputStream out = new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
            boolean peerData=magic==PeerTransport.MAGIC;
            if(!peerData&&!allowedHosts.contains(socket.getInetAddress().getHostAddress()))throw new IOException("Peer grant permits CLDP only");
            boolean data = magic == BinaryChannel.MAGIC||peerData;
            if (!data && magic != BinaryChannel.CONTROL) throw new IOException("Invalid transport preface");
            slot = data ? dataSlots : clientSlots;
            if (!slot.tryAcquire()) throw new IOException("Transport connection capacity reached");
            final Semaphore held = slot;
            try {
                (data ? dataClients : clients).execute(() -> {
                    try { if(peerData)peerTransport.handle(socket,in,out);else if (data) binary.handle(socket, in, out); else serve(socket, in, out); }
                    finally { activeSockets.remove(socket); held.release(); }
                });
            } catch (RuntimeException stopped) { held.release(); throw stopped; }
        } catch (Exception error) {
            SlaveRuntimeLog.record("transport_preface_failed", "ip=" + socket.getInetAddress().getHostAddress(), error);
            activeSockets.remove(socket);
            try { socket.close(); } catch (IOException ignored) { }
        }
    }

    private void prepareBinary(Frame frame, Socket socket, DataOutputStream out) throws Exception {
        final String rid = frame.payload.optString("request_id", "");
        if (!preparationSlots.tryAcquire()) {
            send(out, 0x0881, new JSONObject().put("ok", false).put("error", "Binary preparation capacity reached").put("request_id", rid));
            return;
        }
        try {
            preparations.execute(() -> {
                try {
                    JSONObject result;
                    try { result = binary.prepare(frame.payload, socket, socket.getInetAddress().getHostAddress()); }
                    catch (Exception error) {
                        result = new JSONObject();
                        try { result.put("ok", false).put("error", error.getMessage()); } catch (Exception ignored) { }
                    }
                    result.put("request_id", rid); send(out, 0x0881, result);
                } catch (Exception error) { SlaveRuntimeLog.record("binary_prepare_failed", "request_id=" + rid, error); }
                finally { preparationSlots.release(); }
            });
        } catch (RuntimeException stopped) { preparationSlots.release(); throw stopped; }
    }

    private void preparePeer(Frame frame,Socket socket,DataOutputStream out)throws Exception {
        String rid=frame.payload.optString("_request_id","");
        if(!preparationSlots.tryAcquire()){
            send(out,0x0B81,new JSONObject().put("ok",false).put("error","Peer request capacity reached").put("_request_id",rid));return;
        }
        try{preparations.execute(()->{
            try{
                JSONObject result;
                try{result=peerTransport.control(frame.payload,socket);}
                catch(Exception error){result=new JSONObject().put("ok",false).put("error",error.getClass().getSimpleName()+": "+error.getMessage());}
                result.put("_request_id",rid);send(out,0x0B81,result);
                SlaveRuntimeLog.record("peer_control","operation="+frame.payload.optString("operation")+" ok="+result.optBoolean("ok"),null);
            }catch(Exception error){SlaveRuntimeLog.record("peer_control_failed","request_id="+rid,null);}
            finally{preparationSlots.release();}
        });}catch(RuntimeException stopped){preparationSlots.release();throw stopped;}
    }

    private void serve(Socket socket, DataInputStream in, DataOutputStream out) {
        String peer = socket.getInetAddress().getHostAddress();
        String connection = "ip=" + peer + " connection=" + android.os.Process.myPid() + "-" + connectionSequence.incrementAndGet()
            + " remote_port=" + socket.getPort() + " local=" + socket.getLocalSocketAddress();
        long lastReceive = android.os.SystemClock.elapsedRealtime();
        long heartbeatCount = 0;
        SlaveRuntimeLog.record("peer_accepted", connection, null);
        try (socket; in; out) {
            Frame first = read(in);
            if (first.type != 0x0001) {
                send(out, 0x0fff, error("BAD_HANDSHAKE", "Expected handshake request"));
                return;
            }
            boolean hostRole=first.payload.has("role") ? "host".equals(first.payload.optString("role"))
                : "Host".equals(first.payload.optString("host_name"));
            if (!hostRole) throw new SecurityException("Expected host role");
            send(out, 0x0002, new JSONObject().put("slave_name", name).put("message", "connected")
                    .put("app_version", BuildConfig.VERSION_NAME)
                    .put("host_policy","source_ip")
                    .put("directory_access",new JSONObject().put("shared_root",root.getPath())
                        .put("read_scope","shared_root").put("read_roots",new JSONArray().put(root.getPath()))
                        .put("write_roots",new JSONArray().put(root.getPath())).put("write_scope","file_interfaces")
                        .put("exec_supported",false).put("exec_scope","unsupported").put("exec_directory_restricted",false))
                    .put("capabilities", new JSONArray().put("management_bridge_v1").put("management_push_v1").put("request_id_v1").put("host_ip_allowlist_v1").put("directory_access_v1")
                        .put("binary_transfer_v1").put("tcp_tunnel_v1").put("remote_video_receiver_v1").put("remote_input_stream_v1").put("hotspot_peer_v1")));
            binary.register(socket);peerTransport.register(socket);
            socket.setSoTimeout(30_000);
            JSONArray hostCaps = first.payload.optJSONArray("capabilities");
            boolean push = false;
            if (hostCaps != null) for (int i = 0; i < hostCaps.length(); i++)
                if ("management_push_v1".equals(hostCaps.optString(i))) push = true;
            if ("Host".equals(first.payload.optString("host_name")) && push)
                management.connected(socket, request -> send(out, 0x0607, request),first.payload.optString("host_address",null));
            lastReceive = android.os.SystemClock.elapsedRealtime();
            SlaveRuntimeLog.record("handshake_complete", connection, null);
            SlaveRuntimeLog.runtimeState("handshake");
            while (!socket.isClosed()) {
                Frame frame = read(in);
                long receive = android.os.SystemClock.elapsedRealtime();
                long gap = receive - lastReceive;
                lastReceive = receive;
                if (frame.type == 0x00ff) return;
                requestId.set(frame.payload.optString("_request_id", null));
                try {
                    if (frame.type == 0x0003) {
                        heartbeatCount++;
                        SlaveRuntimeLog.record("heartbeat_received", connection + " count=" + heartbeatCount
                            + " receive_gap_ms=" + gap + " echo=" + frame.payload.opt("echo"), null);
                    }
                    if (frame.type == 0x0B01) preparePeer(frame,socket,out);
                    else if (frame.type == 0x0801) prepareBinary(frame, socket, out);
                    else dispatch(frame, out, socket);
                    if (frame.type == 0x0003)
                        SlaveRuntimeLog.record("heartbeat_reply_sent", connection + " count=" + heartbeatCount
                            + " reply_ms=" + (android.os.SystemClock.elapsedRealtime() - receive)
                            + " echo=" + frame.payload.opt("echo"), null);
                }
                catch (Exception error) {
                    Log.w(TAG, "CLDC request type=" + frame.type, error);
                    SlaveRuntimeLog.record("request_failed", connection + " type=" + frame.type, error);
                    send(out, 0x0fff, error("REQUEST_FAILED", error.getMessage()));
                }
                finally { requestId.remove(); }
            }
        } catch (IOException error) {
            Log.i(TAG, "CLDC peer disconnected: " + error.getMessage());
            SlaveRuntimeLog.record("peer_io_closed", connection + " since_receive_ms="
                + (android.os.SystemClock.elapsedRealtime() - lastReceive) + " heartbeats=" + heartbeatCount, error);
        } catch (Exception error) {
            Log.e(TAG, "CLDC connection", error);
            SlaveRuntimeLog.record("peer_failed", connection, error);
        } finally {
            remoteVideo.stop(socket, "");
            peerTransport.revoke(socket);
            binary.revoke(socket);
            activeSockets.remove(socket);
            management.disconnected(socket);
            SlaveRuntimeLog.record("peer_disconnected", connection, null);
        }
    }

    private void dispatch(Frame frame, DataOutputStream out, Object owner) throws Exception {
        JSONObject request = frame.payload;
        String path = request.optString("path", "/");
        switch (frame.type) {
            case 0x0A01:
                if ("receive".equals(request.optString("action"))) {
                    JSONObject receiver=remoteVideo.start(owner,request.getString("session_id"));
                    binary.allowLocalVideo(owner,receiver.getInt("port"));send(out,0x0A81,receiver);
                } else if ("receive_stop".equals(request.optString("action"))) {
                    remoteVideo.stop(owner,request.getString("session_id"));binary.clearLocalVideo(owner);
                    send(out,0x0A81,new JSONObject().put("ok",true));
                } else throw new IOException("Unsupported remote receiver operation");
                break;
            case 0x0003:
                send(out, 0x0003, new JSONObject().put("echo", request.opt("echo")));
                break;
            case 0x0101:
                File dir = safePath(path);
                if (!dir.isDirectory()) throw new IOException("Not a directory: " + path);
                JSONArray entries = new JSONArray();
                File[] files = dir.listFiles();
                if (files == null) throw new IOException("Cannot list: " + path);
                Arrays.sort(files, Comparator.comparing(File::isFile).thenComparing(File::getName));
                for (File file : files) entries.put(metadata(file));
                send(out, 0x0181, new JSONObject().put("path", path).put("entries", entries));
                break;
            case 0x0104:
                File target = safePath(path);
                if (!target.exists()) throw new IOException("Not found: " + path);
                JSONObject stat = metadata(target).put("path", path).put("ctime", target.lastModified() / 1000);
                send(out, 0x0185, stat);
                break;
            case 0x0102:
                download(path, safePath(path), out);
                break;
            case 0x0108:
                mutate(request, out);
                break;
            case 0x0901:
                send(out,0x0981,LocalTransport.request(request,
                    new JsonSettings(context,"slave.json",new JSONObject(),null).getArray("local_services")));
                break;
            case 0x0606:
                management.resolve(request);
                send(out, 0x0686, new JSONObject().put("ok", true));
                break;
            case 0x0605:
                JSONObject diagnostic = new JSONObject().put("ok", true)
                    .put("app_version", BuildConfig.VERSION_NAME).put("slave_runtime_log", "slave_runtime.log");
                JsonSettings policy=new JsonSettings(context,"slave.json",new JSONObject(),null);
                diagnostic.put("host_ips",policy.getArray("host_ips")).put("relay_ips",policy.getArray("relay_ips"))
                    .put("effective_source_ips",new JSONArray(new java.util.TreeSet<>(allowedHosts)));
                try {
                    android.os.Bundle logs = context.getContentResolver().call(
                        android.net.Uri.parse("content://com.cloudpc.management.logs"), "logs", null, null);
                    if (logs == null || logs.containsKey("error"))
                        throw new IOException(logs == null ? "No log provider result" : logs.getString("error"));
                    byte[] bytes = logs.getString("text", "").getBytes(StandardCharsets.UTF_8);
                    File logTarget = new File(root, "management_ui.log");
                    File temporary = File.createTempFile(".management_ui_", ".tmp", root);
                    try {
                        try (FileOutputStream file = new FileOutputStream(temporary)) { file.write(bytes); }
                        Files.move(temporary.toPath(), logTarget.toPath(), StandardCopyOption.REPLACE_EXISTING);
                    } finally { if (temporary.exists()) temporary.delete(); }
                    diagnostic.put("management_ui_log", "management_ui.log").put("management_ui_log_bytes", bytes.length);
                } catch (Exception ex) { diagnostic.put("management_ui_log_error", ex.toString()); }
                diagnostic.put("management", request.optBoolean("local_management_probe", false)
                    ? management.selfProbe() : management.diagnostics());
                send(out, 0x0685, diagnostic);
                break;
            default:
                send(out, 0x0fff, error("UNSUPPORTED_ON_ANDROID",
                        "Android slave does not support this CLDC message type"));
        }
    }

    private JSONObject metadata(File file) throws Exception {
        return new JSONObject().put("name", file.getName()).put("size", file.length())
                .put("type", file.isDirectory() ? "dir" : "file")
                .put("mtime", file.lastModified() / 1000);
    }

    private void download(String path, File file, DataOutputStream out) throws Exception {
        if (!file.isFile()) throw new IOException("Not a file: " + path);
        long size = file.length();
        long modified = file.lastModified();
        if (size > 8 * 1024 * 1024) throw new IOException("JSON download limit is 8 MiB; use binary transfer");
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        int total = (int) Math.max(1, (size + 65535) / 65536);
        if (total > 65536) throw new IOException("File too large for this protocol implementation");
        try (FileInputStream input = new FileInputStream(file)) {
            byte[] buffer = new byte[65536];
            for (int i = 0; i < total; i++) {
                int count = input.read(buffer);
                if (count < 0) count = 0;
                digest.update(buffer, 0, count);
                send(out, 0x0182, new JSONObject().put("path", path).put("chunk", i)
                        .put("total", total).put("size", count)
                        .put("data", Base64.encodeToString(buffer, 0, count, Base64.NO_WRAP)));
            }
        }
        if (file.length() != size || file.lastModified() != modified) throw new IOException("Source changed during download");
        StringBuilder sha = new StringBuilder();
        for (byte b : digest.digest()) sha.append(String.format(java.util.Locale.ROOT, "%02x", b & 255));
        send(out, 0x0183, new JSONObject().put("path", path).put("total_chunks", total)
                .put("total_size", size).put("sha256", sha.toString()));
    }

    private void mutate(JSONObject request, DataOutputStream out) throws Exception {
        String path = request.optString("path", "");
        if (path.isEmpty()) throw new IOException("path is required");
        File file = safePath(path);
        if (file.equals(root)) throw new IOException("Cannot mutate root");
        String operation = request.optString("operation", "");
        switch (operation) {
            case "mkdir":
                if (!file.mkdir()) throw new IOException("mkdir failed");
                break;
            case "delete":
                if (!file.delete()) throw new IOException("delete failed or directory not empty");
                break;
            case "rename":
                String newName = request.optString("new_name", "");
                if (newName.isEmpty() || newName.contains("/") || newName.contains("\\"))
                    throw new IOException("new_name must be one filename");
                File destination = safePath(new File(file.getParentFile(), newName).getPath());
                if (destination.exists() || !file.renameTo(destination)) throw new IOException("rename failed");
                break;
            case "write_chunk":
                if (request.optInt("chunk", -1) != 0 || request.optInt("total", -1) != 1)
                    throw new IOException("MVP accepts one chunk per file (<=1 MiB)");
                byte[] bytes = Base64.decode(request.getString("data"), Base64.DEFAULT);
                if (bytes.length > 1024 * 1024) throw new IOException("chunk exceeds 1 MiB");
                String sha256 = request.optString("sha256", "");
                String actual = hex(MessageDigest.getInstance("SHA-256").digest(bytes));
                if (!sha256.isEmpty() && !sha256.equalsIgnoreCase(actual)) throw new IOException("SHA-256 mismatch");
                File temp = File.createTempFile(".cloud_mutate_", ".tmp", root);
                try {
                    try (FileOutputStream output = new FileOutputStream(temp)) { output.write(bytes); }
                    if (!file.getParentFile().isDirectory() && !file.getParentFile().mkdirs())
                        throw new IOException("Cannot create parent directory");
                    Files.move(temp.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING);
                } finally { if (temp.exists()) temp.delete(); }
                send(out, 0x0187, new JSONObject().put("operation", "write")
                        .put("path", path).put("status", "ok").put("sha256", actual));
                return;
            default:
                throw new IOException("Unsupported mutation operation");
        }
        send(out, 0x0187, new JSONObject().put("operation", operation)
                .put("path", path).put("status", "ok"));
    }

    private File safePath(String path) throws IOException {
        String relative = path == null ? "" : path.replace('\\', '/');
        while (relative.startsWith("/")) relative = relative.substring(1);
        File candidate = new File(root, relative).getCanonicalFile();
        if (!candidate.equals(root) && !candidate.getPath().startsWith(root.getPath() + File.separator))
            throw new IOException("Path outside shared root");
        return candidate;
    }

    private static String hex(byte[] bytes) {
        StringBuilder text = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) text.append(String.format("%02x", value & 255));
        return text.toString();
    }

    private static JSONObject error(String code, String message) throws Exception {
        return new JSONObject().put("code", code).put("message", message == null ? "" : message);
    }

    private static Frame read(DataInputStream in) throws Exception {
        byte[] magic = new byte[4];
        in.readFully(magic);
        if (!Arrays.equals(magic, new byte[]{'C', 'L', 'D', 'C'})) throw new IOException("Bad CLDC magic");
        int version = in.readUnsignedShort();
        int type = in.readUnsignedShort();
        int size = in.readInt();
        if (version != 1 || size < 0 || size > MAX_JSON) throw new IOException("Invalid CLDC frame");
        byte[] json = new byte[size];
        in.readFully(json);
        return new Frame(type, size == 0 ? new JSONObject() :
                new JSONObject(new String(json, StandardCharsets.UTF_8)));
    }

    private static void send(DataOutputStream out, int type, JSONObject payload) throws Exception {
        String rid = requestId.get();
        if (rid != null) payload.put("_request_id", rid);
        byte[] json = payload.toString().getBytes(StandardCharsets.UTF_8);
        if (json.length > MAX_JSON) throw new IOException("Response too large");
        synchronized (out) {
            out.write(new byte[]{'C', 'L', 'D', 'C'});
            out.writeShort(1);
            out.writeShort(type);
            out.writeInt(json.length);
            out.write(json);
            out.flush();
        }
    }

    @Override public void close() {
        SlaveRuntimeLog.record("cldc_close", "port=" + port, null);
        management.close();
        binary.close();
        try { if (listener != null) listener.close(); }
        catch (IOException error) { Log.w(TAG, "close", error); }
        for (Socket socket : activeSockets) {
            try { socket.close(); }
            catch (IOException error) { Log.w(TAG, "close client", error); }
        }
        clients.shutdownNow();
        prefaces.shutdownNow(); dataClients.shutdownNow(); preparations.shutdownNow();
    }

    private static final class Frame {
        final int type;
        final JSONObject payload;
        Frame(int type, JSONObject payload) { this.type = type; this.payload = payload; }
    }
}
