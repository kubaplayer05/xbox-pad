# SPDX-License-Identifier: GPL-3.0-or-later
"""tapcheck.py SECONDS - how long does each button press last, as a game sees it?"""
import os, struct, sys, time
end = time.time() + float(sys.argv[1]); fd = None; down = {}; D = []; N = ["A", "B", "X", "Y", "LB", "RB", "View", "Menu", "Xbox", "LS", "RS"]
while time.time() < end:
    try:
        if fd is None: fd = os.open("/dev/input/js0", os.O_RDONLY | os.O_NONBLOCK)
        b = os.read(fd, 512)
    except BlockingIOError: time.sleep(0.0005); continue
    except OSError: fd = None; time.sleep(0.2); continue
    for i in range(0, len(b), 8):
        _, v, t, n = struct.unpack("<IhBB", b[i:i + 8]); now = time.time()
        if t == 1 and v: down[n] = now
        elif t == 1 and n in down: D.append((round((now - down.pop(n)) * 1e3), N[n] if n < 11 else str(n)))
d = sorted(x for x, _ in D)
if d: print("presses %d | how long (ms): median %d, 90%% %d, longest %s" % (len(d), d[len(d) // 2], d[len(d) * 9 // 10], sorted(D, reverse=True)[:6]))
print("per button:", {n: sum(m == n for _, m in D) for n in sorted({m for _, m in D})}, "still held:", list(down))
