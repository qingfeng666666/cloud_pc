package com.cloudpc.androidslave;

import org.json.JSONArray;
import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.*;
import java.util.concurrent.*;

/** CLDB v1. Android-independent wire implementation, also exercised on the JVM. */
final class BinaryChannel implements AutoCloseable {
    static final int MAGIC = 0x434c4442, CONTROL = 0x434c4443, CHUNK = 256 * 1024;
    private static final long MAX_FILE = 1L << 40;
    interface Logger { void record(String event, String detail, Throwable error); }
    private static ScheduledThreadPoolExecutor scheduler(String name) {
        ScheduledThreadPoolExecutor executor = new ScheduledThreadPoolExecutor(1, r -> {
            Thread t = new Thread(r, name); t.setDaemon(true); return t;
        });
        executor.setRemoveOnCancelPolicy(true);
        return executor;
    }
    private static final ScheduledExecutorService DEADLINES = scheduler("cldb-deadline");
    private static final ScheduledExecutorService KEEPALIVES = scheduler("cldb-heartbeat");
    private static final class Grant {
        Object owner; String peer, path; long expires; JSONObject body, info;
        final Set<Socket> links = ConcurrentHashMap.newKeySet();
    }
    private static final class Frame {
        int type; long offset; byte[] data;
        Frame(int type, long offset, byte[] data) { this.type = type; this.offset = offset; this.data = data; }
    }
    private final File root;
    private final Set<String> devices = new HashSet<>();
    private final Map<Object,Set<String>> localVideoDevices = new HashMap<>();
    synchronized void allowLocalVideo(Object owner,int port) throws IOException {
        requireSession(owner);
        localVideoDevices.computeIfAbsent(owner,k->new HashSet<>()).add(endpoint("127.0.0.1",port));
    }
    synchronized void clearLocalVideo(Object owner) { localVideoDevices.remove(owner); }
    private final Set<Object> sessions = new HashSet<>();
    private final Map<String, Grant> tickets = new HashMap<>();
    private final Map<Socket, Grant> active = new HashMap<>();
    private final Map<Object, Integer> preparing = new HashMap<>();
    private final SecureRandom random = new SecureRandom();
    private final Logger logger;
    private final long tunnelIdleMs;
    private boolean closed;

    BinaryChannel(File root, Collection<String> devices, Logger logger) throws IOException {
        this(root, devices, logger, 45_000);
    }
    BinaryChannel(File root, Collection<String> devices, Logger logger, long tunnelIdleMs) throws IOException {
        this.root = root.getCanonicalFile(); this.logger = logger; this.tunnelIdleMs = tunnelIdleMs;
        for (String item : devices) {
            int colon = item.lastIndexOf(':');
            if (colon < 1) throw new IOException("Invalid binary_devices endpoint");
            this.devices.add(endpoint(item.substring(0, colon), Integer.parseInt(item.substring(colon + 1))));
        }
    }
    synchronized void register(Object owner) {
        if (closed) throw new IllegalStateException("Binary service closed");
        sessions.add(owner);
    }
    private synchronized void requireSession(Object owner) throws IOException {
        if (closed || !sessions.contains(owner)) throw new IOException("Control session closed");
    }
    private static long now() { return System.nanoTime() / 1_000_000; }
    private static String endpoint(String host, int port) throws IOException {
        if (port < 1 || port > 65535 || !host.matches("[0-9a-fA-F:.]+")) throw new IOException("Numeric device IP and valid port required");
        return InetAddress.getByName(host).getHostAddress() + ":" + port;
    }
    private synchronized InetSocketAddress device(JSONObject body, Object owner) throws Exception {
        JSONObject target = body.getJSONObject("device");
        String host = target.getString("host"); int port = target.getInt("port");
        if (!devices.contains(endpoint(host, port)) && !localVideoDevices.getOrDefault(owner,Collections.emptySet()).contains(endpoint(host,port))) throw new IOException("Device not in binary_devices allowlist");
        return new InetSocketAddress(host, port);
    }
    private File path(String name) throws IOException {
        if (name == null || name.isEmpty() || name.length() > 4096) throw new IOException("Invalid path");
        String relative = name.replace('\\', '/');
        while (relative.startsWith("/")) relative = relative.substring(1);
        File f = new File(root, relative).getCanonicalFile();
        if (f.equals(root) || !f.getPath().startsWith(root.getPath() + File.separator)) throw new IOException("Path outside shared root");
        return f;
    }
    private static String hex(byte[] data) {
        StringBuilder s = new StringBuilder(data.length * 2);
        for (byte b : data) s.append(String.format(Locale.ROOT, "%02x", b & 255));
        return s.toString();
    }
    private static JSONObject metadata(JSONObject body) throws Exception {
        Object value = body.get("size");
        if (!(value instanceof Integer || value instanceof Long)) throw new IOException("File size must be an integer");
        long size = ((Number)value).longValue(); String sha = body.getString("sha256");
        if (size < 0 || size > MAX_FILE || !sha.matches("[0-9a-f]{64}")) throw new IOException("Invalid file metadata (limit 1 TiB)");
        return new JSONObject().put("size", size).put("sha256", sha);
    }
    private static JSONObject info(File file) throws Exception {
        if (!file.isFile()) throw new IOException("Source must be a regular file");
        MessageDigest digest = MessageDigest.getInstance("SHA-256"); long size = 0;
        try (InputStream in = new FileInputStream(file)) {
            byte[] block = new byte[CHUNK]; int count;
            while ((count = in.read(block)) != -1) {
                if (Thread.currentThread().isInterrupted()) throw new IOException("Preparation cancelled");
                size += count; if (size > MAX_FILE) throw new IOException("File exceeds 1 TiB"); digest.update(block, 0, count);
            }
        }
        return new JSONObject().put("size", size).put("sha256", hex(digest.digest()));
    }
    JSONObject prepare(JSONObject request, Object owner, String peer) throws Exception {
        synchronized (this) {
            requireSession(owner); tickets.values().removeIf(g -> g.expires < now());
            long own = tickets.values().stream().filter(g -> g.owner == owner).count()
                + active.values().stream().filter(g -> g.owner == owner).count() + preparing.getOrDefault(owner, 0);
            int reserved = preparing.values().stream().mapToInt(Integer::intValue).sum();
            if (own >= 4 || tickets.size() + active.size() + reserved >= 16) throw new IOException("Binary capacity reached");
            preparing.put(owner, preparing.getOrDefault(owner, 0) + 1);
        }
        try {
            Grant g = new Grant(); g.owner = owner; g.peer = peer; g.body = new JSONObject(request.toString());
            String operation = request.getString("operation");
            if (operation.equals("tunnel")) { device(request, owner); g.info = new JSONObject(); }
            else if (operation.equals("put") || operation.equals("get")) {
                if (request.has("device")) {
                    if (!operation.equals("put")) throw new IOException("Device GET is not supported in v1");
                    device(request, owner); g.info = metadata(request);
                } else {
                    File f = path(request.getString("path")); g.path = f.getPath();
                    if (operation.equals("get")) g.info = info(f);
                    else {
                        if (!f.getParentFile().isDirectory()) throw new IOException("Target parent does not exist");
                        if (f.isDirectory() || (f.exists() && !request.optBoolean("overwrite", false))) throw new IOException("Target exists");
                        g.info = metadata(request);
                    }
                }
            } else throw new IOException("Unsupported binary operation");
            byte[] key = new byte[32]; random.nextBytes(key); String token = hex(key);
            synchronized (this) { requireSession(owner); g.expires = now() + 60_000; tickets.put(token, g); }
            JSONObject result = new JSONObject(g.info.toString()).put("ok", true).put("ticket", token)
                .put("transfer_id", UUID.randomUUID().toString()).put("expires_in", 60);
            logger.record("binary_prepare", "operation=" + operation + " peer=" + peer, null);
            return result;
        } finally {
            synchronized (this) {
                int count = preparing.getOrDefault(owner, 1) - 1;
                if (count <= 0) preparing.remove(owner); else preparing.put(owner, count);
            }
        }
    }
    static Frame read(DataInputStream in) throws Exception {
        if (in.readInt() != MAGIC || in.readUnsignedByte() != 1) throw new IOException("Bad CLDB header");
        int type = in.readUnsignedByte(), length = in.readInt(); long offset = in.readLong();
        if (type < 1 || type > 4 || length < 0 || length > CHUNK || offset < 0) throw new IOException("Invalid CLDB frame");
        byte[] data = new byte[length]; in.readFully(data); return new Frame(type, offset, data);
    }
    private static void timedWrite(Socket socket, IOAction action) throws Exception {
        ScheduledFuture<?> deadline = DEADLINES.schedule(() -> closeSocket(socket), 30, TimeUnit.SECONDS);
        try { action.run(); } finally { deadline.cancel(false); }
    }
    interface IOAction { void run() throws Exception; }
    private static void write(Socket socket, DataOutputStream out, int type, long offset, byte[] data) throws Exception {
        if (data.length > CHUNK) throw new IOException("CLDB frame too large");
        timedWrite(socket, () -> {
            synchronized (out) {
                out.writeInt(MAGIC); out.writeByte(1); out.writeByte(type); out.writeInt(data.length); out.writeLong(offset);
                out.write(data); out.flush();
            }
        });
    }
    private static byte[] json(JSONObject value) { return value.toString().getBytes(StandardCharsets.UTF_8); }
    private static JSONObject object(byte[] value) throws Exception { return new JSONObject(new String(value, StandardCharsets.UTF_8)); }
    void handle(Socket socket, DataInputStream in, DataOutputStream out) { handle(socket,in,out,null); }
    void handle(Socket socket, DataInputStream in, DataOutputStream out,String scopedTicket) {
        Grant g = null;
        try {
            socket.setSoTimeout(30_000);
            Frame auth = read(in);
            if (auth.type != 1 || auth.offset != 0 || auth.data.length != 64) throw new IOException("Invalid AUTH");
            String token = new String(auth.data, StandardCharsets.US_ASCII);
            if(scopedTicket!=null&&!scopedTicket.equals(token))throw new IOException("Ticket outside peer grant scope");
            synchronized (this) {
                g = tickets.get(token);
                if (g == null || g.expires < now() || !g.peer.equals(socket.getInetAddress().getHostAddress())) throw new IOException("Expired or unauthorized ticket");
                requireSession(g.owner); tickets.remove(token); active.put(socket, g); g.links.add(socket);
            }
            String op = g.body.getString("operation");
            if (op.equals("tunnel")) {
                Socket target = connect(device(g.body, g.owner)); g.links.add(target);
                try {
                    write(socket, out, 4, 0, json(new JSONObject().put("stage", "ready")));
                    pipe(socket, in, out, target, target.getInputStream(), target.getOutputStream(), tunnelIdleMs);
                } finally { closeSocket(target); }
            } else if (g.body.has("device")) relay(socket, in, out, g);
            else {
                write(socket, out, 4, 0, json(new JSONObject().put("stage", "ready")));
                if (op.equals("put")) receive(socket, in, out, g); else send(socket, in, out, g);
            }
            logger.record("binary_complete", "operation=" + op + " peer=" + socket.getInetAddress().getHostAddress(), null);
        } catch (Exception error) { logger.record("binary_failed", "peer=" + socket.getInetAddress().getHostAddress(), error); }
        finally {
            synchronized (this) { active.remove(socket); }
            if (g != null) for (Socket link : g.links) closeSocket(link);
            closeSocket(socket);
        }
    }
    synchronized void cancelPeerTicket(Object owner,String token){Grant grant=tickets.get(token);if(grant!=null&&grant.owner==owner)tickets.remove(token);}
    JSONObject peerInfo(String name) throws Exception { return info(path(name)); }
    JSONObject sendPeer(Socket socket,DataInputStream in,DataOutputStream out,String name,JSONObject ticket) throws Exception {
        JSONObject current=metadata(ticket);
        if(!path(name).isFile()||path(name).length()!=current.getLong("size"))throw new IOException("Source changed before peer transfer");
        if(current.getLong("size")!=ticket.getLong("size")||!current.getString("sha256").equals(ticket.getString("sha256")))throw new IOException("Source changed before peer transfer");
        write(socket,out,1,0,ticket.getString("ticket").getBytes(StandardCharsets.US_ASCII));
        Frame ready=read(in);
        if(ready.type!=4||!"ready".equals(object(ready.data).optString("stage")))throw new IOException("Peer binary not ready");
        Grant grant=new Grant();grant.path=path(name).getPath();grant.info=current;
        send(socket,in,out,grant);
        return new JSONObject(current.toString()).put("ok",true).put("route","peer_direct");
    }
    private void receive(Socket socket, DataInputStream in, DataOutputStream out, Grant g) throws Exception {
        File dest = new File(g.path); File temporary = File.createTempFile(".cldb-", ".tmp", dest.getParentFile());
        long offset = 0, size = g.info.getLong("size"); MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try {
            try (FileOutputStream target = new FileOutputStream(temporary)) {
                while (true) {
                    Frame frame = read(in);
                    if (frame.offset != offset) throw new IOException("Nonsequential offset");
                    if (frame.type == 3) {
                        if (frame.data.length != 0 || offset != size || !hex(digest.digest()).equals(g.info.getString("sha256"))) throw new IOException("File integrity check failed");
                        target.getFD().sync(); break;
                    }
                    if (frame.type != 2 || frame.data.length == 0 || offset + frame.data.length > size) throw new IOException("Invalid binary data");
                    target.write(frame.data); digest.update(frame.data); offset += frame.data.length;
                }
            }
            synchronized (this) {
                requireSession(g.owner);
                if (!path(g.body.getString("path")).equals(dest)) throw new IOException("Target path changed");
                if (g.body.optBoolean("overwrite", false)) Files.move(temporary.toPath(), dest.toPath(), StandardCopyOption.REPLACE_EXISTING);
                else Files.move(temporary.toPath(), dest.toPath());
            }
            write(socket, out, 4, offset, json(new JSONObject(g.info.toString()).put("ok", true).put("stage", "committed")));
        } finally { if (temporary.exists()) temporary.delete(); }
    }
    private void send(Socket socket, DataInputStream in, DataOutputStream out, Grant g) throws Exception {
        long offset = 0; MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream source = new FileInputStream(g.path)) {
            byte[] block = new byte[CHUNK]; int count;
            while ((count = source.read(block)) != -1) {
                if (offset + count > g.info.getLong("size")) throw new IOException("Source changed");
                digest.update(block, 0, count); write(socket, out, 2, offset, Arrays.copyOf(block, count)); offset += count;
            }
        }
        if (offset != g.info.getLong("size") || !hex(digest.digest()).equals(g.info.getString("sha256"))) throw new IOException("Source changed");
        write(socket, out, 3, offset, new byte[0]); Frame ack = read(in); JSONObject result = object(ack.data);
        if (ack.type != 4 || !result.optBoolean("ok") || result.optLong("size", -1) != offset
                || !g.info.getString("sha256").equals(result.optString("sha256"))) throw new IOException("Receiver did not confirm integrity");
    }
    private static Socket connect(InetSocketAddress address) throws IOException {
        Socket socket = new Socket();
        try { socket.setTcpNoDelay(true); socket.connect(address, 10_000); socket.setSoTimeout(30_000); return socket; }
        catch (IOException e) { closeSocket(socket); throw e; }
    }
    private static void control(DataOutputStream out, int type, JSONObject body) throws Exception {
        byte[] bytes = json(body);
        synchronized (out) { out.writeInt(CONTROL); out.writeShort(1); out.writeShort(type); out.writeInt(bytes.length); out.write(bytes); out.flush(); }
    }
    private static JSONObject controlRead(DataInputStream in, int expected) throws Exception {
        while (true) {
            if (in.readInt() != CONTROL || in.readUnsignedShort() != 1) throw new IOException("Invalid downstream control header");
            int type = in.readUnsignedShort(), length = in.readInt();
            if (length < 0 || length > 2 * 1024 * 1024) throw new IOException("Downstream response too large");
            byte[] bytes = new byte[length]; in.readFully(bytes); JSONObject body = object(bytes);
            if (type == 3 && expected != 3) continue;
            if (type != expected) throw new IOException("Downstream requires compatible source-IP CLDC receiver");
            return body;
        }
    }
    private void relay(Socket upstream, DataInputStream in, DataOutputStream out, Grant g) throws Exception {
        InetSocketAddress address = device(g.body, g.owner); Socket ctrl = connect(address); g.links.add(ctrl);
        ScheduledFuture<?> heartbeat = null; Socket data = null;
        try {
            DataInputStream ci = new DataInputStream(new BufferedInputStream(ctrl.getInputStream()));
            DataOutputStream co = new DataOutputStream(new BufferedOutputStream(ctrl.getOutputStream()));
            control(co, 1, new JSONObject().put("host_name", "Host").put("role", "host"));
            JSONObject hello = controlRead(ci, 2); JSONArray caps = hello.optJSONArray("capabilities");
            boolean supported = false;
            if (caps != null) for (int i = 0; i < caps.length(); i++) if ("binary_transfer_v1".equals(caps.optString(i))) supported = true;
            if (!supported) throw new IOException("Device lacks binary_transfer_v1");
            JSONObject body = new JSONObject(g.body.toString()); body.remove("device"); String rid = UUID.randomUUID().toString(); body.put("request_id", rid);
            control(co, 0x0801, body); JSONObject prepared = controlRead(ci, 0x0881);
            if (!prepared.optBoolean("ok") || !rid.equals(prepared.optString("request_id"))) throw new IOException("Device rejected transfer");
            heartbeat = KEEPALIVES.scheduleAtFixedRate(() -> {
                try { timedWrite(ctrl, () -> control(co, 3, new JSONObject())); } catch (Exception e) { closeSocket(ctrl); }
            }, 5, 5, TimeUnit.SECONDS);
            // Drain downstream heartbeat replies, including late control failures.
            Thread replies = new Thread(() -> {
                try { while (!ctrl.isClosed()) controlRead(ci, 3); } catch (Exception e) { for (Socket link : g.links) closeSocket(link); }
            }, "cldb-relay-heartbeats"); replies.setDaemon(true); replies.start();
            data = connect(address); g.links.add(data);
            DataInputStream di = new DataInputStream(new BufferedInputStream(data.getInputStream()));
            DataOutputStream dout = new DataOutputStream(new BufferedOutputStream(data.getOutputStream()));
            write(data, dout, 1, 0, prepared.getString("ticket").getBytes(StandardCharsets.US_ASCII));
            Frame ready = read(di);
            if (ready.type != 4 || !"ready".equals(object(ready.data).optString("stage"))) throw new IOException("Device not ready");
            write(upstream, out, 4, 0, json(new JSONObject().put("stage", "ready")));
            pipe(upstream, in, out, data, di, dout, Math.min(tunnelIdleMs, 30_000));
        } finally { if (heartbeat != null) heartbeat.cancel(false); closeSocket(ctrl); if (data != null) closeSocket(data); }
    }
    private void pipe(Socket a, InputStream ai, OutputStream ao, Socket b, InputStream bi, OutputStream bo, long idleMs) throws Exception {
        java.util.concurrent.atomic.AtomicLong activity = new java.util.concurrent.atomic.AtomicLong(now());
        java.util.concurrent.atomic.AtomicReference<Exception> failure = new java.util.concurrent.atomic.AtomicReference<>();
        CountDownLatch done = new CountDownLatch(2);
        class Pump implements Runnable {
            final InputStream source; final OutputStream target; final Socket socket;
            Pump(InputStream source, OutputStream target, Socket socket) { this.source = source; this.target = target; this.socket = socket; }
            public void run() {
                try {
                    byte[] bytes = new byte[64 * 1024];
                    while (!a.isClosed() && !b.isClosed()) {
                        int count;
                        try { count = source.read(bytes); }
                        catch (SocketTimeoutException idle) {
                            if (now() - activity.get() >= idleMs) throw idle;
                            continue;
                        }
                        if (count < 0) return;
                        activity.set(now());
                        final int size = count;
                        timedWrite(socket, () -> { target.write(bytes, 0, size); target.flush(); });
                        activity.set(now());
                    }
                } catch (Exception e) { failure.compareAndSet(null, e); }
                finally { closeSocket(a); closeSocket(b); done.countDown(); }
            }
        }
        a.setTcpNoDelay(true);b.setTcpNoDelay(true);
        a.setSoTimeout((int)Math.min(1000, Math.max(100, idleMs / 2)));
        b.setSoTimeout((int)Math.min(1000, Math.max(100, idleMs / 2)));
        Thread up = new Thread(new Pump(ai, bo, b), "cldb-tunnel-up"), down = new Thread(new Pump(bi, ao, a), "cldb-tunnel-down");
        up.setDaemon(true); down.setDaemon(true); up.start(); down.start();
        try { done.await(); } finally { closeSocket(a); closeSocket(b); }
        if (failure.get() != null) throw failure.get();
    }
    void revoke(Object owner) {
        List<Socket> close = new ArrayList<>();
        synchronized (this) {
            localVideoDevices.remove(owner);
            sessions.remove(owner); tickets.values().removeIf(g -> g.owner == owner);
            for (Grant g : active.values()) if (g.owner == owner) close.addAll(g.links);
        }
        for (Socket socket : close) closeSocket(socket);
    }
    @Override public void close() {
        List<Object> owners;
        synchronized (this) { closed = true; owners = new ArrayList<>(sessions); }
        for (Object owner : owners) revoke(owner);
    }
    private static void closeSocket(Socket socket) { try { socket.close(); } catch (IOException ignored) { } }
}
