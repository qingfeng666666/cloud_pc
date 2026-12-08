package com.cloudpc.androidslave;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.function.BooleanSupplier;
import org.json.JSONObject;

/** Diagnostic timestamps on the common input envelope; event payload is uninterpreted. */
final class InputTraceRelay {
    interface Recorder { void record(String detail); }
    static void copy(InputStream input,OutputStream output,BooleanSupplier closed,Recorder log) throws Exception {
        byte[] chunk=new byte[16384];ByteArrayOutputStream line=new ByteArrayOutputStream();
        long count=0,lastSlowLog=0;
        int n;
        while(!closed.getAsBoolean()&&(n=input.read(chunk))!=-1){
            for(int i=0;i<n;i++){
                byte b=chunk[i];
                if(line.size()>=65535)throw new IOException("Input envelope exceeds limit");
                line.write(b);
                if(b!='\n')continue;
                long receivedMono=System.nanoTime(),receivedWall=System.currentTimeMillis();
                JSONObject packet=new JSONObject(line.toString("UTF-8"));line.reset();
                JSONObject trace=packet.optJSONObject("trace");
                if(trace==null){trace=new JSONObject();packet.put("trace",trace);}
                trace.put("relay_received_wall_ms",receivedWall).put("relay_received_monotonic_ns",receivedMono);
                long sentMono=trace.optLong("phone_sent_monotonic_ns",0);
                double localMs=sentMono>0?(receivedMono-sentMono)/1e6:-1;
                trace.put("phone_to_relay_ms",localMs);
                byte[] encoded=(packet.toString()+"\n").getBytes(StandardCharsets.UTF_8);
                if(encoded.length>65536)throw new IOException("Traced input envelope exceeds limit");
                long writing=System.nanoTime();output.write(encoded);output.flush();
                double writeMs=(System.nanoTime()-writing)/1e6;count++;
                if(count%50==1||(writeMs>=20&&writing-lastSlowLog>=200_000_000L)){
                    if(writeMs>=20)lastSlowLog=writing;
                    JSONObject stats=new JSONObject().put("seq",packet.optLong("seq",-1))
                        .put("relay_received_wall_ms",receivedWall).put("phone_to_relay_ms",localMs)
                        .put("relay_write_ms",writeMs).put("bytes",encoded.length).put("count",count);
                    log.record(stats.toString());
                }
            }
        }
        if(!closed.getAsBoolean()&&line.size()!=0)throw new EOFException("Incomplete input envelope");
    }
}
