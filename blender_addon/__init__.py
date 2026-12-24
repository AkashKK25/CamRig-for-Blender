"""PhoneCam: drive the scene camera from an Android phone running ARCore."""
import queue
import random
import time
import traceback

import bpy
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, FloatProperty, IntProperty, PointerProperty, StringProperty

from . import net, preview, session

_session = None
_ip = ""
_next_frame = 0.0


class PhoneCamSettings(bpy.types.PropertyGroup):
    port: IntProperty(name="Port", default=7007, min=1024, max=65535)
    scale: FloatProperty(name="Movement scale", default=1.0, min=0.1, max=50.0)
    smoothing: FloatProperty(name="Smoothing", default=0.35, min=0.0, max=1.0, subtype="FACTOR")
    countdown: IntProperty(name="Countdown (s)", default=3, min=0, max=30)
    apply_on_stop: BoolProperty(name="Key the take on stop", default=True)
    rec_location: BoolProperty(name="Location", default=True)
    rec_rotation: BoolProperty(name="Rotation", default=True)
    rec_lens: BoolProperty(name="Focal length", default=False)
    rec_focus: BoolProperty(name="Focus", default=False)
    lock_pan: BoolProperty(name="Pan", default=False)
    lock_tilt: BoolProperty(name="Tilt", default=False)
    lock_roll: BoolProperty(name="Roll", default=False)
    lock_x: BoolProperty(name="X", default=False)
    lock_y: BoolProperty(name="Y", default=False)
    lock_z: BoolProperty(name="Z", default=False)
    preview: BoolProperty(name="Send preview to phone", default=True)
    preview_width: IntProperty(name="Width", default=640, min=240, max=1280, step=2)
    preview_fps: IntProperty(name="Max FPS", default=30, min=5, max=60)
    preview_quality: IntProperty(name="JPEG quality", default=65, min=20, max=95)
    hide_overlays: BoolProperty(name="Hide overlays", default=True)
    pin: StringProperty(name="PIN", default="")


def _tick():
    global _next_frame
    s = _session
    if s is None:
        return None
    try:
        while True:
            try:
                msg = s.server.inbox.get_nowait()
            except queue.Empty:
                break
            try:
                s.handle(msg)
            except (KeyError, TypeError, ValueError):
                traceback.print_exc()
        s.tick()
        s.publish()
        cfg = bpy.context.scene.phonecam
        now = time.monotonic()
        if cfg.preview and s.camera and s.server.wants_frame() and now >= _next_frame:
            _next_frame = now + 1.0 / cfg.preview_fps
            data = preview.render(bpy.context.scene, s.camera, cfg.preview_width,
                                  cfg.preview_quality, cfg.hide_overlays)
            if data:
                s.server.send_frame(data)
    except Exception as error:      # never let the timer die silently
        traceback.print_exc()
        s.message = f"Error: {error}"[:80]
        s.state = "idle"
        return 0.5
    return 1.0 / 120.0


def stop_server():
    global _session
    if _session is None:
        return
    if _session.state == "recording":
        _session.stop()
    _session.server.close()
    _session = None
    preview.free()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)


class PHONECAM_OT_server(bpy.types.Operator):
    bl_idname = "phonecam.server"
    bl_label = "Start / stop server"

    def execute(self, context):
        global _session, _ip
        if _session:
            stop_server()
            return {"FINISHED"}
        cfg = context.scene.phonecam
        cfg.pin = f"{random.SystemRandom().randrange(10000):04d}"
        try:
            server = net.Server(cfg.port, cfg.pin)
        except OSError as error:
            self.report({"ERROR"}, f"Cannot open port {cfg.port}: {error}")
            return {"CANCELLED"}
        _ip = net.local_ip()
        _session = session.Session(server)
        bpy.app.timers.register(_tick)
        return {"FINISHED"}


class PHONECAM_OT_command(bpy.types.Operator):
    bl_idname = "phonecam.command"
    bl_label = "PhoneCam command"
    name: StringProperty()

    @classmethod
    def poll(cls, context):
        return _session is not None

    def execute(self, context):
        _session.command(self.name)
        if _session.message:
            self.report({"INFO"}, _session.message)
        return {"FINISHED"}


class PHONECAM_PT_panel(bpy.types.Panel):
    bl_label = "PhoneCam"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "PhoneCam"

    def draw(self, context):
        cfg = context.scene.phonecam
        col = self.layout.column()
        s = _session
        if s is None:
            col.prop(cfg, "port")
            col.operator("phonecam.server", text="Start server", icon="PLAY")
            return
        col.operator("phonecam.server", text="Stop server", icon="X")
        box = col.box()
        box.label(text=f"IP {_ip}   port {s.server.port}")
        box.label(text=f"PIN {cfg.pin}")
        box.label(text=f"Phone: {'connected' if s.server.connected else 'waiting'}, tracking {s.tracking}")
        if s.message:
            box.label(text=s.message)

        def button(layout, name, text, icon="NONE"):
            layout.operator("phonecam.command", text=text, icon=icon).name = name

        row = col.row(align=True)
        button(row, "live", "Hold" if s.live else "Live")
        button(row, "level", "Level")
        button(row, "match", "Match")
        row = col.row(align=True)
        button(row, "reset", "Reset camera")
        button(row, "sethome", "Set home")
        busy = s.state in {"countdown", "recording"}
        button(col, "record", "Stop" if busy else "Record", "SNAP_FACE" if busy else "REC")
        row = col.row(align=True)
        button(row, "play", "Play take")
        button(row, "apply", "Apply take")
        button(row, "revert", "Revert")

        col.label(text="Channels to drive and key")
        row = col.row(align=True)
        for key in ("rec_location", "rec_rotation", "rec_lens", "rec_focus"):
            row.prop(cfg, key, toggle=True)
        col.label(text="Lock")
        row = col.row(align=True)
        for key in ("lock_pan", "lock_tilt", "lock_roll", "lock_x", "lock_y", "lock_z"):
            row.prop(cfg, key, toggle=True)
        for key in ("scale", "smoothing", "countdown", "apply_on_stop"):
            col.prop(cfg, key)
        col.separator()
        col.prop(cfg, "preview")
        for key in ("preview_width", "preview_fps", "preview_quality", "hide_overlays"):
            col.prop(cfg, key)


@persistent
def _on_load(_):
    stop_server()


classes = (PhoneCamSettings, PHONECAM_OT_server, PHONECAM_OT_command, PHONECAM_PT_panel)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.phonecam = PointerProperty(type=PhoneCamSettings)
    bpy.app.handlers.load_pre.append(_on_load)


def unregister():
    stop_server()
    bpy.app.handlers.load_pre.remove(_on_load)
    del bpy.types.Scene.phonecam
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
