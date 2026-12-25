# SPDX-License-Identifier: GPL-3.0-or-later
"""Simulated pad that insists on each step: pair, connect, announce, power on, input."""
import os, socket, struct, time
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.bind(("simpad", 0)); s.settimeout(0.02)
me = bytes.fromhex("020000001234"); rt = struct.pack("<BBHIB", 0, 0, 9, 4, 12)
import sys
# air: a real card plays the pad; it cannot hear beacons or send nulls
REAL = "real" in sys.argv; hung = 0; STRICT = "strict" in sys.argv or REAL; AIR = "air" in sys.argv; ka = 0; sq = 0; answered = 0; DEAF = "deaf" in sys.argv; STUB = "stubborn" in sys.argv or DEAF; T0 = time.time(); ign = 0; heard = 0
st, last, host, n = "paired" if "already" in sys.argv else "scan", 0, None, 0; mask = 0
def say(x): print("   [fakepad]", x, flush=True)
def mg(sub, b): s.send(rt + struct.pack("<HH", sub << 4, 0) + host + me + host + b"\0\0" + b)
def da(b): s.send(rt + struct.pack("<HH", 0x0188, 0) + host + me + host + b"\0\0\0\0" + b)
# a real pad's answer to "identify yourself"
IDENT = [bytes.fromhex(x) for x in ['04f01d3aba011000010000000000000000000000ba007b0016001f00200027002d004a0000000000000000000201000000010001000006010203040607050104', '04a01dba003a05060a011a0057696e646f77732e58626f782e496e7075742e47616d657061640356ff7697fd9b8145ad45b645bba526d62c402e08df07e145a5', '04a01dba0074aba3127af197b5e71ff3b88673e940a9f82f21263acfb7021700200e000100100000000000000000000000000000001700093c00010008000000', '04b01d0cae01000000000000000000000000', '04a01d00ba01']]
end = time.time() + 50; ident = False; TAPS = "taps" in sys.argv; held = k = guided = 0; down_at = 0
while time.time() < end:
    now = time.time()
    if STRICT and st in ("announce", "on") and now - ka > 0.008: ka = now; sq = (sq + 16) & 0xffff; s.send(rt + struct.pack("<HH", 0x1188 if AIR else 0x11c8, 160) + host + me + host + struct.pack("<H", sq) + b"\0\0")
    if st == "hung" and now - hung > 3: st = "paired"
    if STUB and st == "announce" and heard and now - heard > 0.6: say("host vanished, reconnecting"); st = "paired"
    if st == "announce" and now - last > 0.3 and not REAL and (not STRICT or answered > 5) and (not STUB or now - T0 > (20 if DEAF else 32)): last = now; da(bytes([2, 0x20, 1, 28]) + me + b"\0\0" + struct.pack("<HH", 0x45e, 0x2dd) + b"\1\0" * 8)
    if REAL and st == "on" and now - down_at > 0.5:      # like the real one: gives up without regular packets
        say("no packets for 0.5 s, giving up"); mg(10, b"\x0b\0\0\0"); st = "paired"; last = now - 2
    if st == "on" and "sweep" in sys.argv:              # every control on its own, 0.2 s each, then rest
        k0 = int((now - T0) / 0.2) % 60 - 12; v = [0] * 7
        if 0 <= k0 < 28 and k0 % 2 == 0: v[0] = 1 << (2 + k0 // 2)
        elif 30 <= k0 < 34 and k0 % 2 == 0: v[1 + (k0 - 30) // 2] = 1023
        elif 34 <= k0 < 42 and k0 % 2 == 0: v[3 + (k0 - 34) // 2] = 20000
        if v != held: held = v; n += 1; da(bytes([0x20, 0, n % 255 + 1, 14]) + struct.pack("<HHHhhhh", *v)); say("SENT %s" % v)
        if k0 == 43 and guided < 2: guided += 1; da(bytes([7, 0x30, 9, 2, guided & 1, 0x5b]))
    elif st == "on" and "still" in sys.argv: pass
    elif st == "on" and TAPS:             # reports only changes: 0.1 s taps, every second release gets lost
        ph = (now - T0) % 1.0; b = 0x10 if ph < 0.1 else 0
        if b != held:
            held = b; k += not b; lost = not b and k % 2
            if not lost: n += 1; da(bytes([0x20, 0, n % 255 + 1, 14]) + struct.pack("<H", b) + bytes(12))
    elif st == "on" and now - last > 0.02:
        last = now; n += 1
        da(bytes([0x20, 0, n % 255 + 1, 14]) + struct.pack("<HHHhhhh", 0x10 if n // 40 % 2 else 0, 0, n % 1024, n, -n, 5, -5))
        if n == 150 and "quits" in sys.argv: say("switched off by the user"); mg(10, b"\x08\0"); st = "off"
        if n == 50: da(bytes([7, 0x30, 9, 2, 1, 0x5b]))
    if AIR and st == "paired" and now - last > 2:
        host = bytes.fromhex(os.environ["ESP_ADDRESS"]); last = now; say("connecting"); mg(0, b"\x10\x0f\x08" + bytes(11))
    try: p = s.recv(4096)
    except OSError: continue
    f = p[struct.unpack_from("<H", p, 2)[0]:]
    if len(f) < 26: continue
    i = f.find(bytes.fromhex("dd100050f211"))
    if f[0] == 0x80 and i > 0:
        host = f[10:16]; flag = f[i + 8]; heard = now
        if st == "scan" and flag == 1 and now - last > 2: last = now; ("mute" in sys.argv or mg(7, b"\x70\x01")); say("asking to pair")
        if "wants7" in sys.argv and st == "paired" and flag == 1: st = "scan"
        if "shy" in sys.argv and st == "paired" and flag == 1: say("offered again"); st = "scan"
        if "shy" not in sys.argv and st == "paired" and flag == 0 and now - last > 1 and ("picky" not in sys.argv or i == 38) and ("wants7" not in sys.argv or mask == 7): last = now; say("beacon says pairing done, connecting"); mg(0, b"\x31\0\1\0\0\0")
    elif f[4:10] == me:
        if f[0] == 0x88: down_at = now
        if f[0] == 0x70 and f[24:26] == b"\x70\x02" and st == "scan" and STUB and ign < 1: ign += 1; say("ignoring reply")
        elif f[0] == 0x70 and f[24:26] == b"\x70\x02" and st == "scan" and now - last < 0.03: say("pair reply " + f[24:].hex()); st = "paired"; mask = f[29]
        elif f[0] == 0x10 and st == "paired": say("connect reply " + f[24:].hex()); st = "announce"
        elif REAL and f[0] == 0x88 and len(f) == 26:
            say("EMPTY DATA FRAME, going silent"); st = "hung"; hung = now
        elif f[0] == 0xc8 or f[0] == 0x88 and len(f) == 26:
            answered += 1
            if answered == 1: say("first keep-alive answered")
        elif REAL and f[0] == 0x88 and f[26] == 4 and len(f) >= 30:
            say("asked to identify"); ident = True; st = "announce"; da(IDENT[0])
        elif REAL and f[0] == 0x88 and f[26] == 1 and f[31] == 4:
            left = struct.unpack_from("<H", f, 37)[0]; say("identify acknowledged, left %d" % left)
            [da(x) for x in (IDENT[1:4] if left else IDENT[4:])]
        elif REAL and f[0] == 0x88 and f[26] == 5 and not ident: say("power on before identify, ignored")
        elif f[0] == 0x88 and f[26] == 5:
            TAPS or say("%.1f power " % (now - T0) + f[26:].hex()); st = "on" if f[30] == 0 else "off"
            if TAPS and st == "on": n += 1; da(bytes([0x20, 0, n % 255 + 1, 14]) + struct.pack("<H", held) + bytes(12))
        elif f[0] == 0x88 and f[26] == 9: say("%.2f vibration left %d right %d (%s)" % (now - T0, f[34], f[35], f[26:].hex()))
        elif f[0] == 0x88 and f[26] in (1, 10): say("got " + f[26:].hex())
