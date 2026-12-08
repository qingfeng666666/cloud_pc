package com.cloudpc.androidslave;
import java.io.*;import java.net.*;import java.nio.charset.StandardCharsets;import java.util.*;import java.util.concurrent.*;import org.json.*;
/** JVM wrapper around the production peer and binary engines, no Android mocks in engines. */
public final class PeerTransportHarness {
 static void reply(DataOutputStream out,int kind,JSONObject value)throws Exception {byte[] bytes=value.toString().getBytes(StandardCharsets.UTF_8);synchronized(out){out.writeInt(BinaryChannel.CONTROL);out.writeShort(1);out.writeShort(kind);out.writeInt(bytes.length);out.write(bytes);out.flush();}}
 public static void main(String[] args)throws Exception {
  ServerSocket listener=new ServerSocket(0,16,InetAddress.getByName("127.0.0.1"));
  BinaryChannel binary=new BinaryChannel(new File(args[0]),Collections.emptyList(),(a,b,c)->{});
  PeerTransport peer=new PeerTransport(binary,new PeerTransport.NetworkFacts(){
   public JSONObject get()throws Exception{return new JSONObject().put("ok",true).put("listen_port",listener.getLocalPort());}
   public Socket connect(String local,String host,int port)throws Exception{Socket s=new Socket();s.bind(new InetSocketAddress(local,0));s.connect(new InetSocketAddress(host,port),3000);return s;}
  });
  ExecutorService pool=Executors.newCachedThreadPool();System.out.println("READY "+listener.getLocalPort());System.out.flush();
  while(true){Socket socket=listener.accept();socket.setSoTimeout(5000);pool.execute(()->{
   try(socket){
    String ip=socket.getInetAddress().getHostAddress();if(!ip.equals("127.0.0.1")&&!peer.permits(ip))return;
    PushbackInputStream push=new PushbackInputStream(new BufferedInputStream(socket.getInputStream()),4);DataInputStream in=new DataInputStream(push);DataOutputStream out=new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
    int magic=in.readInt();push.unread(new byte[]{(byte)(magic>>>24),(byte)(magic>>>16),(byte)(magic>>>8),(byte)magic});
    if(magic==PeerTransport.MAGIC){peer.handle(socket,in,out);return;}
    if(!ip.equals("127.0.0.1"))return;
    if(magic==BinaryChannel.MAGIC){binary.handle(socket,in,out);return;}
    binary.register(socket);peer.register(socket);
    while(true){if(in.readInt()!=BinaryChannel.CONTROL||in.readUnsignedShort()!=1)return;int type=in.readUnsignedShort(),n=in.readInt();if(n<0||n>65536)return;byte[] bytes=new byte[n];in.readFully(bytes);JSONObject b=new JSONObject(new String(bytes,StandardCharsets.UTF_8));
     if(type==1)reply(out,2,new JSONObject().put("slave_name","JavaPeer").put("capabilities",new JSONArray().put("request_id_v1").put("binary_transfer_v1").put("hotspot_peer_v1")));
     else if(type==3)reply(out,3,b);
     else if(type==0x00ff)return;
     else if(type==0x0B01)pool.execute(()->{try{JSONObject result;try{result=peer.control(b,socket);}catch(Exception e){result=new JSONObject().put("ok",false).put("error",e.getClass().getSimpleName());}result.put("_request_id",b.optString("_request_id"));reply(out,0x0B81,result);}catch(Exception ignored){}});
    }
   }catch(Exception ignored){}finally{peer.revoke(socket);binary.revoke(socket);}
  });}
 }
}
