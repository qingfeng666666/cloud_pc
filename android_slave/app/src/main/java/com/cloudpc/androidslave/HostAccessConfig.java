package com.cloudpc.androidslave;

import java.io.IOException;
import java.net.InetAddress;
import java.util.*;
import org.json.*;

/** Separate actual host addresses from trusted forwarding addresses. No DNS lookup. */
final class HostAccessConfig {
    static String ip(String value)throws Exception {
        String text=value.trim();
        if(text.isEmpty()||!text.matches("[0-9a-fA-F:.]+")||(!text.contains(":")&&!text.matches("[0-9]{1,3}(\\.[0-9]{1,3}){3}")))throw new IOException("请输入IP地址，不支持主机名或网段");
        InetAddress address=InetAddress.getByName(text);
        if(address.isAnyLocalAddress()||address.isMulticastAddress())throw new IOException("不能填写通配或组播地址");
        return address.getHostAddress();
    }
    static JSONArray array(JSONObject config,String key)throws Exception {
        Object value=config.opt(key);
        if(!(value instanceof JSONArray))throw new IOException(key+" 必须是IP字符串数组");
        LinkedHashSet<String> unique=new LinkedHashSet<>();JSONArray raw=(JSONArray)value;
        for(int i=0;i<raw.length();i++){
            Object item=raw.get(i);if(!(item instanceof String))throw new IOException(key+" 必须是IP字符串数组");
            unique.add(ip((String)item));
        }
        JSONArray result=new JSONArray();for(String item:unique)result.put(item);return result;
    }
    static boolean migrate(JSONObject config)throws Exception {
        String before=config.toString();boolean legacy=!config.has("host_ips");
        if(legacy){
            JSONArray hosts;
            if(config.has("allowed_hosts"))hosts=array(config,"allowed_hosts");
            else {hosts=new JSONArray();hosts.put(ip(config.optString("host_ip","10.0.0.2")));}
            config.put("host_ips",hosts);
        }
        if(!config.has("relay_ips"))config.put("relay_ips",new JSONArray());
        JSONArray hosts=array(config,"host_ips"),relays=array(config,"relay_ips");
        Set<String> proxies=new HashSet<>();for(int i=0;i<relays.length();i++)proxies.add(relays.getString(i));
        JSONArray cleaned=new JSONArray();
        for(int i=0;i<hosts.length();i++){
            String item=hosts.getString(i);
            if(proxies.contains(item)){
                if(legacy)continue;
                throw new IOException("同一IP不能同时填写在主机IP和中转IP中");
            }
            cleaned.put(item);
        }
        config.put("host_ips",cleaned).put("relay_ips",relays);config.remove("allowed_hosts");config.remove("host_ip");
        return !before.equals(config.toString());
    }
    static JSONArray parse(String text,boolean required)throws Exception {
        JSONObject object=new JSONObject();JSONArray raw=new JSONArray();
        for(String item:text.trim().split("[,，\\s]+"))if(!item.isEmpty())raw.put(item);
        object.put("ips",raw);JSONArray result=array(object,"ips");
        if(required&&result.length()==0)throw new IOException("至少填写一个主机IP");return result;
    }
    static Set<String> effective(JSONArray hosts,JSONArray relays)throws Exception {
        LinkedHashSet<String> all=new LinkedHashSet<>();
        for(JSONArray list:new JSONArray[]{hosts,relays})for(int i=0;i<list.length();i++)all.add(ip(list.getString(i)));
        if(all.isEmpty())throw new IOException("主机IP和中转IP均为空：拒绝所有连接");return all;
    }
}
