# SPDX-License-Identifier: GPL-3.0-or-later
"""A virtual gamepad for games, fed with the pad's own input packets (needs /dev/uinput)."""
import fcntl, math, os, struct, time

BTN = {2: 0x13B, 3: 0x13A, 4: 0x130, 5: 0x131, 6: 0x133, 7: 0x134, 12: 0x136, 13: 0x137, 14: 0x13D, 15: 0x13E}
NAMES = {2: "Menu", 3: "View", 4: "A", 5: "B", 6: "X", 7: "Y", 8: "Up", 9: "Down", 10: "Left", 11: "Right",
         12: "LB", 13: "RB", 14: "LS", 15: "RS"}
GUIDE = 0x13C
AXES = {0: (-32768, 32767, 16, 128), 1: (-32768, 32767, 16, 128), 3: (-32768, 32767, 16, 128), 4: (-32768, 32767, 16, 128),
        2: (0, 1023, 0, 0), 5: (0, 1023, 0, 0), 16: (-1, 1, 0, 0), 17: (-1, 1, 0, 0)}


class VPad:
    def __init__(self):
        self.fd = os.open("/dev/uinput", os.O_RDWR | os.O_NONBLOCK); self.old = {}
        self.effects = {}; self.playing = {}; self.gain = 0xFFFF
        for t in (1, 3, 0x15):
            fcntl.ioctl(self.fd, 0x40045564, t)                             # UI_SET_EVBIT: keys, axes, vibration
        for c in (0x50, 0x60):
            fcntl.ioctl(self.fd, 0x4004556B, c)                             # UI_SET_FFBIT: FF_RUMBLE, FF_GAIN
        for c in [*BTN.values(), GUIDE]:
            fcntl.ioctl(self.fd, 0x40045565, c)                             # UI_SET_KEYBIT
        for c, (lo, hi, fuzz, flat) in AXES.items():
            fcntl.ioctl(self.fd, 0x40045567, c)                             # UI_SET_ABSBIT
            fcntl.ioctl(self.fd, 0x401C5504, struct.pack("<HxxiiiiiI", c, 0, lo, hi, fuzz, flat, 0))   # UI_ABS_SETUP
        fcntl.ioctl(self.fd, 0x405C5503, struct.pack("<HHHH80sI", 5, 0x045E, 0x02EA, 0x0408, b"Microsoft X-Box One S pad", 16))
        fcntl.ioctl(self.fd, 0x5501)                                        # UI_DEV_CREATE

    def send(self, ev):
        out = b"".join(struct.pack("<qqHHi", 0, 0, t, c, v) for (t, c), v in ev.items() if self.old.get((t, c)) != v)
        if out:
            self.old.update(ev); os.write(self.fd, out + struct.pack("<qqHHi", 0, 0, 0, 0, 0))

    def input(self, v):
        b, lt, rt, lx, ly, rx, ry = v
        ev = {(1, c): b >> i & 1 for i, c in BTN.items()}
        ev.update({(3, 0): lx, (3, 1): ~ly, (3, 3): rx, (3, 4): ~ry, (3, 2): lt, (3, 5): rt,
                   (3, 16): (b >> 11 & 1) - (b >> 10 & 1), (3, 17): (b >> 9 & 1) - (b >> 8 & 1)})
        self.send(ev)

    def guide(self, down):
        self.send({(1, GUIDE): int(down)})

    def poll(self):
        """Take vibration requests from games. A game waits until its request is answered here."""
        while True:
            try:
                d = os.read(self.fd, 24 * 16)
            except BlockingIOError:
                return
            for i in range(0, len(d), 24):
                t, c, v = struct.unpack_from("<HHi", d, i + 16)
                if t == 0x0101 and c == 1:                                  # upload an effect
                    b = bytearray(104); struct.pack_into("<I", b, 0, v)
                    fcntl.ioctl(self.fd, 0xC06855C8, b)
                    kind, eid = struct.unpack_from("<Hh", b, 8); length, delay = struct.unpack_from("<HH", b, 18)
                    if kind == 0x50:
                        self.effects[eid] = (*struct.unpack_from("<HH", b, 24), length / 1000 or math.inf, delay / 1000)
                    struct.pack_into("<i", b, 4, 0 if kind == 0x50 else -22)
                    fcntl.ioctl(self.fd, 0x406855C9, b)
                elif t == 0x0101 and c == 2:                                # forget an effect
                    b = bytearray(12); struct.pack_into("<I", b, 0, v)
                    fcntl.ioctl(self.fd, 0xC00C55CA, b)
                    eid = struct.unpack_from("<I", b, 8)[0]; self.effects.pop(eid, None); self.playing.pop(eid, None)
                    struct.pack_into("<i", b, 4, 0); fcntl.ioctl(self.fd, 0x400C55CB, b)
                elif t == 0x15 and c == 0x60:
                    self.gain = max(0, min(v, 0xFFFF))
                elif t == 0x15 and v > 0 and c in self.effects:             # play it v times
                    _, _, length, delay = self.effects[c]; now = time.monotonic()
                    self.playing[c] = (now + delay, now + delay + length * v)
                elif t == 0x15:
                    self.playing.pop(c, None)

    def motors(self):
        """Wanted strength of the strong (left) and weak (right) motor, 0-100."""
        self.poll(); now = time.monotonic(); a = b = 0
        for eid, (start, end) in list(self.playing.items()):
            if now >= end:
                del self.playing[eid]
            elif now >= start:
                a += self.effects[eid][0]; b += self.effects[eid][1]
        return tuple(math.ceil(min(x, 0xFFFF) * self.gain / 0xFFFF * 100 / 0xFFFF) for x in (a, b))

    def close(self):
        os.close(self.fd)
