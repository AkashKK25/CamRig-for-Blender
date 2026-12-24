"""TCP link to the phone. No Blender calls here: it runs on background threads.

Phone -> PC: one JSON object per line.
PC -> phone: 1 byte type (1 = JSON state, 2 = JPEG), 4 byte length, payload.
"""
import json
import queue
import select
import socket
import struct
import threading
import time

JSON_PACKET = 1
JPEG_PACKET = 2
MAX_LINE = 4096
MAX_UNACKED = 2      # preview frames in flight; keeps latency from piling up


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))    # sends nothing, just picks a route
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class Server:
    def __init__(self, port, pin):
        self.pin = str(pin)
        self.inbox = queue.Queue(maxsize=600)
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._client = None
        self._state = None
        self._jpeg = None
        self._unacked = 0
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):      # Windows
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            self._sock.bind(("0.0.0.0", port))
        except OSError:
            self._sock.close()
            raise
        self.port = self._sock.getsockname()[1]
        self._sock.listen(1)
        self._sock.settimeout(0.2)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    @property
    def connected(self):
        return self._client is not None

    def wants_frame(self):
        return self.connected and self._jpeg is None and self._unacked < MAX_UNACKED

    def send_frame(self, data):
        with self._lock:
            self._jpeg = data

    def send_state(self, state):
        with self._lock:
            self._state = json.dumps(state).encode()

    def close(self):
        self._stop.set()
        self._thread.join(timeout=2)
        self._sock.close()

    def _run(self):
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except OSError:
                continue
            try:
                self._serve(conn)
            except (OSError, ValueError):
                pass
            finally:
                if self._client is conn:
                    self._client = None
                    self._put({"type": "gone"})
                conn.close()

    def _put(self, msg):
        try:
            self.inbox.put_nowait(msg)
        except queue.Full:
            try:
                self.inbox.get_nowait()
            except queue.Empty:
                pass
            self.inbox.put_nowait(msg)

    def _serve(self, conn):
        conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        conn.settimeout(5)
        heard = time.monotonic()
        buf = b""
        authed = False
        while not self._stop.is_set():
            # Free the single slot if a peer never logs in or silently vanishes.
            if time.monotonic() - heard > (10 if authed else 3):
                return
            if select.select([conn], [], [], 0.005)[0]:
                chunk = conn.recv(8192)
                if not chunk:
                    return
                if authed:
                    heard = time.monotonic()
                buf += chunk
                *lines, buf = buf.split(b"\n")
                if len(buf) > MAX_LINE:
                    return
                for line in lines:
                    msg = json.loads(line)
                    if not isinstance(msg, dict):
                        return
                    if not authed:
                        if msg.get("type") != "hello" or str(msg.get("pin")) != self.pin:
                            self._write(conn, JSON_PACKET, b'{"error":"Wrong PIN"}')
                            self._stop.wait(1.0)        # slows PIN guessing
                            return
                        authed = True
                        heard = time.monotonic()
                        with self._lock:
                            self._jpeg, self._unacked = None, 0
                        self._client = conn
                        self._put({"type": "hello"})
                    elif msg.get("type") == "ack":
                        self._unacked = max(0, self._unacked - 1)
                    else:
                        self._put(msg)
            if not authed:
                continue
            with self._lock:
                state, self._state = self._state, None
                jpeg, self._jpeg = self._jpeg, None
                if jpeg is not None:
                    self._unacked += 1
            if state is not None:
                self._write(conn, JSON_PACKET, state)
            if jpeg is not None:
                self._write(conn, JPEG_PACKET, jpeg)

    @staticmethod
    def _write(conn, kind, payload):
        conn.sendall(struct.pack(">BI", kind, len(payload)) + payload)
