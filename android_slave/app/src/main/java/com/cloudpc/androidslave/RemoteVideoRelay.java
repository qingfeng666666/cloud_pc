package com.cloudpc.androidslave;

import org.json.JSONObject;
import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.concurrent.*;

/** Local player endpoint; only the authenticated host may create a CLDB feed. */
final class RemoteVideoRelay {
    private Session current;
    private static final class Session {
        Object owner; String id,token; ServerSocket listener;
        final Set<Socket> sockets=ConcurrentHashMap.newKeySet();
        final ArrayBlockingQueue<byte[]> queue=new ArrayBlockingQueue<>(128);
        volatile boolean closed,player,inputClient; volatile Socket inputHost;
        final CountDownLatch inputReady=new CountDownLatch(1);
    }
    synchronized JSONObject start(Object owner,String id) throws Exception {
        if(!id.matches("[a-f0-9]{32}"))throw new IOException("Invalid session");
        if(current!=null)throw new IOException("Video receiver busy");
        Session s=new Session();s.owner=owner;s.id=id;s.token=UUID.randomUUID().toString().replace("-","");
        s.listener=new ServerSocket(0,2,InetAddress.getByName("127.0.0.1"));s.listener.setSoTimeout(1000);current=s;
        Thread accept=new Thread(()->{
            long deadline=System.nanoTime()+20_000_000_000L;
            while(!s.closed)try {
                if(!s.player&&System.nanoTime()>deadline){stop(owner,id);break;}
                Socket socket=s.listener.accept();
                if(s.sockets.size()>=4){socket.close();continue;}
                s.sockets.add(socket);new Thread(()->serve(s,socket),"remote-video-http").start();
            }catch(SocketTimeoutException ex){}catch(IOException ex){break;}
        },"remote-video-accept");accept.setDaemon(true);accept.start();
        return new JSONObject().put("ok",true).put("port",s.listener.getLocalPort()).put("token",s.token)
            .put("video_url","http://127.0.0.1:"+s.listener.getLocalPort()+"/stream/"+s.token)
            .put("input_url","http://127.0.0.1:"+s.listener.getLocalPort()+"/input/"+s.token);
    }
    private void serve(Session s,Socket socket){
        boolean authorized=false;
        try {
            socket.setTcpNoDelay(true);socket.setSoTimeout(15000);InputStream in=socket.getInputStream();OutputStream out=socket.getOutputStream();
            ByteArrayOutputStream headers=new ByteArrayOutputStream();int state=0;
            while(headers.size()<8192){int b=in.read();if(b<0)throw new EOFException();headers.write(b);state=(state<<8)|b;if(state==0x0d0a0d0a)break;}
            String line=headers.toString("US-ASCII").split("\r\n",2)[0];
            if(line.equals("POST /input-feed/"+s.token+" HTTP/1.1")){
                synchronized(s){if(s.inputHost!=null)throw new IOException("Input host already attached");s.inputHost=socket;}
                authorized=true;
                out.write("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n".getBytes(StandardCharsets.US_ASCII));out.flush();s.inputReady.countDown();
                while(!s.closed)Thread.sleep(100);
                return;
            }
            if(line.startsWith("GET /input/"+s.token+" HTTP/")){
                synchronized(s){if(s.inputClient)throw new IOException("Input client already attached");s.inputClient=true;}
                authorized=true;
                if(!s.inputReady.await(10,TimeUnit.SECONDS)||s.closed||s.inputHost==null)throw new IOException("Input host missing");
                out.write("HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n".getBytes(StandardCharsets.US_ASCII));out.flush();
                Socket host=s.inputHost;
                Thread reply=new Thread(()->{
                    try{copy(s,host.getInputStream(),out);}catch(Exception e){SlaveRuntimeLog.record("remote_input_closed",s.id,e);}finally{stop(s.owner,s.id);}
                },"remote-input-reply");reply.setDaemon(true);reply.start();
                InputTraceRelay.copy(in,host.getOutputStream(),()->s.closed,detail->SlaveRuntimeLog.record("remote_input_relay","session_id="+s.id+" "+detail,null));return;
            }
            if(line.equals("POST /feed/"+s.token+" HTTP/1.1")){
                authorized=true;
                byte[] block=new byte[1316];int n;
                while(!s.closed&&(n=in.read(block))!=-1){
                    byte[] copy=Arrays.copyOf(block,n);
                    if(!s.queue.offer(copy,2,TimeUnit.SECONDS))throw new IOException("Player stalled; drop connection instead of accumulating latency");
                }
            }else if(line.startsWith("GET /stream/"+s.token+" HTTP/")){
                synchronized(s){if(s.player)throw new IOException("Only one player");s.player=true;}
                authorized=true;
                out.write("HTTP/1.1 200 OK\r\nContent-Type: video/mp2t\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".getBytes(StandardCharsets.US_ASCII));out.flush();
                while(!s.closed){byte[] block=s.queue.poll(10,TimeUnit.SECONDS);if(block==null)throw new IOException("Video idle");out.write(block);out.flush();}
            }else throw new IOException("Unknown video route");
        }catch(Exception ex){SlaveRuntimeLog.record("remote_video_closed",s.id,ex);}
        finally{try{socket.close();}catch(IOException ignored){}s.sockets.remove(socket);if(authorized)stop(s.owner,s.id);}
    }
    private static void copy(Session s,InputStream in,OutputStream out) throws Exception {
        byte[] bytes=new byte[16384];int n;
        while(!s.closed&&(n=in.read(bytes))!=-1){out.write(bytes,0,n);out.flush();}
    }
    synchronized void stop(Object owner,String id){
        Session s=current;if(s==null||s.owner!=owner||(!id.isEmpty()&&!s.id.equals(id)))return;
        current=null;s.closed=true;s.inputReady.countDown();try{s.listener.close();}catch(IOException ignored){}
        for(Socket socket:s.sockets)try{socket.close();}catch(IOException ignored){}
        s.queue.clear();
    }
}
