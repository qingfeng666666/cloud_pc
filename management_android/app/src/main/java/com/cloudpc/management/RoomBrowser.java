package com.cloudpc.management;

import android.util.Base64;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.RejectedExecutionException;

/** Runs the private same-origin HTTP adapter used by the assistant WebView. */
final class RoomBrowser implements AutoCloseable {
    interface Request {
        JSONObject execute(JSONObject body) throws Exception;
    }

    private static final int MAX_BODY = 24 * 1024;
    private final ServerSocket server;
    private final ExecutorService workers = Executors.newFixedThreadPool(4);
    private final String authority, origin, prefix;
    private final Request request;

    RoomBrowser(Request request) throws IOException {
        this.request = request;
        server = new ServerSocket(0, 8, InetAddress.getByName("127.0.0.1"));
        authority = "127.0.0.1:" + server.getLocalPort();
        origin = "http://" + authority;
        prefix = "/" + UUID.randomUUID() + "/";
        new Thread(this::accept, "assistant-ui-loopback").start();
    }

    String url() {
        return origin + prefix;
    }

    boolean owns(String url) {
        return url.startsWith(url());
    }

    private void accept() {
        while (!server.isClosed()) {
            try {
                Socket socket = server.accept();
                try {
                    workers.execute(() -> serve(socket));
                } catch (RejectedExecutionException ex) {
                    socket.close();
                }
            } catch (IOException ex) {
                if (!server.isClosed()) RuntimeLog.write("room_ui_accept", "", ex);
                return;
            }
        }
    }

    private void serve(Socket socket) {
        try (socket) {
            socket.setSoTimeout(12000);
            DataInputStream stream = new DataInputStream(new BufferedInputStream(socket.getInputStream()));
            String[] first = line(stream).split(" ", 3);
            if (first.length != 3) return;
            String method = first[0], target = first[1];
            Map<String, String> headers = new HashMap<>();
            int total = 0;
            while (true) {
                String line = line(stream);
                if (line.isEmpty()) break;
                int divider = line.indexOf(':');
                total += line.length();
                if (divider < 1 || total > 16384) return;
                String key = line.substring(0, divider).toLowerCase(Locale.ROOT);
                if (headers.putIfAbsent(key, line.substring(divider + 1).trim()) != null) return;
            }
            OutputStream out = socket.getOutputStream();
            String site = headers.getOrDefault("sec-fetch-site", "none");
            boolean navigation = method.equals("GET") && (target.equals(prefix) || target.startsWith(prefix + "?"));
            if (!authority.equals(headers.get("host")) || !target.startsWith(prefix)
                    || !origin.equals(headers.getOrDefault("origin", origin))
                    || (!site.equals("none") && !site.equals("same-origin") && !navigation)
                    || headers.containsKey("transfer-encoding")) {
                sendError(out, 403, "页面请求无效", navigation);
                return;
            }
            if (!method.equals("GET") && !method.equals("POST") && !method.equals("PUT")) {
                sendError(out, 405, "页面请求方法无效", navigation);
                return;
            }
            try {
                int length = Integer.parseInt(headers.getOrDefault("content-length", "0"));
                if (length < 0 || length > MAX_BODY) {
                    sendError(out, 413, "页面请求过大", navigation);
                    return;
                }
                byte[] body = new byte[length];
                stream.readFully(body);
                JSONObject answer = request.execute(new JSONObject()
                    .put("method", method).put("target", target.substring(prefix.length() - 1))
                    .put("body", new String(body, StandardCharsets.UTF_8))
                    .put("authorization", headers.getOrDefault("authorization", ""))
                    .put("consumer_id", headers.getOrDefault("x-consumer-id", ""))
                    .put("consumer_epoch", headers.getOrDefault("x-consumer-epoch", "")));
                if (!answer.optBoolean("ok")) {
                    sendError(out, 503, answer.optString("error", "管理界面未连接主机"), navigation);
                    return;
                }
                int status = answer.getInt("status");
                String mime = navigation && status != 200 ? "text/plain; charset=utf-8" : answer.getString("mime");
                send(out, status, mime, Base64.decode(answer.getString("data_b64"), Base64.DEFAULT));
            } catch (Exception ex) {
                sendError(out, 502, "个人助手请求失败，请确认云电脑主机和本机管理连接", navigation);
            }
        } catch (IOException ignored) {
            // Closing the WebView can cancel in-flight requests.
        }
    }

    private static String line(InputStream stream) throws IOException {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        for (int next; (next = stream.read()) >= 0; ) {
            if (next == '\n') return buffer.toString("US-ASCII");
            if (buffer.size() >= 8192) throw new IOException("HTTP line too long");
            if (next != '\r') buffer.write(next);
        }
        throw new EOFException();
    }

    private static void sendError(OutputStream out, int status, String text, boolean navigation) throws IOException {
        byte[] data = ("{\"error\":" + JSONObject.quote(text) + "}").getBytes(StandardCharsets.UTF_8);
        send(out, status, navigation ? "text/plain; charset=utf-8" : "application/json; charset=utf-8", data);
    }

    private static void send(OutputStream out, int status, String mime, byte[] data) throws IOException {
        if (status < 200 || status > 599 || !mime.matches("[a-zA-Z0-9/;= ._-]+")) throw new IOException("Invalid response");
        String header = "HTTP/1.1 " + status + " Response\r\nConnection: close\r\nContent-Type: " + mime
            + "\r\nContent-Length: " + data.length + "\r\nCache-Control: no-store"
            + "\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n\r\n";
        out.write(header.getBytes(StandardCharsets.US_ASCII));
        out.write(data);
        out.flush();
    }

    @Override public void close() {
        try { server.close(); } catch (IOException ignored) {}
        workers.shutdownNow();
    }
}
