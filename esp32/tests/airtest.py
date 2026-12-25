# SPDX-License-Identifier: GPL-3.0-or-later
"""Which frames does the ESP32 really send, and does it acknowledge ours? Run through lab.sh."""
import collections, glob, os, socket, struct, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../../laptop"); sys.dont_write_bytecode = True
import probe, serial
ESP, ME = bytes.fromhex(os.environ["ESP_ADDRESS"]), bytes.fromhex("020000001234")
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.setsockopt(socket.SOL_SOCKET, 33, 8 << 20)
s.bind(("simpad", 0)); s.setblocking(False)
p = serial.Serial(glob.glob("/dev/serial/by-id/*Espressif*")[0], 115200, timeout=0); p.write(b"?\nT" + ME.hex().encode() + b"\n")
seen = collections.defaultdict(set); copies = collections.Counter(); beacons = []; acks = collections.Counter(); sent = 0; nxt = time.time() + 3; end = time.time() + 6.5; text = b""
NAME = {0x70: "pairing reply", 0x10: "connect reply", 0x88: "data", 0xC8: "null"}
while time.time() < end:
    text += p.read(4096)
    if time.time() > nxt and sent < 40:                   # a pairing request to the board, 40 times; it is not in pairing mode
        nxt += 0.04; sent += 1
        s.send(struct.pack("<BBHIB", 0, 0, 9, 4, 12) + struct.pack("<HH", 0x70, 0) + ESP + ME + ESP + b"\0\0" + b"\x70\x01")
    try: pkt = s.recv(4096)
    except BlockingIOError: time.sleep(0.0003); continue
    r = probe.parse(pkt)
    if not r or len(r[2]) < 24: continue
    rssi, is_tx, f = r
    if is_tx and f[4:10] == ESP:
        sys.path; import pair; acks["not acknowledged" if pair.Link.tx_flags(pkt) & 1 else "acknowledged"] += 1
    elif f[10:16] == ESP and not is_tx:
        if f[0] == 0x80: beacons.append((time.time(), f[24 + 22] if len(f) > 46 else -1))
        elif f[4:10] == ME:
            k = NAME.get(f[0], hex(f[0])) + (" empty" if f[0] == 0x88 and len(f) < 32 else ""); seen[k].add(f[22:24]); copies[k] += 1
print("board says:", text.decode(errors="replace").strip().replace("\n", "\n            "))
for k in seen: print("heard from the board: %-14s %2d different of 20, %d copies" % (k, len(seen[k]), copies[k]))
g = [b[0] - a[0] for a, b in zip(beacons, beacons[1:])]; print("beacons:", len(beacons), "of about 63")
print("our frames to the board:", dict(acks))
