#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""rumbletest.py - make the pad vibrate the way a game does. Runs as a normal user."""
import fcntl, glob, os, struct, sys, time

name = lambda e: open(f"/sys/class/input/{os.path.basename(e)}/device/name").read()
dev = next((e for e in glob.glob("/dev/input/event*") if "X-Box" in name(e)), None)
if not dev:
    sys.exit("the pad is not connected")
fd = os.open(dev, os.O_RDWR)

def effect(strong, weak, ms):
    b = bytearray(48); struct.pack_into("<Hh", b, 0, 0x50, -1); struct.pack_into("<HH", b, 10, ms, 0)
    struct.pack_into("<HH", b, 16, strong, weak); fcntl.ioctl(fd, 0x40304580, b)
    return struct.unpack_from("<h", b, 2)[0]

def play(e, n=1):
    os.write(fd, struct.pack("<qqHHi", 0, 0, 0x15, e, n))

say = lambda *a: print(time.strftime("%H:%M:%S"), *a, flush=True)
F = 0xFFFF
say("1: strong motor (left), 1.5 s"); play(effect(F, 0, 1500)); time.sleep(3)
say("2: weak motor (right), 1.5 s"); play(effect(0, F, 1500)); time.sleep(3)
say("3: both, 4 s without a pause"); play(effect(F, F, 4000)); time.sleep(5.5)
say("4: five short pulses"); e = effect(F, F, 120)
for _ in range(5):
    play(e); time.sleep(0.4)
time.sleep(1.5)
say("5: both, getting stronger")
for k in range(1, 6):
    e = effect(F * k // 5, F * k // 5, 700); play(e); time.sleep(0.7)
time.sleep(1); say("6: endless, stopped after 1 s"); e = effect(F, F, 0); play(e); time.sleep(1); play(e, 0); say("done, it must be still now")
time.sleep(1.5)
