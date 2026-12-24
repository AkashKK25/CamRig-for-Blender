"""Pure motion math: axis conversion, calibration, filtering, take resampling.

Depends only on mathutils so it can be tested outside the Blender UI.
"""
import math

from mathutils import Quaternion, Vector

# ARCore world is Y-up, Blender is Z-up: (x, y, z) -> (x, -z, y).
# Camera-local axes already match (X right, Y up, looking down -Z).
AR_TO_BLENDER = Quaternion((1.0, 0.0, 0.0), math.pi / 2)

JUMP_METRES = 0.35      # a bigger step than this...
JUMP_SECONDS = 0.15     # ...in less than this is a tracking correction, not motion


def phone_pose(p, q):
    """ARCore position [x,y,z] and quaternion [x,y,z,w] -> Blender world."""
    pos = Vector((p[0], -p[2], p[1]))
    rot = AR_TO_BLENDER @ Quaternion((q[3], q[0], q[1], q[2]))
    rot.normalize()
    return pos, rot


def heading(q, steep=0.2):
    """Compass direction. Near straight up or down, the camera's top edge decides."""
    fwd = q @ Vector((0.0, 0.0, -1.0))
    way = fwd
    if math.hypot(fwd.x, fwd.y) < steep:
        way = (q @ Vector((0.0, 1.0, 0.0))) * (1.0 if fwd.z < 0 else -1.0)
    return math.atan2(-way.x, way.y)


def angles(q):
    """Camera orientation -> (pan, tilt, roll). Tilt 0 is level."""
    fwd = q @ Vector((0.0, 0.0, -1.0))
    pan = heading(q, steep=1e-4)
    tilt = math.asin(max(-1.0, min(1.0, fwd.z)))
    rest = from_angles(pan, tilt, 0.0).inverted() @ q
    roll = 2.0 * math.atan2(rest.z, rest.w)
    roll = math.atan2(math.sin(roll), math.cos(roll))
    return pan, tilt, roll


def from_angles(pan, tilt, roll):
    return (Quaternion((0.0, 0.0, 1.0), pan)
            @ Quaternion((1.0, 0.0, 0.0), math.pi / 2 + tilt)
            @ Quaternion((0.0, 0.0, 1.0), roll))


class Calibration:
    """Maps phone poses onto the camera from a chosen reference moment."""

    def __init__(self, phone_pos, phone_rot, cam_pos, cam_rot, level):
        self.ref = phone_pos.copy()
        self.base_pos = cam_pos.copy()
        self.base_rot = cam_rot.copy()
        yaw = heading(cam_rot) - heading(phone_rot)
        self.yaw = Quaternion((0.0, 0.0, 1.0), yaw)
        if level:   # tilt and roll follow gravity, exactly as the phone is held
            self.correction = Quaternion()
        else:       # keep the camera exactly where it is now
            self.correction = (self.yaw @ phone_rot).inverted() @ cam_rot
        self._last = None

    def apply(self, pos, rot, t):
        """Return (movement since reference in scene axes, camera rotation)."""
        if self._last is not None:
            last_pos, last_t = self._last
            if (t - last_t) < JUMP_SECONDS and (pos - last_pos).length > JUMP_METRES:
                self.ref += pos - last_pos
        self._last = (pos.copy(), t)
        return self.yaw @ (pos - self.ref), self.yaw @ rot @ self.correction

    def absorb(self, pos):
        """Shift the reference so that `pos` continues from the last sample."""
        if self._last is not None:
            self.ref += pos - self._last[0]
            self._last = None


def compose(move, rot, base_pos, base_rot, scale, locks):
    """Apply movement scale and axis locks. `locks` is a set of names."""
    pos = base_pos + move * scale
    for i, axis in enumerate("xyz"):
        if axis in locks:
            pos[i] = base_pos[i]
    if locks & {"pan", "tilt", "roll"}:
        now = list(angles(rot))
        base = angles(base_rot)
        for i, name in enumerate(("pan", "tilt", "roll")):
            if name in locks:
                now[i] = base[i]
        rot = from_angles(*now)
    return pos, rot


def _alpha(cutoff, dt):
    tau = 1.0 / (2.0 * math.pi * cutoff)
    return 1.0 / (1.0 + tau / dt)


class OneEuro:
    """Low-lag adaptive smoothing: heavy when still, light when moving fast."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.t = None
        self.pos = self.rot = None
        self.v_pos = self.v_rot = 0.0

    def __call__(self, pos, rot, t, amount):
        if self.t is None or amount <= 0.0 or t <= self.t or t - self.t > 0.5:
            self.t, self.pos, self.rot = t, pos.copy(), rot.copy()
            self.v_pos = self.v_rot = 0.0
            return pos, rot
        dt = t - self.t
        self.t = t
        floor = 8.0 * (1.0 - amount) ** 2 + 0.4     # Hz

        speed = (pos - self.pos).length / dt
        self.v_pos += _alpha(1.0, dt) * (speed - self.v_pos)
        self.pos = self.pos.lerp(pos, _alpha(floor + 12.0 * self.v_pos, dt))

        rot = rot.copy()
        rot.make_compatible(self.rot)
        angle = 2.0 * math.acos(min(1.0, abs(self.rot.dot(rot))))
        self.v_rot += _alpha(1.0, dt) * (angle / dt - self.v_rot)
        self.rot = self.rot.slerp(rot, _alpha(floor + 4.0 * self.v_rot, dt))
        return self.pos.copy(), self.rot.copy()


def resample(samples, first, last, fps, smoothing):
    """Samples -> one entry per whole frame, smoothed with no added lag.

    A sample is (frame, move, rot, lens, focus); frame may be fractional.
    """
    if not samples or last < first:
        return []
    out, i = [], 0
    prev_rot = samples[0][2]
    for frame in range(first, last + 1):
        while i + 1 < len(samples) and samples[i + 1][0] <= frame:
            i += 1
        a = samples[i]
        b = samples[min(i + 1, len(samples) - 1)]
        span = b[0] - a[0]
        k = max(0.0, min(1.0, (frame - a[0]) / span)) if span > 0 else 0.0
        rb = b[2].copy()
        rb.make_compatible(a[2])
        rot = a[2].slerp(rb, k)
        rot.make_compatible(prev_rot)
        prev_rot = rot
        out.append([frame, a[1].lerp(b[1], k), rot,
                    a[3] + (b[3] - a[3]) * k, a[4] + (b[4] - a[4]) * k])

    sigma = smoothing * 0.15 * fps      # in frames
    if sigma < 0.3 or len(out) < 3:
        return out
    radius = int(3 * sigma) + 1
    weights = [math.exp(-0.5 * (j / sigma) ** 2) for j in range(-radius, radius + 1)]
    result = []
    for n, row in enumerate(out):
        # Symmetric window that shrinks at the ends, so start and end stay put.
        r = min(radius, n, len(out) - 1 - n)
        total = 0.0
        pos = Vector((0.0, 0.0, 0.0))
        q = [0.0, 0.0, 0.0, 0.0]
        for j in range(-r, r + 1):
            w = weights[j + radius]
            other = out[n + j]
            total += w
            pos += other[1] * w
            for c in range(4):
                q[c] += other[2][c] * w
        rot = Quaternion(q)
        rot.normalize()
        result.append([row[0], pos / total, rot, row[3], row[4]])
    return result
