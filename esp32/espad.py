#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""espad.py [pair] - use the Xbox pad through the ESP32 adapter on USB. Runs as a normal user; Ctrl+C stops it."""
import glob, os, select, signal, struct, sys, termios, time, tty
HERE = os.path.dirname(os.path.realpath(__file__)); sys.path.insert(0, HERE + "/../laptop"); sys.dont_write_bytecode = True
import vpad

QUIET = os.environ.get("QUIET_NOTES") == "1"
say = lambda *a: print(time.strftime("%H:%M:%S"), *a, flush=True)


def port():
    p = (glob.glob("/dev/serial/by-id/*Espressif*") or [None])[0]
    if not p:
        return None
    fd = os.open(p, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    tty.setraw(fd); a = termios.tcgetattr(fd); a[2] = a[2] & ~termios.HUPCL | termios.CLOCAL; termios.tcsetattr(fd, termios.TCSANOW, a)
    termios.tcflush(fd, termios.TCIFLUSH)
    return fd


def main():
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    pad = None; motors = (0, 0); told = 0; reports = 0; fd = None; buf = b""; seen = 0
    if len(sys.argv) > 1 and sys.argv[1] not in ("pair", "mac"):
        sys.exit(__doc__)
    try:
        while True:
            if fd is None:
                try:
                    fd = port()
                except OSError:
                    fd = None
                if fd is None:
                    time.sleep(0.5); continue
                buf = b""; os.write(fd, b"?\n")
                if sys.argv[1:2] == ["mac"]:
                    os.write(fd, b"K" + sys.argv[2].replace(":", "").encode() + b"\n")      # another pad, for tests
                if sys.argv[1:2] == ["pair"]:
                    os.write(fd, b"P\n"); say("Hold the pairing button until the light blinks fast.")
                else:
                    say("Adapter found. Press the Xbox button on the pad.")
            select.select([fd] + ([pad.fd] if pad else []), [], [], 0.05)
            try:
                buf += os.read(fd, 4096)
            except BlockingIOError:
                pass
            except OSError:
                say("adapter unplugged"); os.close(fd); fd = None
                if pad:
                    pad.close(); pad = None
                continue
            *lines, buf = buf.split(b"\n")
            for l in lines:
                l = l.strip().decode("ascii", "replace")
                if l[:1] == "I" and len(l) == 29:
                    v = struct.unpack("<HHHhhhh", bytes.fromhex(l[1:])); reports += 1; seen |= v[0]
                    if not pad:
                        pad = vpad.VPad(); say("The pad works now.")
                    pad.input(v)
                elif l[:1] == "G" and pad:
                    pad.guide(l[1:] == "1"); seen |= l[1:] == "1"
                elif l[:1] == "S":
                    say("adapter:", l[1:])
                    if l.startswith("Sgone") and pad:
                        pad.input((0,) * 7); pad.guide(False)
                elif l[:1] == "#" and not QUIET:
                    say("  note:", l[1:])
            if pad:
                m = pad.motors(); now = time.monotonic()
                if m != motors or (m != (0, 0) and now - told > 0.5):
                    motors = m; told = now; os.write(fd, b"V%d,%d\n" % m)
    except KeyboardInterrupt:
        pass
    finally:
        if fd is not None:
            try:
                os.write(fd, b"V0,0\n?\n"); time.sleep(0.3)
                for l in os.read(fd, 9999).decode("ascii", "replace").splitlines():
                    if l[:1] == "#":
                        say("  statistics:", l[1:])
            except OSError:
                pass
        say("input changes:", reports, "| pressed:", " ".join([n for b, n in vpad.NAMES.items() if seen >> b & 1] + ["Xbox"] * (seen & 1)) or "nothing")
        if pad:
            pad.close()


main()
