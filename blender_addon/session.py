"""Runs on Blender's main thread: live drive, takes, keyframing."""
import math
import time

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import motion

TOGGLES = ("rec_location", "rec_rotation", "rec_lens", "rec_focus",
           "lock_pan", "lock_tilt", "lock_roll", "lock_x", "lock_y", "lock_z")
VALUES = {"scale": (0.1, 50.0), "smoothing": (0.0, 1.0)}


def camera_pose(cam):
    """Camera location and rotation in its own (parent) space."""
    mode = cam.rotation_mode
    if mode == "QUATERNION":
        rot = cam.rotation_quaternion.normalized()
    elif mode == "AXIS_ANGLE":
        a = cam.rotation_axis_angle
        rot = Quaternion((a[1], a[2], a[3]), a[0])
    else:
        rot = cam.rotation_euler.to_quaternion()
    return cam.location.copy(), rot


def rotation_path(cam):
    return {"QUATERNION": "rotation_quaternion",
            "AXIS_ANGLE": "rotation_axis_angle"}.get(cam.rotation_mode, "rotation_euler")


def set_rotation(cam, rot):
    """Set rotation in whatever mode the camera uses, without 360 flips."""
    mode = cam.rotation_mode
    if mode == "QUATERNION":
        rot = rot.copy()
        rot.make_compatible(cam.rotation_quaternion)
        cam.rotation_quaternion = rot
    elif mode == "AXIS_ANGLE":
        axis, angle = rot.to_axis_angle()
        cam.rotation_axis_angle = (angle, *axis)
    else:
        cam.rotation_euler = rot.to_euler(mode, cam.rotation_euler)


class Snapshot:
    """Enough of a camera to put it back."""

    def __init__(self, cam):
        self.pos, self.rot = camera_pose(cam)
        self.euler = cam.rotation_euler.copy()
        self.lens = cam.data.lens
        self.focus = cam.data.dof.focus_distance

    def restore(self, cam):
        cam.location = self.pos
        if cam.rotation_mode not in {"QUATERNION", "AXIS_ANGLE"}:
            cam.rotation_euler = self.euler
        else:
            set_rotation(cam, self.rot)
        cam.data.lens = self.lens
        cam.data.dof.focus_distance = self.focus


class Take:
    def __init__(self, cam, start, end, calib, number):
        self.cam_name = cam.name
        self.start = start
        self.end = start
        self.limit = end
        self.calib = calib
        self.number = number
        self.snapshot = Snapshot(cam)
        self.samples = []       # (frame, move, rot, lens, focus)
        self.undo = []          # (on camera data?, previous action name, slot id)

    @property
    def cam(self):
        return bpy.data.objects.get(self.cam_name)


def keep_copy(cam, on_data, name):
    """Switch to a copy of the current action; return how to get back."""
    block = cam.data if on_data else cam
    ad = block.animation_data or block.animation_data_create()
    old = ad.action
    slot = ad.action_slot.identifier if old and ad.action_slot else None
    if old:
        old.use_fake_user = True            # survive a save so Revert works
        new = old.copy()
        new.use_fake_user = False
        new.name = name
        ad.action = new
        if slot:
            ad.action_slot = new.slots[slot]
    return (on_data, old.name if old else None, slot)


def revert(take):
    cam = take.cam
    if cam is None or not take.undo:
        take.undo = []
        return
    for on_data, old_name, slot in take.undo:
        ad = (cam.data if on_data else cam).animation_data
        if ad is None:
            continue
        new = ad.action
        old = bpy.data.actions.get(old_name) if old_name else None
        ad.action = old
        if old and slot:
            ad.action_slot = old.slots[slot]
        if new and new != old and new.users == 0:
            bpy.data.actions.remove(new)
    take.snapshot.restore(cam)
    take.undo = []


def apply_take(scene, take):
    """Key the ticked channels only. Safe to repeat with other settings."""
    s = scene.phonecam
    revert(take)
    if take.cam is None:
        return 0
    fps = scene.render.fps / scene.render.fps_base
    rows = motion.resample(take.samples, take.start, take.end, fps, s.smoothing)
    obj_paths = [s.rec_location, s.rec_rotation]
    data_paths = [s.rec_lens, s.rec_focus]
    if not rows or not any(obj_paths + data_paths):
        return 0
    cam, data = take.cam, take.cam.data
    name = f"{cam.name}_take{take.number}"
    if any(obj_paths):
        take.undo.append(keep_copy(cam, False, name))
    if any(data_paths):
        take.undo.append(keep_copy(cam, True, name + "_lens"))

    locks = {n for n in ("pan", "tilt", "roll", "x", "y", "z") if getattr(s, "lock_" + n)}
    snap, calib = take.snapshot, take.calib
    cam.location = snap.pos
    set_rotation(cam, snap.rot)
    if cam.rotation_mode not in {"QUATERNION", "AXIS_ANGLE"}:
        cam.rotation_euler = snap.euler
    for frame, move, rot, lens, focus in rows:
        pos, rot = motion.compose(move, rot, calib.base_pos, calib.base_rot, s.scale, locks)
        if s.rec_location:
            cam.location = pos
            cam.keyframe_insert("location", frame=frame)
        if s.rec_rotation:
            set_rotation(cam, rot)
            cam.keyframe_insert(rotation_path(cam), frame=frame)
        if s.rec_lens:
            data.lens = lens
            data.keyframe_insert("lens", frame=frame)
        if s.rec_focus:
            data.dof.focus_distance = focus
            data.keyframe_insert("dof.focus_distance", frame=frame)
    return len(rows)


class Session:
    def __init__(self, server):
        self.server = server
        self.live = False
        self.state = "idle"         # idle | countdown | recording | playing
        self.calib = None
        self.filter = motion.OneEuro()
        self.phone = None           # latest (pos, rot, t)
        self.output = None          # latest (move, rot)
        self.tracking = "no phone"
        self.epoch = None
        self.take = None
        self.takes = 0
        self.home = None
        self.message = ""
        self._pending_level = None
        self._t0 = 0.0
        self._sent = None
        self._sent_at = 0.0

    # ---- helpers -------------------------------------------------------
    @property
    def scene(self):
        return bpy.context.scene

    @property
    def camera(self):
        cam = self.scene.camera
        return cam if cam and cam.type == "CAMERA" else None

    def calibrate(self, level):
        """Start following from the current camera pose."""
        cam = self.camera
        if not cam:
            self.message = "Scene has no active camera"
            return False
        if not self.phone:
            self.message = "Waiting for phone tracking"
            return False
        if self.home is None:
            self.home = (cam.name, Snapshot(cam))
        pos, rot = camera_pose(cam)
        self.calib = motion.Calibration(self.phone[0], self.phone[1], pos, rot, level)
        self.filter.reset()
        self.output = None
        self.live = True
        self.message = ""
        return True

    def _goto(self, frame):
        self.scene.frame_set(int(frame))

    # ---- commands ------------------------------------------------------
    def command(self, name):
        if self.state in {"countdown", "recording"}:
            if name in {"record", "stop"}:
                self.stop()
            return
        if self.state == "playing":
            self.state = "idle"
            self._goto(self._play_from)
            if name == "play":
                return
        if name == "live":
            if self.live:
                self.live = False
            else:
                self.calibrate(level=False)
        elif name == "level":
            self.calibrate(level=True)
        elif name == "match":
            self.calibrate(level=False)
        elif name == "reset":
            self.live = False
            if self.home and self.camera and self.home[0] == self.camera.name:
                self.home[1].restore(self.camera)
        elif name == "sethome" and self.camera:
            self.home = (self.camera.name, Snapshot(self.camera))
            self.message = "Home set"
        elif name == "record":
            self.record()
        elif name == "apply" and self.take and self.take.cam:
            self.live = False
            n = apply_take(self.scene, self.take)
            self._goto(self.take.start)
            self.message = f"Keyed {n} frames" if n else "Nothing to key"
        elif name == "revert" and self.take and self.take.cam:
            self.live = False
            revert(self.take)
            self._goto(self.take.start)
            self.message = "Take reverted"
        elif name == "play":
            self.live = False
            self._play_from = self.scene.frame_current
            self._goto(self.take.start if self.take else self.scene.frame_start)
            self._t0 = time.monotonic()
            self.state = "playing"

    def record(self):
        if not self.camera or not self.phone:
            self.message = "Need a camera and phone tracking"
            return
        self.state = "countdown"
        self._t0 = time.monotonic() + self.scene.phonecam.countdown
        self.message = ""

    def _begin(self):
        scene, cam = self.scene, self.camera
        if not cam or not self.phone or (not self.live and not self.calibrate(level=False)):
            self.state = "idle"
            return
        start = scene.frame_current
        if start >= scene.frame_end:
            start = scene.frame_start
        # Start from what is on screen for the channels the phone is driving.
        s = scene.phonecam
        seen_pos, seen_rot = camera_pose(cam)
        self._goto(start)
        if s.rec_location:
            cam.location = seen_pos
        if s.rec_rotation:
            set_rotation(cam, seen_rot)
        self.takes += 1
        pos, rot = camera_pose(cam)
        # Re-reference so the take starts exactly where the camera is now.
        self.calib = motion.Calibration(self.phone[0], self.phone[1], pos, rot, level=False)
        self.filter.reset()
        self.output = None
        self.take = Take(cam, start, scene.frame_end, self.calib, self.takes)
        self.state = "recording"
        self._t0 = time.monotonic()
        self._sample(self.phone)

    def stop(self):
        was = self.state
        self.state = "idle"
        if was != "recording":
            return
        take = self.take
        self.live = False       # otherwise the phone would pull the camera away
        if self.scene.phonecam.apply_on_stop:
            n = apply_take(self.scene, take)
            self.message = f"Take {take.number}: keyed {n} frames"
        else:
            self.message = f"Take {take.number} held, not keyed"
        self._goto(take.start)
        if not take.undo and take.cam:
            take.snapshot.restore(take.cam)

    def _elapsed_frames(self):
        r = self.scene.render
        return (time.monotonic() - self._t0) * r.fps / r.fps_base

    def _sample(self, phone):
        move, rot = self.calib.apply(*phone)
        frame = self.take.start + self._elapsed_frames()
        data = self.take.cam.data
        self.take.samples.append((frame, move, rot, data.lens, data.dof.focus_distance))
        self.output = (move, rot)

    # ---- incoming ------------------------------------------------------
    def handle(self, msg):
        kind = msg.get("type")
        if kind == "pose":
            self._pose(msg)
        elif kind == "cmd":
            self.command(msg.get("name"))
        elif kind == "set":
            self._set(msg.get("key"), msg.get("value"))
        elif kind == "hello":
            self.message = ""
            self._sent = None
        elif kind == "gone":
            if self.state == "recording":
                self.stop()
            self.state = "idle"
            self.live = False
            self.phone = self.calib = None
            self.tracking = "no phone"

    def _pose(self, msg):
        if not msg.get("ok"):
            self.tracking = str(msg.get("why", "lost"))[:40]
            return
        self.tracking = "ok"
        p, q, t = msg["p"], msg["q"], float(msg["t"])
        if len(p) != 3 or len(q) != 4 or not all(math.isfinite(v) for v in (*p, *q, t)):
            return
        pos, rot = motion.phone_pose(p, q)
        if msg.get("e") != self.epoch:      # phone moved its origin
            self.epoch = msg.get("e")
            if self.calib:
                self.calib.absorb(pos)
        self.phone = (pos, rot, t)
        if not self.live or not self.calib:
            return
        if self.state == "recording":
            self._sample(self.phone)
        else:
            self.output = self.calib.apply(*self.phone)

    def _set(self, key, value):
        s, cam = self.scene.phonecam, self.camera
        if key in TOGGLES:
            setattr(s, key, bool(value))
            return
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        if key in VALUES:
            lo, hi = VALUES[key]
            setattr(s, key, min(hi, max(lo, value)))
        elif key == "lens" and cam:
            cam.data.lens = min(300.0, max(8.0, value))
            s.rec_lens = True
        elif key == "focus" and cam:
            cam.data.dof.use_dof = True
            cam.data.dof.focus_distance = min(1000.0, max(0.05, value))
            s.rec_focus = True

    # ---- per tick ------------------------------------------------------
    def tick(self):
        scene = self.scene
        now = time.monotonic()
        cam = self.camera
        if self.state == "recording" and (not cam or cam.name != self.take.cam_name):
            self.stop()     # camera was switched or deleted mid-take
        if self.state == "countdown" and now >= self._t0:
            self._begin()
        elif self.state in {"recording", "playing"}:
            first = self.take.start if self.take else scene.frame_start
            last = self.take.limit if self.state == "recording" else (
                self.take.end if self.take else scene.frame_end)
            frame = min(last, first + int(self._elapsed_frames()))
            if frame != scene.frame_current:
                s = scene.phonecam
                lens = (cam.data.lens, cam.data.dof.focus_distance) if cam else None
                self._goto(frame)
                # The phone's zoom and focus must survive the frame change.
                if self.state == "recording" and lens:
                    if s.rec_lens:
                        cam.data.lens = lens[0]
                    if s.rec_focus:
                        cam.data.dof.focus_distance = lens[1]
            if self.state == "recording":
                self.take.end = max(self.take.end, frame)
                if frame >= last:
                    self.stop()
            elif frame >= last:
                self.state = "idle"
                self._goto(self._play_from)
        self._drive()

    def _drive(self):
        cam = self.camera
        if not (self.live and self.output and self.calib and cam):
            return
        if self.state == "playing":
            return
        s = self.scene.phonecam
        move, rot = self.output
        move, rot = self.filter(move, rot, self.phone[2], s.smoothing)
        locks = {n for n in ("pan", "tilt", "roll", "x", "y", "z") if getattr(s, "lock_" + n)}
        pos, rot = motion.compose(move, rot, self.calib.base_pos, self.calib.base_rot,
                                  s.scale, locks)
        # Unticked channels are left alone so existing animation keeps playing.
        if s.rec_location:
            cam.location = pos
        if s.rec_rotation:
            set_rotation(cam, rot)

    def publish(self):
        now = time.monotonic()
        if now - self._sent_at < 0.1:
            return
        s, cam, scene = self.scene.phonecam, self.camera, self.scene
        state = {k: getattr(s, k) for k in TOGGLES}
        state.update(
            scale=round(s.scale, 2), smoothing=round(s.smoothing, 2),
            live=self.live, state=self.state, frame=scene.frame_current,
            message=self.message, tracking=self.tracking,
            lens=round(cam.data.lens, 1) if cam else 50,
            focus=round(cam.data.dof.focus_distance, 2) if cam else 10,
            count=max(0, math.ceil(self._t0 - now)) if self.state == "countdown" else 0,
        )
        if state != self._sent:
            self._sent, self._sent_at = state, now
            self.server.send_state(state)
