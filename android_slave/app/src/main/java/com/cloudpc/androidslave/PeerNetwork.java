package com.cloudpc.androidslave;

import android.content.Context;
import android.net.*;
import org.json.*;
import java.net.*;

/** Physical Wi-Fi facts; no SSID/location scan, no inference from IP alone. */
final class PeerNetwork implements PeerTransport.NetworkFacts {
    final ConnectivityManager manager;final int port;
    PeerNetwork(Context context,int port){manager=context.getSystemService(ConnectivityManager.class);this.port=port;}
    public JSONObject get()throws Exception {
        JSONArray interfaces=new JSONArray();
        for(Network network:manager.getAllNetworks()){
            NetworkCapabilities caps=manager.getNetworkCapabilities(network);LinkProperties link=manager.getLinkProperties(network);
            if(caps==null||link==null||caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN))continue;
            JSONArray addresses=new JSONArray(),gateways=new JSONArray();
            for(LinkAddress address:link.getLinkAddresses())if(address.getAddress() instanceof Inet4Address)addresses.put(new JSONObject().put("ip",address.getAddress().getHostAddress()).put("prefix",address.getPrefixLength()));
            for(RouteInfo route:link.getRoutes())if(route.isDefaultRoute()&&route.getGateway() instanceof Inet4Address)gateways.put(route.getGateway().getHostAddress());
            interfaces.put(new JSONObject().put("name",link.getInterfaceName()).put("wifi",caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)).put("addresses",addresses).put("gateway",gateways));
        }
        return new JSONObject().put("ok",true).put("interfaces",interfaces).put("hotspot_ips",new JSONArray()).put("hotspot_evidence","unavailable").put("listen_port",port);
    }
    public Socket connect(String local,String host,int port)throws Exception {
        Socket socket=new Socket();
        try {
            Network selected=null;
            for(Network network:manager.getAllNetworks()){
                LinkProperties link=manager.getLinkProperties(network);NetworkCapabilities caps=manager.getNetworkCapabilities(network);
                if(link==null||caps==null||caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN))continue;
                for(LinkAddress address:link.getLinkAddresses())if(local.equals(address.getAddress().getHostAddress()))selected=network;
            }
            if(selected==null)throw new java.io.IOException("Authorized physical network disappeared");
            selected.bindSocket(socket);socket.bind(new InetSocketAddress(local,0));socket.connect(new InetSocketAddress(host,port),10_000);return socket;
        }catch(Exception e){socket.close();throw e;}
    }
}
