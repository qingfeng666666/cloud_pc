package com.cloudpc.management;

import android.content.Context;
import android.net.wifi.WifiInfo;
import android.net.wifi.WifiManager;
import android.os.Build;

/** Held only while the streaming view is attached. No SSID/IP or credentials logged. */
final class StreamWifiMode implements AutoCloseable {
    private WifiManager.WifiLock lock;
    StreamWifiMode(Context context) {
        try {
            WifiManager manager=(WifiManager)context.getApplicationContext().getSystemService(Context.WIFI_SERVICE);
            if(manager==null)return;
            int mode=Build.VERSION.SDK_INT>=29?WifiManager.WIFI_MODE_FULL_LOW_LATENCY:WifiManager.WIFI_MODE_FULL_HIGH_PERF;
            lock=manager.createWifiLock(mode,"CloudPC:stream");lock.setReferenceCounted(false);lock.acquire();
            // Held means the request was acquired, not that the vendor radio applied it.
            RuntimeLog.write("stream_wifi_mode","requested="+(mode==4?"low_latency":"high_perf")+" held="+lock.isHeld(),null);
            try {
                WifiInfo info=manager.getConnectionInfo();
                if(info!=null)RuntimeLog.write("stream_wifi_link","frequency_mhz="+info.getFrequency()+" rssi_dbm="+info.getRssi()+" link_mbps="+info.getLinkSpeed(),null);
            }catch(Exception e){RuntimeLog.write("stream_wifi_link","unavailable="+e.getClass().getSimpleName(),null);}
        }catch(Exception e){RuntimeLog.write("stream_wifi_mode","request_failed="+e.getClass().getSimpleName(),null);close();}
    }
    public void close() {
        WifiManager.WifiLock current=lock;lock=null;
        if(current!=null)try{if(current.isHeld())current.release();RuntimeLog.write("stream_wifi_mode","released=true",null);}
        catch(Exception e){RuntimeLog.write("stream_wifi_mode","release_failed="+e.getClass().getSimpleName(),null);}
    }
}
