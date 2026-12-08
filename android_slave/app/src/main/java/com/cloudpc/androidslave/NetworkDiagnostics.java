package com.cloudpc.androidslave;

import android.content.Context;
import android.content.BroadcastReceiver;
import android.content.Intent;
import android.content.IntentFilter;
import android.os.Build;
import android.os.PowerManager;
import android.os.SystemClock;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.os.Handler;
import android.os.HandlerThread;
import java.util.HashMap;
import java.util.Map;

/** Passive observations only: never requests/binds a network or restarts a tunnel. */
final class NetworkDiagnostics implements AutoCloseable {
    private final Context context;
    private final ConnectivityManager manager;
    private final Runnable sample;
    private final HandlerThread thread = new HandlerThread("network-diagnostics");
    private final Map<String, String> last = new HashMap<>();
    private Handler handler;
    private volatile boolean closed;
    private boolean defaultRegistered, physicalRegistered;
    private boolean runtimeRegistered;
    private long lastStateSample;
    private final BroadcastReceiver runtimeChanges = new BroadcastReceiver() {
        @Override public void onReceive(Context ignored, Intent intent) {
            if (!closed) SlaveRuntimeLog.runtimeState(intent.getAction());
        }
    };
    private final ConnectivityManager.NetworkCallback defaults = callback("default");
    private final ConnectivityManager.NetworkCallback physical = callback("physical");

    NetworkDiagnostics(Context context, Runnable sample) {
        this.context = context.getApplicationContext();
        manager = context.getSystemService(ConnectivityManager.class);
        this.sample = sample;
    }

    void start() {
        thread.start();
        handler = new Handler(thread.getLooper());
        try {
            IntentFilter states = new IntentFilter();
            states.addAction(Intent.ACTION_SCREEN_ON);
            states.addAction(Intent.ACTION_SCREEN_OFF);
            states.addAction(Intent.ACTION_USER_PRESENT);
            states.addAction(PowerManager.ACTION_POWER_SAVE_MODE_CHANGED);
            states.addAction(PowerManager.ACTION_DEVICE_IDLE_MODE_CHANGED);
            if (Build.VERSION.SDK_INT >= 33)
                context.registerReceiver(runtimeChanges, states, null, handler, Context.RECEIVER_NOT_EXPORTED);
            else context.registerReceiver(runtimeChanges, states, null, handler);
            runtimeRegistered = true;
            manager.registerDefaultNetworkCallback(defaults, handler);
            defaultRegistered = true;
            // Unlike the default callback, this observes Wi-Fi/mobile beneath VPN.
            NetworkRequest request = new NetworkRequest.Builder()
                .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                .addCapability(NetworkCapabilities.NET_CAPABILITY_NOT_VPN).build();
            manager.registerNetworkCallback(request, physical, handler);
            physicalRegistered = true;
            SlaveRuntimeLog.record("network_monitor_started", "passive=true stats_interval_s=10", null);
            handler.post(tick);
        } catch (RuntimeException error) {
            SlaveRuntimeLog.record("network_monitor_failed", "", error);
            close();
        }
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (closed) return;
            requestSample();
            long now = SystemClock.elapsedRealtime();
            if (lastStateSample == 0 || now - lastStateSample >= 30_000) {
                SlaveRuntimeLog.runtimeState("periodic");
                lastStateSample = now;
            }
            if (!closed) handler.postDelayed(this, 10_000);
        }
    };

    private void requestSample() {
        if (closed) return;
        try { sample.run(); }
        catch (RuntimeException error) {
            if (!closed) SlaveRuntimeLog.record("network_sample_failed", "", error);
        }
    }

    private void changed(String kind, String scope, Network network, String detail) {
        if (closed) return;
        String key = scope + ":" + network + ":" + kind;
        if (detail.equals(last.put(key, detail))) return;
        SlaveRuntimeLog.record("network_" + kind,
            "scope=" + scope + " net=" + network + " " + detail, null);
        requestSample();
    }

    private ConnectivityManager.NetworkCallback callback(String scope) {
        return new ConnectivityManager.NetworkCallback() {
            @Override public void onAvailable(Network network) {
                changed("available", scope, network, "");
                // Capabilities/link data arrive in their ordered callbacks.
            }
            @Override public void onLost(Network network) {
                if (closed) return;
                String prefix = scope + ":" + network + ":";
                last.keySet().removeIf(key -> key.startsWith(prefix));
                SlaveRuntimeLog.record("network_lost", "scope=" + scope + " net=" + network, null);
                requestSample();
            }
            @Override public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) {
                String transport = (caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ? "wifi," : "")
                    + (caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) ? "cellular," : "")
                    + (caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN) ? "vpn," : "")
                    + (caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) ? "ethernet," : "");
                changed("capabilities", scope, network, "transport=" + transport
                    + " internet=" + caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    + " validated=" + caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_VALIDATED)
                    + " metered=" + !caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_METERED));
            }
            @Override public void onLinkPropertiesChanged(Network network, LinkProperties link) {
                changed("link", scope, network, "interface=" + link.getInterfaceName()
                    + " mtu=" + link.getMtu() + " address_count=" + link.getLinkAddresses().size()
                    + " route_count=" + link.getRoutes().size());
            }
            @Override public void onBlockedStatusChanged(Network network, boolean blocked) {
                changed("blocked", scope, network, "blocked=" + blocked);
            }
        };
    }

    @Override public void close() {
        closed = true;
        if (handler != null) handler.removeCallbacksAndMessages(null);
        try { if (runtimeRegistered) context.unregisterReceiver(runtimeChanges); }
        catch (RuntimeException ignored) { }
        runtimeRegistered = false;
        try { if (defaultRegistered) manager.unregisterNetworkCallback(defaults); }
        catch (RuntimeException ignored) { }
        try { if (physicalRegistered) manager.unregisterNetworkCallback(physical); }
        catch (RuntimeException ignored) { }
        defaultRegistered = physicalRegistered = false;
        thread.quitSafely();
    }
}
