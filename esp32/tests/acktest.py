# SPDX-License-Identifier: GPL-3.0-or-later
"""Does the ESP32 receive and acknowledge frames sent to it? Which beacons does this card let through? Run through lab.sh."""
import collections, glob, os, socket, struct, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)) + "/../../laptop"); sys.dont_write_bytecode = True
import pair, probe, serial
ESP, ME = bytes.fromhex(os.environ["ESP_ADDRESS"]), bytes.fromhex("020000001234")
s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3)); s.setsockopt(socket.SOL_SOCKET, 33, 8 << 20)
s.bind(("simpad", 0)); s.setblocking(False)
p = serial.Serial(glob.glob("/dev/serial/by-id/*Espressif*")[0], 115200, timeout=0); p.write(b"?\n"); time.sleep(0.2); p.read(9999)
KINDS = [("pairing request", 0x0070, b"\x70\x01"), ("connect request", 0x0000, b"\x10\x0f\x08" + bytes(11)), ("data", 0x0188, b"\0\0\x20\0\1\0"), ("probe request", 0x0040, b"\0\0\1\1\x0c")]
acks = collections.Counter(); bc = collections.Counter(); text = b""; q = [(k, i) for i in range(12) for k in range(len(KINDS))]; nxt = time.time() + 0.2; cur = None; end = time.time() + 5.5
while time.time() < end:
    if q and time.time() > nxt:
        cur = q.pop(0)[0]; nxt = time.time() + 0.09; n, fc, b = KINDS[cur]
        s.send(struct.pack("<BBHIB", 0, 0, 9, 4, 12) + struct.pack("<HH", fc, 0) + ESP + ME + ESP + b"\0\0" + b)
    try: pkt = s.recv(4096)
    except BlockingIOError: time.sleep(0.0003); continue
    r = probe.parse(pkt)
    if not r or len(r[2]) < 24: continue
    _, is_tx, f = r
    if is_tx and f[4:10] == ESP: acks[(KINDS[cur][0], "NOT acknowledged" if pair.Link.tx_flags(pkt) & 1 else "acknowledged")] += 1
    elif f[0] == 0x80: bc[f[10:16].hex()[-4:]] += 1
p.write(b"?\n"); time.sleep(0.3); print("board:", p.read(9999).decode(errors="replace").strip())
print("frames to the board:", dict(acks)); print("beacons by sender (last 4 digits):", dict(bc))
