package com.cloudpc.androidslave;

import java.io.*;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.util.*;
import org.json.*;

/** Single-operation grants from an established host session; no peer CLDC execution. */
final class PeerTransport {
    static final int MAGIC=0x434c4450;
    interface NetworkFacts { JSONObject get() throws Exception; Socket connect(String local,String host,int port) throws Exception; }
    static final class Grant {Object owner;String ip,key,kind;JSONObject ticket;long expires;}
    private final BinaryChannel binary;
    private final NetworkFacts network;
    private final Map<String,Grant> grants=new HashMap<>();
    private final Map<Socket,Object> active=new HashMap<>();
    private final Map<Socket,String> activeIds=new HashMap<>();
    private final Set<Object> owners=new HashSet<>();
    private final ArrayDeque<JSONObject> inbox=new ArrayDeque<>();
    private final SecureRandom random=new SecureRandom();
    PeerTransport(BinaryChannel binary,NetworkFacts network){this.binary=binary;this.network=network;}
    synchronized void register(Object owner){owners.add(owner);}
    synchronized void revoke(Object owner){
        owners.remove(owner);revokeGrant(owner,null);
        for(Map.Entry<Socket,Object> e:active.entrySet())if(e.getValue()==owner)close(e.getKey());
    }
    synchronized void revokeGrant(Object owner,String id){
        Iterator<Map.Entry<String,Grant>> iterator=grants.entrySet().iterator();
        while(iterator.hasNext()){
            Map.Entry<String,Grant> e=iterator.next();Grant g=e.getValue();
            if(g.owner==owner&&(id==null||id.equals(e.getKey()))){if(g.ticket!=null)binary.cancelPeerTicket(owner,g.ticket.optString("ticket"));iterator.remove();}
        }
        for(Map.Entry<Socket,Object> e:active.entrySet())if(e.getValue()==owner&&(id==null||id.equals(activeIds.get(e.getKey()))))close(e.getKey());
    }
    synchronized boolean permits(String ip){long now=System.nanoTime();return grants.values().stream().anyMatch(g->g.ip.equals(ip)&&g.expires>now);}
    static void close(Socket s){try{s.close();}catch(IOException ignored){}}
    String token(int n){byte[] b=new byte[n];random.nextBytes(b);return hex(b);}
    static String hex(byte[] b){StringBuilder out=new StringBuilder();for(byte v:b)out.append(String.format(Locale.ROOT,"%02x",v&255));return out.toString();}
    static String proof(String key,String role,String id,String client,String server) throws Exception {
        if(!key.matches("[0-9a-f]{64}"))throw new IOException("Invalid peer key");
        byte[] bytes=new byte[32];for(int i=0;i<32;i++)bytes[i]=(byte)Integer.parseInt(key.substring(i*2,i*2+2),16);
        Mac mac=Mac.getInstance("HmacSHA256");mac.init(new SecretKeySpec(bytes,"HmacSHA256"));
        return hex(mac.doFinal(("CLDP-v1\n"+role+"\n"+id+"\n"+client+"\n"+server).getBytes(StandardCharsets.US_ASCII)));
    }
    static boolean equal(String a,String b){return MessageDigest.isEqual(a.getBytes(StandardCharsets.US_ASCII),b.getBytes(StandardCharsets.US_ASCII));}
    static JSONObject readLine(InputStream in,int limit)throws Exception {
        ByteArrayOutputStream out=new ByteArrayOutputStream();int c;
        while((c=in.read())!=-1){if(out.size()>=limit)throw new IOException("Peer frame too large");if(c=='\n')return new JSONObject(out.toString("UTF-8"));out.write(c);}
        throw new EOFException("Peer disconnected");
    }
    static void line(OutputStream out,JSONObject value)throws Exception {out.write((value.toString()+"\n").getBytes(StandardCharsets.UTF_8));out.flush();}
    JSONObject control(JSONObject body,Object owner)throws Exception {
        synchronized(this){if(!owners.contains(owner))throw new IOException("Host session closed");}
        String op=body.getString("operation");
        if(op.equals("network"))return network.get();
        if(op.equals("info"))return binary.peerInfo(body.getString("path")).put("ok",true);
        if(op.equals("inbox"))synchronized(this){JSONArray all=new JSONArray();while(!inbox.isEmpty())all.put(inbox.removeFirst());return new JSONObject().put("ok",true).put("messages",all);}
        if(op.equals("revoke")){revokeGrant(owner,body.has("grant_id")?body.getString("grant_id"):null);return new JSONObject().put("ok",true);}
        if(op.equals("authorize")){
            String ip=body.getString("peer_ip"),kind=body.getString("kind");
            if(!ip.matches("[0-9.]+")||!(InetAddress.getByName(ip) instanceof Inet4Address))throw new IOException("Invalid peer IPv4");
            if(!Arrays.asList("file","message","tunnel").contains(kind))throw new IOException("Unknown peer kind");
            synchronized(this){grants.values().removeIf(g->g.expires<=System.nanoTime());if(grants.size()+active.size()>=8)throw new IOException("Peer capacity reached");}
            Grant g=new Grant();g.owner=owner;g.ip=ip;g.kind=kind;g.key=token(32);
            if(!kind.equals("message")){
                JSONObject request=body.getJSONObject("request");
                if(!request.getString("operation").equals(kind.equals("file")?"put":"tunnel"))throw new IOException("Invalid peer operation scope");
                g.ticket=binary.prepare(request,owner,ip);
            }
            String id=token(16);g.expires=System.nanoTime()+60_000_000_000L;
            synchronized(this){if(!owners.contains(owner))throw new IOException("Host session closed");grants.put(id,g);}
            return new JSONObject().put("ok",true).put("grant_id",id).put("key",g.key).put("kind",kind).put("ticket",g.ticket==null?JSONObject.NULL:g.ticket).put("expires_in",60);
        }
        if(op.equals("send"))return send(body,owner);
        throw new IOException("Unsupported peer control");
    }
    void handle(Socket socket,DataInputStream in,DataOutputStream out){
        try {
            if(in.readInt()!=MAGIC)throw new IOException("Expected CLDP");
            JSONObject hello=readLine(in,8192);String id=hello.getString("grant_id"),client=hello.getString("nonce");Grant g;
            synchronized(this){
                g=grants.get(id);
                if(g==null||g.expires<=System.nanoTime()||!g.ip.equals(socket.getInetAddress().getHostAddress())||!owners.contains(g.owner))throw new IOException("Peer grant absent or expired");
                if(!client.matches("[0-9a-f]{64}")||!equal(proof(g.key,"client",id,client,""),hello.optString("proof")))throw new IOException("Invalid peer proof");
                grants.remove(id);active.put(socket,g.owner);activeIds.put(socket,id);
            }
            String server=token(32);line(out,new JSONObject().put("ok",true).put("nonce",server).put("proof",proof(g.key,"server",id,client,server)));
            if(g.kind.equals("message")){
                JSONObject envelope=readLine(in,65536);String mid=UUID.randomUUID().toString();
                boolean full;
                synchronized(this){
                    if(!owners.contains(g.owner))throw new IOException("Host session closed");full=inbox.size()>=8;
                    if(!full)inbox.addLast(new JSONObject().put("id",mid).put("peer_ip",g.ip).put("data",envelope.get("data")).put("received_at_ms",System.currentTimeMillis()));
                }
                if(full){line(out,new JSONObject().put("ok",false).put("error","Peer message inbox full"));return;}
                line(out,new JSONObject().put("ok",true).put("message_id",mid));
            }else binary.handle(socket,in,out,g.ticket.getString("ticket"));
        }catch(Exception error){/* Reject without exposing grant/key or payload. */}
        finally{synchronized(this){active.remove(socket);activeIds.remove(socket);}close(socket);}
    }
    JSONObject send(JSONObject body,Object owner)throws Exception {
        JSONObject grant=body.getJSONObject("grant");Socket socket=network.connect(body.getString("local_ip"),body.getString("peer_ip"),body.getInt("peer_port"));
        synchronized(this){if(!owners.contains(owner)||active.size()>=8){close(socket);throw new IOException("Peer sender unavailable");}active.put(socket,owner);activeIds.put(socket,grant.getString("grant_id"));}
        try {
            socket.setTcpNoDelay(true);socket.setSoTimeout(30_000);
            DataInputStream in=new DataInputStream(new BufferedInputStream(socket.getInputStream()));DataOutputStream out=new DataOutputStream(new BufferedOutputStream(socket.getOutputStream()));
            String id=grant.getString("grant_id"),key=grant.getString("key"),client=token(32);
            out.writeInt(MAGIC);line(out,new JSONObject().put("grant_id",id).put("nonce",client).put("proof",proof(key,"client",id,client,"")));
            JSONObject result=readLine(in,8192);
            if(!result.optBoolean("ok")||!equal(proof(key,"server",id,client,result.optString("nonce")),result.optString("proof")))throw new IOException("Peer identity proof failed");
            if(grant.getString("kind").equals("message")){
                JSONObject envelope=new JSONObject().put("data",body.has("data")?body.get("data"):JSONObject.NULL);
                if(envelope.toString().getBytes(StandardCharsets.UTF_8).length>65535)throw new IOException("Message too large");line(out,envelope);return readLine(in,8192);
            }
            if(!grant.getString("kind").equals("file"))throw new IOException("Use peer connection SDK for opaque tunnel");
            return binary.sendPeer(socket,in,out,body.getString("path"),grant.getJSONObject("ticket"));
        }finally{synchronized(this){active.remove(socket);activeIds.remove(socket);}close(socket);}
    }
}
