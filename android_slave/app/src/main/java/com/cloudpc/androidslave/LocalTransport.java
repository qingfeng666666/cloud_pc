package com.cloudpc.androidslave;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.net.Socket;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

/** Bounded JSON/TCP relay; application-specific interpretation stays outside. */
final class LocalTransport {
    static JSONObject request(JSONObject body, JSONArray allowed) throws Exception {
        String host=body.optString("host","127.0.0.1");
        if (!android.util.Patterns.IP_ADDRESS.matcher(host).matches()) throw new IOException("Use an IP literal");
        int port=body.optInt("port",0);
        String target=host+":"+port; boolean permitted=false;
        for (int i=0;i<allowed.length();i++) if (target.equals(allowed.optString(i))) permitted=true;
        if (!permitted || port<1 || port>65535) throw new SecurityException("Target not in local_services allowlist");
        double timeout=body.optDouble("timeout",15);
        if (!Double.isFinite(timeout) || timeout<=0 || timeout>60) throw new IOException("Invalid timeout");
        int millis=(int)(timeout*1000);
        byte[] payload=(body.getJSONObject("request").toString()+"\n").getBytes(StandardCharsets.UTF_8);
        if (payload.length>1048576) throw new IOException("Request exceeds 1 MiB");
        try (Socket socket=new Socket()) {
            socket.connect(new InetSocketAddress(host,port),Math.min(millis,5000));
            socket.setSoTimeout(millis); socket.getOutputStream().write(payload); socket.getOutputStream().flush();
            ByteArrayOutputStream result=new ByteArrayOutputStream(); byte[] buffer=new byte[8192];
            long deadline=android.os.SystemClock.elapsedRealtime()+millis;
            while (result.size()<=1048576) {
                long remaining=deadline-android.os.SystemClock.elapsedRealtime();
                if (remaining<=0) throw new IOException("Local response timeout");
                socket.setSoTimeout((int)Math.min(remaining,Integer.MAX_VALUE));
                int n=socket.getInputStream().read(buffer);
                if (n<0) throw new IOException("Closed before complete JSON response");
                result.write(buffer,0,n);
                if (result.size()>1048576) break;
                try { return new JSONObject().put("ok",true).put("response",new JSONObject(result.toString("UTF-8"))); }
                catch (org.json.JSONException incomplete) { /* bounded next read */ }
            }
            throw new IOException("Response exceeds 1 MiB");
        }
    }
}
