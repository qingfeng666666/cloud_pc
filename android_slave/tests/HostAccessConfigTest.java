package com.cloudpc.androidslave;
import org.json.*;import java.util.*;
public final class HostAccessConfigTest {
 public static void main(String[] args)throws Exception {
  JSONObject legacy=new JSONObject().put("host_ip","10.42.0.1").put("allowed_hosts",new JSONArray().put("10.42.0.1").put("192.168.137.1")).put("wireguard_config","opaque-secret");
  if(!HostAccessConfig.migrate(legacy)||legacy.has("host_ip")||legacy.has("allowed_hosts"))throw new AssertionError("Legacy fields survived");
  if(legacy.getJSONArray("host_ips").length()!=2||!legacy.getString("wireguard_config").equals("opaque-secret"))throw new AssertionError("Legacy permission/config lost");
  if(HostAccessConfig.migrate(legacy))throw new AssertionError("Migration not idempotent");
  JSONObject clean=new JSONObject().put("host_ips",new JSONArray().put("10.42.0.1")).put("relay_ips",new JSONArray().put("192.168.137.1"));
  HostAccessConfig.migrate(clean);
  if(!HostAccessConfig.effective(clean.getJSONArray("host_ips"),clean.getJSONArray("relay_ips")).equals(new LinkedHashSet<>(Arrays.asList("10.42.0.1","192.168.137.1"))))throw new AssertionError("Wrong effective ACL");
  clean.getJSONArray("relay_ips").put("10.42.0.1");try{HostAccessConfig.migrate(clean);throw new AssertionError("Ambiguous role accepted");}catch(java.io.IOException expected){}
  for(String bad:new String[]{"abc","10.0.0.1/24","0.0.0.0","1234","999.1.1.1"})try{HostAccessConfig.parse(bad,true);throw new AssertionError("Invalid IP accepted");}catch(java.io.IOException expected){}
  if(HostAccessConfig.parse("10.0.0.2, 10.0.0.2",true).length()!=1)throw new AssertionError("Duplicate IP");
  JSONObject denied=new JSONObject().put("allowed_hosts",new JSONArray());HostAccessConfig.migrate(denied);
  try{HostAccessConfig.effective(denied.getJSONArray("host_ips"),denied.getJSONArray("relay_ips"));throw new AssertionError("Empty deny changed");}catch(java.io.IOException expected){}
  System.out.println("PASS migration, idempotence, secret preservation, separate roles, ACL union, validation, empty deny");
 }
}
