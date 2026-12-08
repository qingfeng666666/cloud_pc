package com.cloudpc.management;

import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import org.json.*;
import java.net.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.concurrent.ConcurrentHashMap;

/** Persistent generic duplex transport. Writes never wait for remote execution replies. */
final class RemoteInputChannel {
    interface Listener {void reply(JSONObject result);void error(String message);}
    interface Merge {boolean merge(JSONObject older,JSONObject newer);}
    private static final class Item {JSONObject event;long queued;Item(JSONObject event){this.event=event;queued=SystemClock.uptimeMillis();}}
    private static final class Sent {long wall,mono;double queue;Sent(long wall,long mono,double queue){this.wall=wall;this.mono=mono;this.queue=queue;}}
    final Handler ui=new Handler(Looper.getMainLooper());final Listener listener;final Merge merger;
    final ArrayDeque<Item> queue=new ArrayDeque<>();final ConcurrentHashMap<Long,Sent> sent=new ConcurrentHashMap<>();
    volatile boolean closed;volatile Socket socket;long seq,lastStats=SystemClock.uptimeMillis();
    final java.util.ArrayList<Double> rttSamples=new java.util.ArrayList<>(),applySamples=new java.util.ArrayList<>(),queueSamples=new java.util.ArrayList<>();
    double bestNet=Double.POSITIVE_INFINITY,offset;long calibrated;
    RemoteInputChannel(String url,Merge merge,Listener listener){this.listener=listener;merger=merge;
        Thread t=new Thread(()->connect(url),"remote-input-connect");t.setDaemon(true);t.start();}
    void send(JSONObject event){
        synchronized(queue){if(closed)return;
            if(!queue.isEmpty()&&merger.merge(queue.peekLast().event,event))queue.removeLast();
            if(queue.size()>=128){error("输入发送队列溢出，已停止远控");return;}
            queue.addLast(new Item(event));queue.notifyAll();
        }
    }
    private void connect(String url){
        try{
            URI u=new URI(url);if(!"127.0.0.1".equals(u.getHost())||!"http".equals(u.getScheme()))throw new IOException("Input receiver must be local");
            Socket s=new Socket();socket=s;s.setTcpNoDelay(true);s.connect(new InetSocketAddress(u.getHost(),u.getPort()),5000);s.setSoTimeout(10000);
            OutputStream out=s.getOutputStream();InputStream in=s.getInputStream();
            out.write(("GET "+u.getRawPath()+" HTTP/1.1\r\nHost: localhost\r\n\r\n").getBytes(StandardCharsets.US_ASCII));out.flush();
            ByteArrayOutputStream header=new ByteArrayOutputStream();int state=0;
            while(header.size()<8192){int b=in.read();if(b<0)throw new EOFException();header.write(b);state=(state<<8)|b;if(state==0x0d0a0d0a)break;}
            if(state!=0x0d0a0d0a||!header.toString("US-ASCII").startsWith("HTTP/1.1 200"))throw new IOException("Input stream handshake failed");
            RuntimeLog.write("remote_input_stream_ready","persistent=true",null);
            Thread writer=new Thread(()->write(out),"remote-input-write");writer.setDaemon(true);writer.start();
            BufferedReader reader=new BufferedReader(new InputStreamReader(in,StandardCharsets.UTF_8));String line;
            while(!closed&&(line=reader.readLine())!=null){
                if(line.length()>65536)throw new IOException("Input reply too large");
                JSONObject result=new JSONObject(line);Sent sample=sent.remove(result.optLong("trace_seq",-1));
                if(!result.optBoolean("ok"))throw new IOException(result.optString("error","Input rejected"));
                if(sample!=null){
                    long now=SystemClock.uptimeMillis(),wall=System.currentTimeMillis();double rtt=now-sample.mono;
                    double t1=result.optDouble("windows_received_wall_ms",0),t2=result.optDouble("windows_reply_wall_ms",0);
                    double network=rtt-Math.max(0,t2-t1);
                    synchronized(this){if(now-calibrated>30000){bestNet=Double.POSITIVE_INFINITY;}
                        if(t1>0&&network>=0&&network<bestNet){bestNet=network;offset=((t1-sample.wall)+(t2-wall))/2;calibrated=now;}}
                    rttSamples.add(rtt);queueSamples.add(sample.queue);
                    if(Double.isFinite(bestNet)&&!result.optBoolean("stale_skipped"))applySamples.add(result.optDouble("applied_wall_ms",t2)-sample.wall-offset);
                    if(now-lastStats>=5000){
                        double apply=result.optDouble("applied_wall_ms",t2),oneWay=apply-sample.wall-offset;
                        RuntimeLog.write("remote_input_stats","samples="+rttSamples.size()+" rtt_p50_ms="+percentile(rttSamples,.5)+" rtt_p95_ms="+percentile(rttSamples,.95)+" apply_p50_ms="+percentile(applySamples,.5)+" apply_p95_ms="+percentile(applySamples,.95)+" queue_p95_ms="+percentile(queueSamples,.95)+" seq="+result.optLong("trace_seq")+" queue_ms="+sample.queue+" ack_rtt_ms="+rtt+" estimated_send_to_apply_ms="+oneWay+" clock_uncertainty_ms="+(bestNet/2+1)+" windows_processing_ms="+result.optDouble("windows_processing_ms")+" pending="+sent.size()+" stale_skipped="+result.optBoolean("stale_skipped"),null);lastStats=now;rttSamples.clear();applySamples.clear();queueSamples.clear();
                    }
                }
                ui.post(()->{if(!closed)listener.reply(result);});
            }
            if(!closed)throw new EOFException("Input stream ended");
        }catch(Exception ex){if(!closed)error("输入通道："+ex.getClass().getSimpleName()+" "+ex.getMessage());}
    }
    private void write(OutputStream out){
        long lastSlowLog=0;
        try{while(!closed){
            JSONArray events=new JSONArray();long earliest=Long.MAX_VALUE;
            synchronized(queue){
                if(queue.isEmpty())queue.wait(1000);if(closed)return;
                while(!queue.isEmpty()&&events.length()<16){Item item=queue.removeFirst();earliest=Math.min(earliest,item.queued);events.put(item.event);}
            }
            long mono=SystemClock.uptimeMillis(),wall=System.currentTimeMillis();double wait=Math.max(0,mono-earliest);
            // Empty keepalives have no artificial queueing duration.
            if(events.length()==0)wait=0;
            JSONObject trace=new JSONObject().put("phone_sent_wall_ms",wall).put("phone_sent_monotonic_ns",System.nanoTime()).put("client_queue_ms",wait);
            synchronized(this){if(bestNet<80&&mono-calibrated<30000)trace.put("clock_offset_ms",offset).put("clock_error_ms",bestNet/2+1);}
            long id=++seq;JSONObject packet=new JSONObject().put("seq",id).put("trace",trace).put("events",events);
            byte[] bytes=(packet.toString()+"\n").getBytes(StandardCharsets.UTF_8);if(bytes.length>60000)throw new IOException("Input packet exceeds limit");
            if(sent.size()>256)throw new IOException("Remote input processing stalled");
            sent.put(id,new Sent(wall,mono,wait));long writing=System.nanoTime();out.write(bytes);out.flush();
            double writeMs=(System.nanoTime()-writing)/1e6;
            if(writeMs>=20&&mono-lastSlowLog>=1000){RuntimeLog.write("remote_input_slow_write","seq="+id+" phone_sent_wall_ms="+wall+" write_ms="+writeMs+" bytes="+bytes.length,null);lastSlowLog=mono;}
        }}catch(Exception ex){if(!closed)error("输入发送："+ex.getMessage());}
    }
    private static double percentile(java.util.ArrayList<Double> values,double q){
        if(values.isEmpty())return -1;java.util.ArrayList<Double> sorted=new java.util.ArrayList<>(values);java.util.Collections.sort(sorted);
        return sorted.get(Math.min(sorted.size()-1,(int)Math.ceil(q*sorted.size())-1));
    }
    private void error(String message){close();RuntimeLog.write("remote_input_error",message,null);ui.post(()->listener.error(message));}
    void close(){if(closed)return;closed=true;Socket s=socket;if(s!=null)try{s.close();}catch(IOException ignored){}synchronized(queue){queue.clear();queue.notifyAll();}sent.clear();}
}
