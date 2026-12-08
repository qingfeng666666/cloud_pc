package com.cloudpc.management;

import android.media.*;
import android.os.Build;
import android.os.SystemClock;
import android.view.Surface;
import java.net.*;
import java.io.*;
import java.nio.ByteBuffer;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

/** Video-only live receiver. Decode references in order; release surfaces immediately. */
final class LiveVideoDecoder {
    interface Listener {void ready(String decoder,boolean lowLatency);void error(String message);}
    private final String url;private final int width,height;private final Listener listener;
    private final Object codecLock=new Object();
    private volatile boolean closed,started;private volatile MediaCodec codec;
    private volatile InputStream input;private volatile HttpURLConnection connection;
    private Thread network,render;private Surface surface;
    private final ConcurrentHashMap<Long,Long> enqueued=new ConcurrentHashMap<>();
    final AtomicInteger frames=new AtomicInteger();
    volatile long queuedPtsUs=-1,renderedPtsUs=-1,decodeUs;volatile int skipped;
    LiveVideoDecoder(String url,int width,int height,Listener listener){this.url=url;this.width=width;this.height=height;this.listener=listener;}
    synchronized void start(Surface surface){
        if(started||closed)return;started=true;this.surface=surface;
        network=new Thread(()->{
            try{
                connection=(HttpURLConnection)new URL(url).openConnection();connection.setConnectTimeout(5000);connection.setReadTimeout(5000);connection.setUseCaches(false);
                if(connection.getResponseCode()!=200)throw new IOException("Video HTTP "+connection.getResponseCode());
                input=connection.getInputStream();byte[] block=new byte[188*64];TsVideoDemux demux=new TsVideoDemux(this::feed);
                int n;while(!closed&&(n=input.read(block))!=-1)demux.feed(block,n);
                if(!closed)throw new EOFException("Video ended");
            }catch(Exception ex){if(!closed)listener.error("视频接收："+ex.getClass().getSimpleName()+" "+ex.getMessage());}
        },"live-video-network");network.setDaemon(true);network.start();
    }
    private void configure(byte[] csd) throws Exception {
        MediaCodec c=MediaCodec.createDecoderByType("video/hevc");boolean low=false;
        try{
            if(Build.VERSION.SDK_INT>=30)low=c.getCodecInfo().getCapabilitiesForType("video/hevc").isFeatureSupported(MediaCodecInfo.CodecCapabilities.FEATURE_LowLatency);
            MediaFormat f=MediaFormat.createVideoFormat("video/hevc",width,height);f.setByteBuffer("csd-0",ByteBuffer.wrap(csd));f.setInteger(MediaFormat.KEY_MAX_INPUT_SIZE,2*1024*1024);f.setInteger(MediaFormat.KEY_PRIORITY,0);
            if(low)f.setInteger("low-latency",1);
            c.configure(f,surface,null,0);
            synchronized(codecLock){if(closed){c.release();return;}c.start();codec=c;}
            listener.ready(c.getName(),low);
            render=new Thread(this::drain,"live-video-output");render.setDaemon(true);render.start();
        }catch(Exception ex){c.release();throw ex;}
    }
    private void feed(byte[] bytes,long ptsUs) throws Exception {
        if(closed)return;
        if(codec==null){byte[] csd=TsVideoDemux.hevcCsd(bytes);if(csd.length==0)return;configure(csd);}
        if(closed||codec==null)return;
        MediaCodec c=codec;long deadline=SystemClock.elapsedRealtime()+2000;
        while(!closed){
            int index=c.dequeueInputBuffer(10000);
            if(index>=0){
                ByteBuffer buffer=c.getInputBuffer(index);if(buffer==null||bytes.length>buffer.capacity())throw new IOException("Decoder input buffer too small");
                buffer.clear();buffer.put(bytes);enqueued.put(ptsUs,SystemClock.elapsedRealtimeNanos());queuedPtsUs=ptsUs;
                c.queueInputBuffer(index,0,bytes.length,ptsUs,0);return;
            }
            if(SystemClock.elapsedRealtime()>deadline)throw new IOException("Hardware decoder input stalled");
        }
    }
    private void drain(){
        try{
            MediaCodec c=codec;MediaCodec.BufferInfo info=new MediaCodec.BufferInfo();
            while(!closed){
                int index=c.dequeueOutputBuffer(info,10000);
                if(index<0)continue;
                if((info.flags&MediaCodec.BUFFER_FLAG_CODEC_CONFIG)!=0){c.releaseOutputBuffer(index,false);continue;}
                long pts=info.presentationTimeUs;
                // No presentation-time scheduling against a file playback clock.
                Long sent=enqueued.remove(pts);if(sent!=null)decodeUs=(SystemClock.elapsedRealtimeNanos()-sent)/1000;
                c.releaseOutputBuffer(index,true);renderedPtsUs=pts;frames.incrementAndGet();
                if(enqueued.size()>256)enqueued.clear();
            }
        }catch(Exception ex){if(!closed)listener.error("视频解码："+ex.getClass().getSimpleName()+" "+ex.getMessage());}
    }
    long positionMs(){return Math.max(0,renderedPtsUs/1000);}
    long queueMs(){return queuedPtsUs<0||renderedPtsUs<0?0:Math.max(0,(queuedPtsUs-renderedPtsUs)/1000);}
    void close(){
        if(closed)return;closed=true;
        Thread cleanup=new Thread(()->{
            HttpURLConnection conn=connection;if(conn!=null)try{conn.disconnect();}catch(Exception ignored){}
            Thread[] threads={network,render};for(Thread t:threads)if(t!=null&&t!=Thread.currentThread())try{t.join(300);}catch(InterruptedException ignored){Thread.currentThread().interrupt();}
            synchronized(codecLock){MediaCodec c=codec;codec=null;if(c!=null){try{c.stop();}catch(Exception ignored){}try{c.release();}catch(Exception ignored){}}}
        },"live-video-close");cleanup.setDaemon(true);cleanup.start();
        enqueued.clear();
    }
}
