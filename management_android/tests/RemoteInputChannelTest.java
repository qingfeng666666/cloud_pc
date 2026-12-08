package com.cloudpc.management;
import java.net.*;import java.io.*;import java.util.*;import java.util.concurrent.*;import org.json.*;
public final class RemoteInputChannelTest {
 public static void main(String[] args) throws Exception {
  ServerSocket server=new ServerSocket(0,1,InetAddress.getByName("127.0.0.1"));List<Integer> edges=Collections.synchronizedList(new ArrayList<>());
  CountDownLatch acked=new CountDownLatch(1);ScheduledExecutorService replies=Executors.newSingleThreadScheduledExecutor();
  Thread peer=new Thread(()->{try(Socket s=server.accept()){
   InputStream in=s.getInputStream();int state=0;while(state!=0x0d0a0d0a){int b=in.read();if(b<0)return;state=state<<8|b;}
   Thread.sleep(300);OutputStream out=s.getOutputStream();out.write("HTTP/1.1 200 OK\r\n\r\n".getBytes());out.flush();
   BufferedReader r=new BufferedReader(new InputStreamReader(in));String line;
   while((line=r.readLine())!=null){JSONObject p=new JSONObject(line);JSONArray es=p.getJSONArray("events");for(int i=0;i<es.length();i++)edges.add(es.getJSONObject(i).getInt("buttons"));
    long now=System.currentTimeMillis();String reply=new JSONObject().put("ok",true).put("trace_seq",p.getLong("seq")).put("windows_received_wall_ms",now).put("windows_reply_wall_ms",now).put("applied_wall_ms",now).toString()+"\n";
    replies.schedule(()->{try{synchronized(out){out.write(reply.getBytes());out.flush();}}catch(IOException ignored){}},150,TimeUnit.MILLISECONDS);
   }
  }catch(Exception ex){if(!(ex instanceof SocketException))ex.printStackTrace();}});peer.setDaemon(true);peer.start();
  List<String> errors=new ArrayList<>();RemoteInputChannel channel=new RemoteInputChannel("http://127.0.0.1:"+server.getLocalPort()+"/input/token",(a,b)->a.optInt("buttons")==b.optInt("buttons"),new RemoteInputChannel.Listener(){public void reply(JSONObject r){if(edges.size()==103)acked.countDown();}public void error(String e){errors.add(e);}});
  try {
   channel.send(new JSONObject().put("buttons",0).put("axis",1));channel.send(new JSONObject().put("buttons",0).put("axis",2));channel.send(new JSONObject().put("buttons",4096));channel.send(new JSONObject().put("buttons",0));
   Thread.sleep(400);long begin=System.nanoTime();
   for(int i=0;i<100;i++){channel.send(new JSONObject().put("buttons",i%2==0?4096:0));Thread.sleep(20);}
   double duration=(System.nanoTime()-begin)/1e9;
   if(duration>3)throw new AssertionError("Sender waited for execution replies");
   if(!acked.await(3,TimeUnit.SECONDS))throw new AssertionError("Missing independent replies");
   if(!errors.isEmpty())throw new AssertionError(errors);
   if(edges.size()!=103||!edges.subList(0,3).equals(Arrays.asList(0,4096,0)))throw new AssertionError("Button edges lost: "+edges);
   System.out.println("PASS send_duration_s="+duration+" delayed_ack_ms=150 preserved_events="+edges.size());
  }finally{channel.close();server.close();replies.shutdownNow();}
 }
}
