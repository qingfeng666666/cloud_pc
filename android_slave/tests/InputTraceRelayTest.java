package com.cloudpc.androidslave;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.*;
import org.json.*;
public final class InputTraceRelayTest {
 public static void main(String[] args)throws Exception{
  long sent=System.nanoTime();JSONObject event=new JSONObject().put("type","opaque").put("text","测试");
  String packet=new JSONObject().put("seq",8).put("trace",new JSONObject().put("phone_sent_monotonic_ns",sent)).put("events",new JSONArray().put(event)).toString()+"\n";
  byte[] data=(packet+packet.replace("\"seq\":8","\"seq\":9")).getBytes(StandardCharsets.UTF_8);
  InputStream fragmented=new ByteArrayInputStream(data){public synchronized int read(byte[] b,int off,int len){return super.read(b,off,Math.min(len,3));}};
  ByteArrayOutputStream result=new ByteArrayOutputStream();List<String> logs=new ArrayList<>();
  InputTraceRelay.copy(fragmented,result,()->false,logs::add);
  String[] lines=result.toString("UTF-8").split("\n");if(lines.length!=2)throw new AssertionError("Packet boundaries");
  JSONObject p=new JSONObject(lines[0]);if(!p.getJSONArray("events").toString().equals(new JSONArray().put(event).toString()))throw new AssertionError("Payload changed");
  if(p.getJSONObject("trace").getDouble("phone_to_relay_ms")<0||logs.isEmpty())throw new AssertionError("Missing timestamps");
  try{InputTraceRelay.copy(new ByteArrayInputStream("{".getBytes()),new ByteArrayOutputStream(),()->false,logs::add);throw new AssertionError("Partial frame accepted");}catch(EOFException expected){}
  byte[] huge=new byte[65536];Arrays.fill(huge,(byte)' ');
  try{InputTraceRelay.copy(new ByteArrayInputStream(huge),new ByteArrayOutputStream(),()->false,logs::add);throw new AssertionError("Oversize accepted");}catch(IOException expected){}
  OutputStream slow=new ByteArrayOutputStream(){public void flush(){try{Thread.sleep(30);}catch(InterruptedException e){throw new RuntimeException(e);}}};
  logs.clear();InputTraceRelay.copy(new ByteArrayInputStream(packet.getBytes(StandardCharsets.UTF_8)),slow,()->false,logs::add);
  if(new JSONObject(logs.get(0)).getDouble("relay_write_ms")<20)throw new AssertionError("Slow write not measured");
  System.out.println("PASS fragmentation, multiple frames, opaque payload, timestamps, bounds, partial EOF, slow write");
 }
}
