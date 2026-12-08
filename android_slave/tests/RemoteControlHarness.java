package com.cloudpc.androidslave;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;
import org.json.JSONObject;
import org.json.JSONArray;

/** JVM wire test server using the actual Android BinaryChannel implementation. */
public final class RemoteControlHarness {
    private static void send(DataOutputStream out, int type, JSONObject data) throws Exception {
        byte[] bytes = data.toString().getBytes(StandardCharsets.UTF_8);
        synchronized (out) { out.writeInt(BinaryChannel.CONTROL); out.writeShort(1); out.writeShort(type); out.writeInt(bytes.length); out.write(bytes); out.flush(); }
    }
    public static void main(String[] args) throws Exception {
        File root = new File(args[0]); root.mkdirs();
        List<String> devices = args.length > 2 && !args[2].isEmpty() ? Arrays.asList(args[2].split(",")) : Collections.emptyList();
        BinaryChannel binary = new BinaryChannel(root, devices, (e,d,t) -> {
            if (t != null) System.err.println(e + " " + t.getClass().getSimpleName());
        }, args.length > 3 ? Long.parseLong(args[3]) : 45_000);
        RemoteVideoRelay video=new RemoteVideoRelay();
        ServerSocket listener = new ServerSocket(Integer.parseInt(args[1]), 16, InetAddress.getByName("127.0.0.1"));
        ExecutorService workers = Executors.newCachedThreadPool(), preparations = Executors.newFixedThreadPool(2);
        System.out.println("READY " + listener.getLocalPort()); System.out.flush();
        Runtime.getRuntime().addShutdownHook(new Thread(binary::close));
        while (true) {
            Socket socket = listener.accept(); socket.setSoTimeout(5000);
            workers.execute(() -> {
                try (socket) {
                    PushbackInputStream source = new PushbackInputStream(new BufferedInputStream(socket.getInputStream()), 4);
                    DataInputStream in = new DataInputStream(source);
                    DataOutputStream out = new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
                    int magic = in.readInt();
                    source.unread(new byte[]{(byte)(magic>>>24),(byte)(magic>>>16),(byte)(magic>>>8),(byte)magic});
                    if (magic == BinaryChannel.MAGIC) { binary.handle(socket,in,out); return; }
                    while (true) {
                        if (in.readInt() != BinaryChannel.CONTROL || in.readUnsignedShort() != 1) throw new IOException("Bad CLDC");
                        int type = in.readUnsignedShort(), length = in.readInt();
                        if (length < 0 || length > 2*1024*1024) throw new IOException("Bad length");
                        byte[] bytes = new byte[length]; in.readFully(bytes); JSONObject body = new JSONObject(new String(bytes, StandardCharsets.UTF_8));
                        if (type == 1) {
                            if (!"host".equals(body.optString("role"))) throw new IOException("Expected host");
                            binary.register(socket);
                            send(out,2,new JSONObject().put("slave_name","AndroidBinaryJVM")
                                .put("capabilities",new JSONArray().put("binary_transfer_v1").put("tcp_tunnel_v1").put("request_id_v1").put("remote_video_receiver_v1").put("remote_input_stream_v1")));
                            socket.setSoTimeout(30_000);
                        } else if (type == 3) send(out,3,body);
                        else if (type == 0x00ff) return;
                        else if(type==0x0A01){
                            JSONObject result;
                            if("receive".equals(body.optString("action"))){result=video.start(socket,body.getString("session_id"));binary.allowLocalVideo(socket,result.getInt("port"));}
                            else {video.stop(socket,body.getString("session_id"));binary.clearLocalVideo(socket);result=new JSONObject().put("ok",true);}
                            send(out,0x0A81,result.put("_request_id",body.optString("_request_id")));
                        }
                        else if (type == 0x0801) preparations.execute(() -> {
                            try {
                                JSONObject reply;
                                try { reply = binary.prepare(body,socket,socket.getInetAddress().getHostAddress()); }
                                catch (Exception e) { reply = new JSONObject().put("ok",false).put("error",e.getMessage()); }
                                send(out,0x0881,reply.put("request_id",body.optString("request_id")));
                            } catch (Exception ignored) { }
                        });
                        else throw new IOException("Unsupported type");
                    }
                } catch (Exception ignored) { }
                finally { video.stop(socket,""); binary.revoke(socket); }
            });
        }
    }
}

class SlaveRuntimeLog { static void record(String a,String b,Throwable t) { if(t!=null)System.err.println(a+" "+t); } }
