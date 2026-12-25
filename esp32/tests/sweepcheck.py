# SPDX-License-Identifier: GPL-3.0-or-later
"""sweepcheck.py SECONDS - which control does Linux report for each one the simulated pad moves?"""
import glob, os, struct, sys, time
from collections import OrderedDict
K = {0x130: "A", 0x131: "B", 0x133: "X", 0x134: "Y", 0x136: "LB", 0x137: "RB", 0x13A: "View", 0x13B: "Menu", 0x13C: "Xbox", 0x13D: "LS", 0x13E: "RS"}
X = {(16, -1): "Left", (16, 1): "Right", (17, -1): "Up", (17, 1): "Down", (2, 1): "LT", (5, 1): "RT", (0, 1): "LX right", (1, -1): "LY up", (3, 1): "RX right", (4, -1): "RY up"}
WANT = "Menu View A B X Y Up Down Left Right LB RB LS RS LT RT|LX right|LY up|RX right|RY up|Xbox".replace("|", ",").split(",")
WANT = WANT[0].split() + WANT[1:]
ev = next(e for e in glob.glob("/dev/input/event*") if "X-Box 360" in open(f"/sys/class/input/{os.path.basename(e)}/device/name").read())
fd = os.open(ev, os.O_RDONLY | os.O_NONBLOCK); end = time.time() + float(sys.argv[1]); seq = []; val = {}
while time.time() < end:
    try: d = os.read(fd, 1536)
    except BlockingIOError: time.sleep(0.002); continue
    for i in range(0, len(d), 24):
        t, c, v = struct.unpack_from("<HHi", d, i + 16)
        n = K.get(c, hex(c)) if t == 1 and v else X.get((c, (v > 0) - (v < 0)), f"axis {c} {v}") if t == 3 and abs(v) > (0 if c > 5 else 100) else None
        if n: seq.append(n); val[n] = v
i = seq.index("Menu") if "Menu" in seq else 0; got = list(OrderedDict.fromkeys(seq[i:]))
print("expected:", " ".join(WANT)); print("got:     ", " ".join(got)); print("ALL CORRECT" if got == WANT else "DIFFERENT"); print("values:", {k: v for k, v in val.items() if k not in K.values()})
