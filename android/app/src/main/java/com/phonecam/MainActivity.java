package com.phonecam;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.opengl.GLES11Ext;
import android.opengl.GLES20;
import android.opengl.GLSurfaceView;
import android.os.Bundle;
import android.text.InputType;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.ToggleButton;

import com.google.ar.core.Anchor;
import com.google.ar.core.ArCoreApk;
import com.google.ar.core.Camera;
import com.google.ar.core.CameraConfig;
import com.google.ar.core.CameraConfigFilter;
import com.google.ar.core.Config;
import com.google.ar.core.Frame;
import com.google.ar.core.Pose;
import com.google.ar.core.Session;
import com.google.ar.core.TrackingState;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.EnumSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

import javax.microedition.khronos.egl.EGLConfig;
import javax.microedition.khronos.opengles.GL10;

public class MainActivity extends Activity implements GLSurfaceView.Renderer, Link.Listener {
    private GLSurfaceView gl;
    private ImageView preview;
    private TextView status;
    private Button recordButton;
    private Button liveButton;
    private LinearLayout settings;
    private final Map<String, ToggleButton> toggles = new LinkedHashMap<>();
    private Slider zoom, focus, scale, smoothing;

    private Session session;
    private boolean installRequested;
    private volatile Link link;
    private String linkStatus = "Tap Connect";
    private JSONObject blender;

    // GL thread only
    private int cameraTexture;
    private Anchor origin;
    private int epoch = (int) (System.currentTimeMillis() % 100000);
    private long lastFrame;
    private int width, height;
    private boolean geometryDirty = true;

    /** A labelled seek bar mapped logarithmically or linearly onto a range. */
    private final class Slider {
        final SeekBar bar;
        final TextView label;
        final String name, format;
        final float min, max;
        final boolean log;
        boolean dragging;

        Slider(LinearLayout parent, String name, String key, float min, float max,
               boolean log, String format) {
            this.name = name;
            this.min = min;
            this.max = max;
            this.log = log;
            this.format = format;
            LinearLayout row = new LinearLayout(MainActivity.this);
            label = text(name);
            label.setMinWidth(dp(130));
            bar = new SeekBar(MainActivity.this);
            bar.setMax(1000);
            row.addView(label);
            row.addView(bar, new LinearLayout.LayoutParams(0, -2, 1));
            parent.addView(row);
            bar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
                public void onProgressChanged(SeekBar b, int p, boolean fromUser) {
                    if (!fromUser) return;
                    float v = value(p / 1000f);
                    show(v);
                    set(key, v);
                }
                public void onStartTrackingTouch(SeekBar b) { dragging = true; }
                public void onStopTrackingTouch(SeekBar b) { dragging = false; }
            });
        }

        float value(float t) {
            return log ? (float) (min * Math.pow(max / min, t)) : min + (max - min) * t;
        }

        void show(float v) {
            label.setText(String.format(Locale.US, format, name, v));
        }

        void update(double v) {
            if (dragging) return;
            double c = Math.max(min, Math.min(max, v));
            double t = log ? Math.log(c / min) / Math.log(max / min) : (c - min) / (max - min);
            bar.setProgress((int) Math.round(t * 1000));
            show((float) v);
        }
    }

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        buildUi();
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    private TextView text(String s) {
        TextView t = new TextView(this);
        t.setText(s);
        t.setTextColor(Color.WHITE);
        t.setShadowLayer(4, 0, 0, Color.BLACK);
        return t;
    }

    private Button button(LinearLayout parent, String label, Runnable action) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setOnClickListener(v -> action.run());
        parent.addView(b, new LinearLayout.LayoutParams(0, -2, 1));
        return b;
    }

    private void toggle(LinearLayout parent, String label, String key) {
        ToggleButton t = new ToggleButton(this);
        t.setText(label);
        t.setTextOn("\u2713 " + label);
        t.setTextOff(label);
        t.setAllCaps(false);
        t.setOnClickListener(v -> set(key, t.isChecked()));
        parent.addView(t, new LinearLayout.LayoutParams(0, -2, 1));
        toggles.put(key, t);
    }

    private LinearLayout row(LinearLayout parent) {
        LinearLayout r = new LinearLayout(this);
        parent.addView(r);
        return r;
    }

    private void buildUi() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);

        gl = new GLSurfaceView(this);
        gl.setPreserveEGLContextOnPause(true);
        gl.setEGLContextClientVersion(2);
        gl.setRenderer(this);
        root.addView(gl);

        preview = new ImageView(this);
        preview.setScaleType(ImageView.ScaleType.FIT_CENTER);
        root.addView(preview);

        LinearLayout top = new LinearLayout(this);
        top.setOrientation(LinearLayout.VERTICAL);
        LinearLayout bar = row(top);
        button(bar, "Connect", this::askConnection);
        button(bar, "Level", () -> command("level"));
        button(bar, "Match", () -> command("match"));
        button(bar, "Reset", () -> command("reset"));
        button(bar, "Set home", () -> command("sethome"));
        button(bar, "Settings", () -> settings.setVisibility(
                settings.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE));
        status = text(linkStatus);
        status.setPadding(dp(8), 0, dp(8), 0);
        top.addView(status);
        root.addView(top, new FrameLayout.LayoutParams(-1, -2, Gravity.TOP));

        LinearLayout bottom = new LinearLayout(this);
        bottom.setOrientation(LinearLayout.VERTICAL);

        settings = new LinearLayout(this);
        settings.setOrientation(LinearLayout.VERTICAL);
        settings.setBackgroundColor(0xB0000000);
        settings.setVisibility(View.GONE);
        LinearLayout channels = row(settings);
        channels.addView(text("Key: "));
        toggle(channels, "Location", "rec_location");
        toggle(channels, "Rotation", "rec_rotation");
        toggle(channels, "Zoom", "rec_lens");
        toggle(channels, "Focus", "rec_focus");
        LinearLayout locks = row(settings);
        locks.addView(text("Lock: "));
        for (String axis : new String[]{"Pan", "Tilt", "Roll", "X", "Y", "Z"}) {
            toggle(locks, axis, "lock_" + axis.toLowerCase(Locale.US));
        }
        zoom = new Slider(settings, "Zoom", "lens", 12, 200, true, "%s %.0f mm");
        focus = new Slider(settings, "Focus", "focus", 0.1f, 100, true, "%s %.2f m");
        scale = new Slider(settings, "Move x", "scale", 0.1f, 50, true, "%s %.2f");
        smoothing = new Slider(settings, "Smoothing", "smoothing", 0, 1, false, "%s %.2f");
        bottom.addView(settings);

        LinearLayout actions = row(bottom);
        liveButton = button(actions, "Live", () -> command("live"));
        recordButton = button(actions, "\u25CF Record", () -> command("record"));
        button(actions, "Play", () -> command("play"));
        button(actions, "Apply take", () -> command("apply"));
        button(actions, "Revert", () -> command("revert"));
        root.addView(bottom, new FrameLayout.LayoutParams(-1, -2, Gravity.BOTTOM));

        setContentView(root);
    }

    private void askConnection() {
        SharedPreferences prefs = getPreferences(MODE_PRIVATE);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        EditText host = field(box, "PC IP address", prefs.getString("host", ""),
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        EditText port = field(box, "Port", prefs.getString("port", "7007"), InputType.TYPE_CLASS_NUMBER);
        EditText pin = field(box, "PIN shown in Blender", "", InputType.TYPE_CLASS_NUMBER);
        new AlertDialog.Builder(this)
                .setTitle("Connect to Blender")
                .setView(box)
                .setPositiveButton("Connect", (d, w) -> {
                    String h = host.getText().toString().trim();
                    int p;
                    try {
                        p = Integer.parseInt(port.getText().toString().trim());
                    } catch (NumberFormatException e) {
                        p = 7007;
                    }
                    if (h.isEmpty() || p < 1 || p > 65535) return;
                    prefs.edit().putString("host", h).putString("port", String.valueOf(p)).apply();
                    if (link != null) link.close();
                    link = new Link(h, p, pin.getText().toString().trim(), this);
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    private EditText field(LinearLayout parent, String hint, String value, int type) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setText(value);
        e.setInputType(type);
        e.setImeOptions(android.view.inputmethod.EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        parent.addView(e);
        return e;
    }

    // ---- to Blender --------------------------------------------------------
    private void send(JSONObject message) {
        Link l = link;
        if (l != null) l.send(message);
    }

    private void command(String name) {
        try {
            send(new JSONObject().put("type", "cmd").put("name", name));
        } catch (JSONException ignored) {
        }
    }

    private void set(String key, Object value) {
        try {
            send(new JSONObject().put("type", "set").put("key", key).put("value", value));
        } catch (JSONException ignored) {
        }
    }

    /** Volume up: record / stop. Volume down: live / hold. */
    @Override
    public boolean onKeyDown(int code, KeyEvent event) {
        if (code == KeyEvent.KEYCODE_VOLUME_UP || code == KeyEvent.KEYCODE_VOLUME_DOWN) {
            if (event.getRepeatCount() == 0) {
                command(code == KeyEvent.KEYCODE_VOLUME_UP ? "record" : "live");
            }
            return true;
        }
        return super.onKeyDown(code, event);
    }

    // ---- from Blender ------------------------------------------------------
    @Override
    public void onStatus(String text) {
        runOnUiThread(() -> {
            linkStatus = text;
            blender = null;
            status.setText(text);
        });
    }

    @Override
    public void onState(JSONObject state) {
        runOnUiThread(() -> {
            blender = state;
            String mode = state.optString("state");
            boolean busy = mode.equals("recording") || mode.equals("countdown");
            boolean live = state.optBoolean("live");
            recordButton.setText(busy ? "\u25A0 Stop" : "\u25CF Record");
            recordButton.setTextColor(busy ? Color.RED : Color.WHITE);
            liveButton.setText(live ? "Hold" : "Live");
            for (Map.Entry<String, ToggleButton> t : toggles.entrySet()) {
                t.getValue().setChecked(state.optBoolean(t.getKey()));
            }
            zoom.update(state.optDouble("lens", 50));
            focus.update(state.optDouble("focus", 10));
            scale.update(state.optDouble("scale", 1));
            smoothing.update(state.optDouble("smoothing", 0.35));

            String line = mode.equals("countdown") ? "Starting in " + state.optInt("count")
                    : mode.equals("recording") ? "REC"
                    : mode.equals("playing") ? "Playing" : live ? "Live" : "Hold";
            line += "  |  frame " + state.optInt("frame")
                    + "  |  tracking " + state.optString("tracking");
            String message = state.optString("message");
            if (!message.isEmpty()) line += "  |  " + message;
            status.setText(line);
        });
    }

    @Override
    public void onFrame(Bitmap frame) {
        runOnUiThread(() -> preview.setImageBitmap(frame));
    }

    // ---- ARCore ------------------------------------------------------------
    @Override
    protected void onResume() {
        super.onResume();
        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{Manifest.permission.CAMERA}, 1);
            return;
        }
        try {
            if (session == null) {
                if (ArCoreApk.getInstance().requestInstall(this, !installRequested)
                        == ArCoreApk.InstallStatus.INSTALL_REQUESTED) {
                    installRequested = true;
                    return;
                }
                session = new Session(this);
                preferFastCamera(session);
                Config config = session.getConfig();
                config.setUpdateMode(Config.UpdateMode.BLOCKING);
                config.setPlaneFindingMode(Config.PlaneFindingMode.DISABLED);
                config.setLightEstimationMode(Config.LightEstimationMode.DISABLED);
                session.configure(config);
            }
            session.resume();
        } catch (Exception e) {
            session = null;
            status.setText("ARCore failed: " + e.getClass().getSimpleName());
            return;
        }
        gl.onResume();
    }

    /** 60 fps tracking where the phone offers it, otherwise the default 30. */
    private static void preferFastCamera(Session s) {
        CameraConfigFilter filter = new CameraConfigFilter(s);
        filter.setTargetFps(EnumSet.of(CameraConfig.TargetFps.TARGET_FPS_60));
        List<CameraConfig> fast = s.getSupportedCameraConfigs(filter);
        if (!fast.isEmpty()) s.setCameraConfig(fast.get(0));
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (session != null) {
            gl.onPause();
            session.pause();
        }
    }

    @Override
    protected void onDestroy() {
        if (link != null) link.close();
        if (session != null) session.close();
        super.onDestroy();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        if (results.length == 0 || results[0] != PackageManager.PERMISSION_GRANTED) {
            status.setText("Camera permission is required for tracking");
            if (!shouldShowRequestPermissionRationale(Manifest.permission.CAMERA)) finish();
        }
    }

    @Override
    public void onSurfaceCreated(GL10 unused, EGLConfig config) {
        int[] ids = new int[1];
        GLES20.glGenTextures(1, ids, 0);
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, ids[0]);
        cameraTexture = ids[0];
        GLES20.glClearColor(0, 0, 0, 1);
    }

    @Override
    public void onSurfaceChanged(GL10 unused, int w, int h) {
        GLES20.glViewport(0, 0, w, h);
        width = w;
        height = h;
        geometryDirty = true;
    }

    @Override
    public void onDrawFrame(GL10 unused) {
        GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT);
        Session s = session;
        if (s == null) return;
        try {
            if (geometryDirty) {
                s.setDisplayGeometry(getWindowManager().getDefaultDisplay().getRotation(), width, height);
                geometryDirty = false;
            }
            s.setCameraTextureName(cameraTexture);
            Frame frame = s.update();
            if (frame.getTimestamp() == lastFrame) return;
            lastFrame = frame.getTimestamp();
            sendPose(s, frame);
        } catch (Exception e) {
            // Session paused or camera briefly unavailable: try the next frame.
        }
    }

    private void sendPose(Session s, Frame frame) throws JSONException {
        Camera camera = frame.getCamera();
        JSONObject msg = new JSONObject().put("type", "pose").put("t", frame.getTimestamp() / 1e9);
        if (camera.getTrackingState() != TrackingState.TRACKING) {
            send(msg.put("ok", false).put("why", camera.getTrackingFailureReason().name()
                    .toLowerCase(Locale.US).replace('_', ' ')));
            return;
        }
        Pose pose = camera.getDisplayOrientedPose();
        // Positions are measured from an anchor, which ARCore keeps correcting against drift.
        if (origin != null && origin.getTrackingState() == TrackingState.STOPPED) {
            origin.detach();
            origin = null;
        }
        if (origin == null) {
            origin = s.createAnchor(Pose.makeTranslation(pose.tx(), pose.ty(), pose.tz()));
            epoch++;
        }
        if (origin.getTrackingState() != TrackingState.TRACKING) return;
        Pose p = origin.getPose().inverse().compose(pose);
        msg.put("ok", true).put("e", epoch)
                .put("p", new JSONArray().put(p.tx()).put(p.ty()).put(p.tz()))
                .put("q", new JSONArray().put(p.qx()).put(p.qy()).put(p.qz()).put(p.qw()));
        send(msg);
    }
}
