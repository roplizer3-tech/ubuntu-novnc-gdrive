#!/usr/bin/env python3
"""In-container A/B bench: drive a window drag via WS INPUT and measure VIDEO frame rate."""
import base64, hashlib, json, os, socket, struct, sys, threading, time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class Ws:
    def __init__(self, port, timeout=10.0):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET /ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               f"Origin: http://127.0.0.1:{port}\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n")
        self.sock.sendall(req.encode())
        self.buf = b""
        while b"\r\n\r\n" not in self.buf:
            self.buf += self.sock.recv(4096)
        head, self.buf = self.buf.split(b"\r\n\r\n", 1)
        assert b"101" in head.split(b"\r\n")[0], head[:80]
        self.send_vds(0x10, json.dumps({"proto": 1, "name": "bench"}).encode())

    def _exact(self, n):
        while len(self.buf) < n:
            c = self.sock.recv(65536)
            if not c:
                raise RuntimeError("closed")
            self.buf += c
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_frame(self, op, payload):
        mask = os.urandom(4)
        hdr = bytearray([0x80 | op])
        n = len(payload)
        if n < 126:
            hdr.append(0x80 | n)
        elif n <= 0xFFFF:
            hdr.append(0x80 | 126); hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127); hdr += struct.pack(">Q", n)
        hdr += mask
        self.sock.sendall(bytes(hdr) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload)))

    def send_vds(self, t, payload=b""):
        self.send_frame(2, struct.pack(">BBHII", t, 0, 0, len(payload), 0) + payload)

    def recv_vds(self):
        while True:
            b0, b1 = self._exact(2)
            op = b0 & 0x0f
            n = b1 & 0x7f
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            payload = self._exact(n)
            if op == 9:
                self.send_frame(10, payload); continue
            if op != 2:
                continue
            t, flags, _r, ln, seq = struct.unpack(">BBHII", payload[:12])
            return t, flags, seq, payload[12:12 + ln]


def mouse(kind, *vals):
    if kind == 1:
        return struct.pack(">BHH", 1, vals[0], vals[1])
    return bytes([2, vals[0], vals[1]]) + struct.pack(">HH", vals[2], vals[3])


def bench(port, seconds=6.0, warm=1.5):
    ws = Ws(port)
    deadline = time.time() + 90
    while time.time() < deadline:
        t, f, s, b = ws.recv_vds()
        if t == 2:
            break
    ws.send_vds(0x12)
    # wait for a keyframe
    while True:
        t, f, s, b = ws.recv_vds()
        if t == 3 and (f & 1):
            break
    # warmup drag
    def drag(dur):
        t0 = time.time(); i = 0
        ws.send_vds(0x11, mouse(1, 150, 44))
        ws.send_vds(0x11, mouse(2, 1, 1, 150, 44))
        while time.time() - t0 < dur:
            a = i * 0.21
            x = int(160 + 160 * (1 + __import__("math").sin(a)))
            y = int(50 + 110 * (1 + __import__("math").cos(a * 1.3)))
            ws.send_vds(0x11, mouse(1, x, y))
            i += 1
            time.sleep(0.012)
        ws.send_vds(0x11, mouse(1, 150, 44))
        time.sleep(0.05)
        ws.send_vds(0x11, mouse(2, 1, 0, 150, 44))
        return i
    drag(warm)
    stats = {"frames": 0, "bytes": 0, "keys": 0, "max_gap": 0.0, "last": None, "stop": False}
    def reader():
        while not stats["stop"]:
            try:
                t, f, s, b = ws.recv_vds()
            except Exception:
                break
            if t == 3:
                now = time.time()
                if stats["last"] is not None:
                    gap = now - stats["last"]
                    if gap > stats["max_gap"]:
                        stats["max_gap"] = gap
                stats["last"] = now
                stats["frames"] += 1
                stats["bytes"] += len(b)
                if f & 1:
                    stats["keys"] += 1
    th = threading.Thread(target=reader, daemon=True)
    th.start()
    time.sleep(0.2)
    t0 = time.time()
    moves = drag(seconds)
    el = time.time() - t0
    stats["stop"] = True
    try:
        ws.sock.shutdown(socket.SHUT_RDWR)
    except Exception:
        pass
    fps = stats["frames"] / el
    kbps = stats["bytes"] * 8 / el / 1000
    print(f"port={port} dur={el:.2f}s moves={moves} frames={stats['frames']} fps={fps:.1f} kbps={kbps:.0f} keys={stats['keys']} max_gap={stats['max_gap']*1000:.0f}ms avg={stats['bytes']/max(1,stats['frames']):.0f}B")


if __name__ == "__main__":
    bench(int(sys.argv[1]), float(sys.argv[2]) if len(sys.argv) > 2 else 6.0)
