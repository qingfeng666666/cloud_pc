package com.cloudpc.androidslave;
import java.io.*;
import java.util.*;
import org.json.JSONObject;
public final class RemoteVideoGrantTest {
 public static void main(String[] args) throws Exception {
  BinaryChannel b=new BinaryChannel(new File(args[0]),Collections.emptyList(),(a,c,d)->{});
  Object a=new Object(),other=new Object();b.register(a);b.register(other);
  JSONObject request=new JSONObject().put("operation","tunnel").put("device",new JSONObject().put("host","127.0.0.1").put("port",12345));
  try{b.prepare(request,a,"127.0.0.1");throw new AssertionError("ungranted endpoint accepted");}catch(IOException expected){}
  b.allowLocalVideo(a,12345);if(!b.prepare(request,a,"127.0.0.1").getBoolean("ok"))throw new AssertionError();
  try{b.prepare(request,other,"127.0.0.1");throw new AssertionError("wrong owner accepted");}catch(IOException expected){}
  b.revoke(a);b.register(a);
  try{b.prepare(request,a,"127.0.0.1");throw new AssertionError("stale grant survived reconnect");}catch(IOException expected){}
  b.close();System.out.println("PASS video tunnel grant: denied without grant, scoped to owner, revoked on reconnect");
 }
}
