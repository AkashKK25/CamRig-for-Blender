package com.phonecam;

import android.graphics.Bitmap;
import android.graphics.BitmapFactory;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.DataInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;

/** TCP link to the Blender add-on. Reconnects until closed. */
final class Link {
    interface Listener {
        void onStatus(String text);
        void onState(JSONObject state);
        void onFrame(Bitmap frame);
    }

    private final String host;
    private final int port;
    private final String pin;
    private final Listener listener;
    private final LinkedBlockingQueue<String> outbox = new LinkedBlockingQueue<>(120);
    private volatile boolean running = true;
    private volatile boolean connected;
    private volatile Socket socket;

    Link(String host, int port, String pin, Listener listener) {
        this.host = host;
        this.port = port;
        this.pin = pin;
        this.listener = listener;
        new Thread(this::run, "phonecam-link").start();
    }

    void send(JSONObject message) {
        if (!connected) return;
        String line = message.toString();
        // Old poses are worthless: if the link stalls, drop the oldest.
        while (!outbox.offer(line)) outbox.poll();
    }

    void close() {
        running = false;
        closeSocket();
    }

    private void closeSocket() {
        connected = false;
        Socket s = socket;
        if (s != null) {
            try {
                s.close();
            } catch (IOException ignored) {
            }
        }
    }

    private void run() {
        while (running) {
            listener.onStatus("Connecting to " + host + ":" + port + "...");
            Thread writer = null;
            try (Socket s = new Socket()) {
                socket = s;
                if (!running) return;
                s.setTcpNoDelay(true);
                s.connect(new InetSocketAddress(host, port), 3000);
                OutputStream out = s.getOutputStream();
                JSONObject hello = new JSONObject().put("type", "hello").put("pin", pin);
                write(out, hello.toString());
                outbox.clear();
                connected = true;
                writer = new Thread(() -> pump(s, out), "phonecam-send");
                writer.start();
                read(new DataInputStream(s.getInputStream()));
            } catch (IOException | JSONException e) {
                if (running) listener.onStatus("Not connected: " + e.getMessage());
            } finally {
                closeSocket();
                if (writer != null) writer.interrupt();
            }
            try {
                Thread.sleep(1500);
            } catch (InterruptedException e) {
                return;
            }
        }
    }

    private void write(OutputStream out, String line) throws IOException {
        out.write((line + "\n").getBytes(StandardCharsets.UTF_8));
    }

    private void pump(Socket s, OutputStream out) {
        try {
            while (running && !s.isClosed()) {
                String line = outbox.poll(200, TimeUnit.MILLISECONDS);
                if (line != null) write(out, line);
            }
        } catch (IOException e) {
            closeSocket();
        } catch (InterruptedException ignored) {
        }
    }

    private void read(DataInputStream in) throws IOException, JSONException {
        byte[] data = new byte[64 * 1024];
        while (running) {
            int kind = in.readUnsignedByte();
            int length = in.readInt();
            if (length < 0 || length > 8 * 1024 * 1024) throw new IOException("Bad packet");
            if (length > data.length) data = new byte[length];
            in.readFully(data, 0, length);
            if (kind == 1) {
                JSONObject state = new JSONObject(new String(data, 0, length, StandardCharsets.UTF_8));
                if (state.has("error")) {
                    running = false;
                    listener.onStatus(state.getString("error") + ". Tap Connect to retry.");
                    return;
                }
                listener.onState(state);
            } else if (kind == 2) {
                Bitmap frame = BitmapFactory.decodeByteArray(data, 0, length);
                if (frame != null) listener.onFrame(frame);
                send(new JSONObject().put("type", "ack"));
            }
        }
    }
}
