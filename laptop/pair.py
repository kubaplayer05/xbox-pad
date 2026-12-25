#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Pair and connect an Xbox One pad to an ordinary Wi-Fi card (channel 1).

pair.py run IFACE    needs root; cuts IFACE's Wi-Fi and restores it afterwards
Only answers pads that address us with a strong signal. Saves only frames to
or from that pad.
"""
import collections, gc, json, math, os, select, signal, socket, struct, sys, time
import probe
from probe import AP, MON, log, sh, parse, beacon, drop_ifaces, restore, notify

CHAN = int(os.environ.get("CHAN", "149"))
FREQ = 5000 + 5 * CHAN if CHAN > 14 else 2407 + 5 * CHAN
KEEP = os.environ.get("KEEP", "1") == "1"      # stay connected to the router, use a second channel
IFTYPE = "__p2pgo" if KEEP else "__ap"
TOTAL = int(os.environ.get("TOTAL_SECS", "75"))
PLAY = int(os.environ.get("PLAY_SECS", "15"))
MIN_RSSI = -62
# Pairing reply variants: 6 bytes that look like a bitmap of channels the pad may search
MASKS = os.environ.get("MASKS", "010f8fff871f,ffffffffffff").split(",")
HINTS = bytes.fromhex(os.environ.get("HINTS", "a53099"))   # three channel numbers in the beacon
WAKE = int(os.environ.get("WAKE_SECS", "18"))      # first wait for an already paired pad
REOFFER = int(os.environ.get("REOFFER_SECS", "26"))  # the pad visits a channel only every 10-15 s


HYBRID = float(os.environ.get("HYBRID_SECS", "9999"))  # then add exact dongle beacons to the card's own
SNIFF = os.environ.get("SNIFF") == "1"          # exact dongle beacon, record all pad traffic
KNOWN = bytes.fromhex(os.environ.get("PAD", "").replace(":", ""))


# Timed replies: the pad asks 2.9 ms after our beacon and then listens for about 0.5 ms.
SCHED = os.environ.get("SCHED", "1") == "1"
AIM = float(os.environ.get("AIM_US", "2850"))   # lands about 0.25 ms later, just after the request
# Seconds between regular packets to the pad, and when to ask for its current state
MODES = dict(old=(0.1, "seconds"), new=(0.1, "changes"), rare=(1, "seconds"))
FOREVER = os.environ.get("FOREVER") == "1"      # everyday use: until the pad is gone, nothing recorded
IDLE = int(os.environ.get("IDLE_SECS", "60"))   # then give the internet back after this long without the pad
EARLY = os.environ.get("EARLY", "0") == "1"     # send connect replies before the pad asks
PHASE, PER = 66667, 102400                      # our beacon's place in the card's receive clock (us)
ONCE = struct.pack("<BBHIBBH", 0, 0, 12, (1 << 2) | (1 << 15), 12, 0, 0x0008)   # 6 Mbit/s, no ack


class NL:
    """Just enough nl80211 to do what `iw` cannot."""
    def __init__(self):
        self.s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 16)
        self.s.bind((0, 0)); self.s.settimeout(2); self.seq = 0
        r = self.call(16, 3, [(2, b"nl80211\0")], ack=False)
        off = 20
        while off + 4 <= len(r):
            l, t = struct.unpack_from("<HH", r, off)
            if t == 1:
                self.fam = struct.unpack_from("<H", r, off + 4)[0]
            off += (l + 3) & ~3

    def call(self, fam, cmd, attrs, ack=True):
        self.seq += 1
        b = struct.pack("<BBH", cmd, 1, 0)
        for t, v in attrs:
            b += struct.pack("<HH", len(v) + 4, t) + v + b"\0" * (-len(v) % 4)
        self.s.send(struct.pack("<IHHII", len(b) + 16, fam, 5 if ack else 1, self.seq, 0) + b)
        while True:
            r = self.s.recv(65536)
            _, typ, _, seq, _ = struct.unpack_from("<IHHII", r)
            if seq != self.seq:
                continue
            if typ == 2:
                return struct.unpack_from("<i", r, 16)[0]
            if not ack:
                return r

    def do(self, what, cmd, attrs):
        idx = struct.pack("<I", socket.if_nametoindex(AP))
        try:
            rc = self.call(self.fam, cmd, [(3, idx)] + attrs)
        except OSError as e:
            rc = e
        if rc:
            log("  kernel refused", what, rc)
        return rc == 0


class Link:
    def __init__(self, mac, nl):
        self.mac, self.nl = mac, nl
        self.pad = KNOWN or None; self.paired = WAKE > 0; self.pair_flag = None
        self.frames = []; self.t0 = time.monotonic()
        self.seq = 0; self.gseq = 0
        self.acked = {}            # kind -> True/False from the last tx report
        self.sent = {}             # kind -> time last sent
        self.counts = {}; self.acks = {}; self.kinds = {}; self.any_ack = None; self.ack_log = -9; self.clock = collections.deque(); self.next_tx = None; self.missed = 0; self.variant = 0; self.sent_any = False; self.outq = []; self.req_at = -9; self.assoc_req = None; self.assoc_ok = False; self.inflight = 0; self.flood_at = 0; self.flooded = 0; self.assumed = False; self.in_at = 0; self.power_at = 0; self.mode = MODES[os.environ.get("MODE", "new")]; self.trial_name = None; self.asked = 2; self.change_at = 0; self.vpad = None; self.motors = (0, 0); self.motor_due = math.inf; self.motor_at = self.motor_left = self.rumbles = 0; self.seen = 0; self.lo = self.hi = None; self.hello_at = 0; self.spells = []; self.gip_seq = None; self.lost_in = 0; self.gaps = collections.deque(maxlen=50000); self.holes = collections.deque(maxlen=20000); self.nulls = 0; self.null_free = True; self.null_at = -9; self.null_acks = [0, 0]; self.link_rx = 0; self.last_rx = 0; self.last_seq = None; self.poked = 0; self.assoc_at = None; self.done = False; self.pair_acked = None; self.offered = 0; self.stage = set(); self.inputs = 0; self.last_input = None; self.first_input = None

    def reach(self, s, extra=""):
        if s not in self.stage:
            self.stage.add(s); log(f"  *** {s} {extra}")

    def note(self, d, fr, **k):
        if len(self.frames) < 3000 and not FOREVER:
            self.frames.append(dict(t=round(time.monotonic() - self.t0, 4), dir=d, frame=fr[:160].hex(), **k))

    def up_sniff(self):
        self.use_sta = False; self.pair_flag = 0 if self.paired else 1
        if sh("iw", "phy", self.phy, "interface", "add", MON, "type", "monitor")[0]:
            return False
        sh("nmcli", "device", "set", MON, "managed", "no", quiet=True)
        sh("ip", "link", "set", MON, "up")
        if sh("iw", "dev", MON, "set", "freq", str(FREQ))[0]:
            return False
        self.s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
        self.s.bind((MON, 0)); self.next_beacon = time.monotonic(); self.beacons = 0; self.hybrid = False
        return True

    def tick(self):
        """Send the beacon every 102.4 ms, exactly as the dongle formats it."""
        now = time.monotonic()
        if now < self.next_beacon:
            return
        self.next_beacon = max(self.next_beacon + 0.1024, now)
        fr = bytearray(b"".join(self.beacon())); struct.pack_into("<Q", fr, 24, int((now - self.t0) * 1e6))
        try:
            self.s.send(struct.pack("<BBHIBBH", 0, 0, 12, (1 << 2) | (1 << 15), 12, 0, 8) + fr); self.beacons += 1
        except OSError as e:
            log("  beacon failed", e)

    def up(self, use_sta, width):
        self.use_sta = use_sta; self.pair_flag = 0 if self.paired else 1
        phy = self.phy
        if sh("iw", "phy", phy, "interface", "add", AP, "type", IFTYPE, "addr", self.mac.hex(":"))[0]:
            return False
        for _ in range(5):
            if sh("nmcli", "device", "set", AP, "managed", "no", quiet=True)[0] == 0:
                break
            time.sleep(0.2)
        time.sleep(0.3)
        sh("ip", "link", "set", AP, "down"); sh("iw", "dev", AP, "set", "type", IFTYPE)
        try:
            open(f"/proc/sys/net/ipv6/conf/{AP}/disable_ipv6", "w").write("1")
        except OSError:
            pass
        sh("ip", "link", "set", AP, "up")
        head, tail = self.beacon()
        if sh("iw", "dev", AP, "ap", "start", "XBOX", str(FREQ), width, "100", "1", "hidden-ssid",
              "head", head.hex())[0]:
            return False
        self.nl.do("6 Mbit/s basic rates", 25, [(36, bytes([12, 24, 48]))])
        self.nl.do("beacon update", 14, [(14, head)]); self.tune()
        self.clock.clear(); self.next_tx = None
        if use_sta and self.pad:
            self.add_station(); self.sta = True
        sh("iw", "dev", AP, "set", "txpower", "fixed", "1000", quiet=True)
        if sh("iw", "phy", phy, "interface", "add", MON, "type", "monitor")[0]:
            return False
        sh("nmcli", "device", "set", MON, "managed", "no", quiet=True)
        sh("ip", "link", "set", MON, "up")
        self.s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
        try:
            self.s.setsockopt(socket.SOL_SOCKET, 33, 8 << 20)      # SO_RCVBUFFORCE
        except OSError:
            pass
        self.s.bind((MON, 0)); self.next_beacon = time.monotonic(); self.beacons = 0; self.hybrid = False
        return True

    def down(self):
        if getattr(self, "s", None):
            got, lost = struct.unpack("II", self.s.getsockopt(263, 6, 8))   # PACKET_STATISTICS
            log("  capture: received", got, "lost", lost, "kinds", dict(sorted(self.kinds.items(), key=lambda x: -x[1])[:8]))
            self.s.close(); self.s = None
        drop_ifaces()

    def beacon(self):
        head, tail = beacon(self.mac, CHAN)
        tail = bytearray(tail); tail[8] = self.pair_flag; tail[9:12] = HINTS
        # In front of the field Linux inserts, so it sits where the dongle has it
        return head + bytes(tail), b""

    def set_pair(self, flag):
        if flag == self.pair_flag:
            return
        self.pair_flag = flag
        if SNIFF:
            return log("  beacon pairing flag ->", flag)
        head, tail = self.beacon()
        ok = self.nl.do("beacon update", 14, [(14, head)])
        log("  beacon pairing flag ->", flag, "ok" if ok else "failed")

    def tx(self, kind, fr):
        """Send a frame. Management replies go out twice without waiting for an
        ack (fast, 6 Mbit/s) and once through the kernel with ack and retries."""
        t = time.monotonic()
        try:
            if fr[0] & 0x0C == 0:
                once = struct.pack("<BBHIBBH", 0, 0, 12, (1 << 2) | (1 << 15), 12, 0, 0x0008) + fr
                self.s.send(once); self.s.send(once)
                if SNIFF:
                    self.s.send(once)
                else:
                    self.nl.do(kind, 59, [(38, struct.pack("<I", FREQ)), (51, fr)])
            else:
                self.s.send(struct.pack("<BBHIB", 0, 0, 9, 1 << 2, 12) + fr)
        except OSError as e:
            log("  send failed", kind, e)
        self.sent[kind] = t; self.note("tx", fr, kind=kind)

    def mgmt(self, sub, body):
        return struct.pack("<HH", sub << 4, 0) + self.pad + self.mac + self.mac + b"\0\0" + body

    def gip(self, cmd, opts, data, seq=None):
        if seq is None:
            self.gseq = self.gseq % 255 + 1; seq = self.gseq
        body = bytes([cmd, opts, seq, len(data)]) + data
        hdr = struct.pack("<HH", 0x0288, 144) + self.pad + self.mac + self.mac + b"\0\0" + b"\0\0"
        self.outq.append((f"gip{cmd:02x}", hdr + body))       # sent when the pad is next awake

    def add_station(self):
        flags = (1 << 1) | (1 << 3) | (1 << 5) | (1 << 7)
        rates = bytes([2, 4, 11, 22, 12, 18, 24, 36, 48, 72, 96, 108])
        self.nl.do("station entry", 19, [(6, self.pad), (19, rates), (18, struct.pack("<H", 1)),
                                         (16, struct.pack("<H", 1)), (67, struct.pack("<II", flags, flags))])

    def on_gip(self, d):
        while len(d) >= 4:
            cmd, opts, seq = d[0], d[1], d[2]
            off, vals = 3, []
            for _ in range(2 if opts & 0x80 else 1):
                v = sh_ = 0
                while off < len(d):
                    b = d[off]; off += 1; v |= (b & 0x7F) << sh_; sh_ += 7
                    if not b & 0x80:
                        break
                vals.append(v)
            n = vals[0]; p = d[off:off + n]
            if cmd == 0 or len(p) < n:
                return
            d = d[off + n:]
            if opts & 0x10:
                pos, left = n, 0
                if opts & 0x80:
                    if opts & 0x40:
                        self.total = vals[1]
                    else:
                        pos += vals[1]
                    left = max(0, getattr(self, "total", 0) - pos)
                cid = opts & 0x0F
                self.gip(0x01, 0x20 | cid, struct.pack("<BBBHHH", 0, cmd, 0x20 | cid, pos, 0, left), seq)
            if cmd == 0x04 and opts & 0x80 and n == 0:
                self.reach("PAD IDENTIFIED ITSELF"); self.power()
            elif cmd == 0x02:
                if len(p) >= 28:
                    self.reach("PAD ANNOUNCED ITSELF", "vendor %04x product %04x" % struct.unpack_from("<HH", p, 8))
                if time.monotonic() - self.sent.get("gip05", 0) > 0.5:
                    self.gip(0x05, 0x20, b"\x00"); self.gip(0x0A, 0x20, b"\x00\x01\x14")
            elif cmd == 0x20 and len(p) >= 14:
                v = struct.unpack_from("<HHHhhhh", p); self.inputs += 1; now = time.monotonic()
                if self.gip_seq is not None:
                    self.lost_in += max(0, (seq - self.gip_seq) % 255 - 1); self.gaps.append(now - self.in_at)
                self.gip_seq = seq; self.in_at = now
                if v != self.last_input:
                    self.change_at = now; self.asked = 0
                if self.first_input is None:
                    self.first_input = time.monotonic()
                    try:
                        import vpad; self.vpad = vpad.VPad(); log("  virtual gamepad created")
                    except Exception as e:
                        log("  no virtual gamepad:", repr(e))
                    self.reach("INPUT RECEIVED")
                    notify("The pad is connected" if FOREVER else "It's connected! Press every button and move both sticks now")
                if FOREVER:
                    pass
                elif self.last_input is None or v[0] != self.last_input[0] or self.inputs % 100 == 0:
                    log("   input buttons=%04x lt=%d rt=%d left=%d,%d right=%d,%d" % v)
                self.last_input = v; self.seen |= v[0]
                self.lo = [min(x) for x in zip(self.lo or v[1:], v[1:])]; self.hi = [max(x) for x in zip(self.hi or v[1:], v[1:])]
                if self.vpad:
                    self.vpad.input(v)
            elif cmd == 0x07:
                self.seen |= 1; FOREVER or log("   Xbox button", p.hex())
                if self.vpad:
                    self.vpad.guide(p[:1] != b"\0")
            else:
                k = f"other packet type {cmd:02x}"
                self.reach(k, f"opts {opts:02x} {p[:40].hex()}")

    def fast(self, pkt):
        """The pad listens for only about 0.5 ms after each frame it sends."""
        n = pkt[2] | pkt[3] << 8
        k = (pkt[n], pkt[n + 4:n + 10] == self.mac, pkt[n + 10:n + 16] == self.mac)
        self.kinds[k] = self.kinds.get(k, 0) + 1
        if pkt[n + 4:n + 10] != self.mac:
            return
        fc, src = pkt[n], pkt[n + 10:n + 16]
        if FOREVER and src != KNOWN:
            return                                   # only this one pad
        if fc == 0x70 and pkt[n + 24:n + 26] == b"\x70\x01":
            self.pad = src; self.req_at = time.monotonic(); self.any_ack = None; self.assumed = False
        elif fc in (0x00, 0x20):
            self.pad = src; self.assoc_req = time.monotonic(); self.assoc_ok = False; self.assoc_at = self.assoc_at or self.assoc_req
            if SCHED:                                # also answer at once, in case it asks off schedule
                self.send(self.mgmt(1 if fc == 0 else 3, struct.pack("<HHH", 0, 0x0110, 0x0F00) + b"\0" * 8))
            self.hello()
        elif fc & 0x0C == 0x08 and src == self.pad:
            if not self.assoc_at:                    # still connected from the previous stage
                self.assoc_at = time.monotonic(); self.assoc_ok = True; self.hello()
            now = time.monotonic(); self.link_rx += 1
            if self.last_rx > self.hello_at and now - self.last_rx > 0.02:
                self.holes.append((round((now - self.last_rx) * 1e3), time.strftime("%H:%M:%S")))
            self.last_rx = now
            if self.outq:
                self.flush()
            elif self.ask_due(now):
                # The pad reports only changes. "Switch on" makes it send its current state, so a
                # button release lost on the air is corrected soon. This also covers a missed start.
                self.power_at = self.null_at = now; self.asked += 1; self.gip(0x05, 0x20, b"\x00"); self.flush()
            elif now - self.null_at > self.mode[0]:  # with one packet per second the pad leaves
                self.null_at = now; self.gip(0x0A, 0x20, b"\x00\x01\x14"); self.flush()
            # No empty data frames here: the pad goes silent for seconds after one

    def rumble(self):
        """Pass vibration on. Each command lasts at most 2.55 s and is renewed every second, so the
        pad stops by itself if we vanish. A stop is sent three times, in case one gets lost."""
        now = time.monotonic(); m = self.vpad.motors()
        if m != self.motors:
            self.motors = m; self.motor_due = now; self.motor_left = 3
        if now < self.motor_due or now - self.motor_at < 0.01:       # its firmware needs 10 ms in between
            return
        self.outq = [q for q in self.outq if q[0] != "gip09"]
        self.gip(0x09, 0x00, bytes([0, 0x0F, 0, 0, *m, 0xFF, 0, 0])); self.motor_at = now; self.rumbles += 1
        self.motor_left -= m == (0, 0)
        self.motor_due = now + 1 if m != (0, 0) else now + 0.1 if self.motor_left else math.inf

    def ask_due(self, now):
        """Ask for the state 0.15 s and 0.4 s after the last change, then once a second."""
        if self.mode[1] == "changes" and self.asked < 2:
            return now - self.change_at > (0.15, 0.4)[self.asked] and now - self.power_at > 0.1
        return now - self.in_at > 1 and now - self.power_at > 1

    def trial(self, now):
        """TRIAL="12:old,20:new": switch the way of keeping the link alive, to compare them on the real pad."""
        t, name = now - self.first_input, None
        for part in os.environ["TRIAL"].split(","):
            secs, name = part.split(":"); t -= float(secs)
            if t < 0:
                break
        if name != self.trial_name:
            self.trial_name = name; self.mode = MODES[name]; log("  === way of keeping the link alive:", name, self.mode)

    def flush(self):
        while self.outq:
            kind, fr = self.outq.pop(0); self.nulls += 1; self.tx(kind, fr)

    def hello(self):
        """Ask the pad to identify itself, then switch it on. Order matters: identifying cancels
        an earlier power-on. on_gip switches it on again once it has identified itself."""
        now = time.monotonic()
        if now - self.hello_at < 0.05:
            return                                   # a repeat of the same request
        if self.hello_at:
            self.spells.append(round(max(self.last_rx - self.hello_at, 0), 2))
        self.hello_at = self.power_at = now; self.gip_seq = None; self.outq.clear()
        self.gip(0x04, 0x20, b""); self.gip(0x05, 0x20, b"\x00")

    def power(self):
        self.power_at = time.monotonic()
        self.gip(0x05, 0x20, b"\x00"); self.gip(0x0A, 0x20, b"\x00\x01\x14")

    def tune(self):
        """Repeat unacknowledged frames every ~0.25 ms instead of backing off."""
        idx = struct.pack("<I", socket.if_nametoindex(AP))
        for ac in range(4):
            a = b"".join(struct.pack("<HH", 4 + len(v), t) + v + b"\0" * (-len(v) % 4) for t, v in
                         ((1, bytes([ac])), (2, b"\0\0"), (3, b"\1\0"), (4, b"\3\0"), (5, b"\2")))
            rc = self.nl.call(self.nl.fam, 2, [(3, idx), (37, struct.pack("<HH", 4 + len(a), 1) + a)])
            if rc:
                log("  kernel refused queue settings", rc); break

    def flood(self):
        """Keep replies in flight, so one is on the air when the pad listens."""
        now = time.monotonic()
        if not self.assoc_ok and (self.assoc_req or (EARLY and self.pair_acked)):   # normally only once it asked
            if not SCHED and now - self.assoc_req > 3:
                return
            kind, fr = "connect-reply", self.mgmt(1, struct.pack("<HHH", 0, 0x0110, 0x0F00) + b"\0" * 8)
        elif self.pair_flag and self.pad and not self.pair_acked:
            kind, fr = "pair-reply", self.mgmt(7, bytes.fromhex("7002" "004555" + MASKS[self.variant]))
        else:
            return
        if SCHED:
            t = time.monotonic_ns() / 1000
            if self.next_tx is None:
                self.next_tx = self.next_slot(t)
            elif t >= self.next_tx:
                late = t - self.next_tx
                if late < 60:
                    self.send(fr); self.flooded += 1
                else:
                    self.missed += 1
                self.next_tx = self.next_slot(t + 20000)
            return
        if now - self.flood_at > 0.5:
            self.inflight = 0                       # reports got lost
        if self.inflight < 3 and now - self.flood_at > 0.0004:
            self.flood_at = now; self.inflight += 1; self.flooded += 1
            self.send(fr)

    def send(self, fr):
        try:
            self.s.send(struct.pack("<BBHIB", 0, 0, 9, 1 << 2, 12) + fr)
        except OSError as e:
            log("  send failed", e)

    def stamp(self, pkt, t):
        """Learn the card's receive clock from any frame that carries it."""
        if not pkt[4] & 1:
            return None
        off = 8; w = struct.unpack_from("<I", pkt, 4)[0]
        while w >> 31:
            w = struct.unpack_from("<I", pkt, off)[0]; off += 4
        v = struct.unpack_from("<Q", pkt, (off + 7) & ~7)[0]
        self.clock.append((t, v - t))
        return v

    def next_slot(self, t):
        while len(self.clock) > 1 and t - self.clock[0][0] > 2e6:
            self.clock.popleft()
        if len(self.clock) < 5:
            return None
        o = max(d for _, d in self.clock)           # the least delayed frame
        k = (t + o - PHASE - AIM) // PER + 1
        return k * PER + PHASE + AIM - o

    def near(self):
        return SCHED and self.next_tx is not None and 0 < self.next_tx - time.monotonic_ns() / 1000 < 150

    def reply(self, kind, sub, body):
        now = time.monotonic()
        if now - self.sent.get(kind, 0) > 0.002:
            self.tx(kind, self.mgmt(sub, body))

    def on_frame(self, pkt):
        r = parse(pkt)
        if not r or len(r[2]) < 16:
            return
        rssi, is_tx, fr = r
        ftype, sub, a1, a2 = (fr[0] >> 2) & 3, fr[0] >> 4, fr[4:10], fr[10:16]
        if is_tx or a2 == self.mac:
            if self.pad and a1 == self.pad:
                flags = self.tx_flags(pkt); fail = bool(flags & 1)
                now = time.monotonic()
                if ftype == 0:
                    self.inflight = max(0, self.inflight - 1)
                    self.acks[(sub, not fail)] = self.acks.get((sub, not fail), 0) + 1
                    if not fail and (now - self.req_at < 0.5 or sub == 1):
                        self.note("report", fr[:30], flags=flags)
                elif len(fr) <= 26:
                    self.null_free = True; self.null_acks[not fail] += 1
                else:
                    self.note("report", fr[:30], flags=flags)
                kind = None
                if ftype == 0:
                    kind = {7: "pair-reply", 1: "connect-reply"}.get(sub)
                elif ftype == 2 and len(fr) > 26:
                    kind = f"gip{fr[26]:02x}"
                if kind and ftype == 0:
                    if kind == "pair-reply" and not fail and now - self.req_at < 0.03 and not self.pair_acked:
                        self.pair_acked = now; log("   pad acknowledged a pairing reply %.1f ms after asking" % ((now - self.req_at) * 1e3))
                    if kind == "pair-reply" and not fail:
                        self.any_ack = self.any_ack or now          # first one since the last request
                        if now - self.ack_log > 1:
                            log("   pad is awake and acknowledges replies")
                        self.ack_log = now
                    if kind == "connect-reply" and not fail and self.assoc_req and not self.assoc_ok:
                        self.assoc_ok = True; log("   pad acknowledged the connect reply %.1f ms after asking" % ((now - self.assoc_req) * 1e3))
                elif kind:
                    if self.acked.get(kind) != (not fail):
                        log(f"   pad {'did NOT acknowledge' if fail else 'acknowledged'} {kind}")
                    self.acked[kind] = not fail
            return
        if SNIFF:
            c = f"type{ftype}/sub{sub}"; self.counts[c] = self.counts.get(c, 0) + 1
            pads = {p for p in (self.pad, KNOWN) if p}
            if a1 != self.mac and (a1 in pads or a2 in pads):
                self.note("other", fr, rssi=rssi)
                self.reach(f"PAD TRAFFIC WITH SOMEONE ELSE {c}", f"rssi {rssi} {fr[:60].hex()}")
            i = fr.find(probe.MS_IE)
            if a2 != self.mac and ftype == 0 and sub == 8 and i > 0:
                self.reach("ANOTHER XBOX BEACON", f"rssi {rssi} {fr[24:80].hex()}")
        if a1 != self.mac or (rssi is not None and rssi < MIN_RSSI):
            return
        if self.pad and a2 != self.pad and "CONNECT REQUEST" in self.stage:
            return
        if FOREVER and a2 != KNOWN:
            return
        now = time.monotonic()
        if ftype == 0 and sub == 7 and fr[24:26] == b"\x70\x01":
            self.pad = a2
            self.note("rx", fr, rssi=rssi); log(f"  pair request, rssi {rssi}, {self.after or 0:.2f} ms after our beacon"); self.reach("PAIR REQUEST")
            if self.pair_acked and now - self.pair_acked > 1:
                log("  still asking, so that was not accepted"); self.pair_acked = None; self.any_ack = None; self.set_pair(1)
            return
        self.note("rx", fr, rssi=rssi)
        if ftype == 0 and sub == 7:
            self.reach("other pad command", fr[24:40].hex())
        elif ftype == 0 and sub in (0, 2):
            self.pad = a2; self.paired = True
            if self.use_sta and not self.sta:
                self.add_station(); self.sta = True
            self.assoc_at = self.assoc_at or now
            log(f"  connect request from {a2.hex(':')}, rssi {rssi}, {self.after or 0:.2f} ms after our beacon"); self.reach("CONNECT REQUEST", fr[24:80].hex())
        elif ftype == 0 and sub in (10, 12):
            self.reach("PAD DISCONNECTED", fr[24:28].hex()); self.stage.discard("PAD DISCONNECTED")
        elif ftype == 2 and a2 == self.pad:
            if sub & 4:
                self.reach("keep-alive from pad")
            elif fr[1] & 0x40:
                self.reach("ENCRYPTED DATA", fr[:48].hex())
            else:
                self.reach("DATA FROM PAD", fr[24:64].hex()); self.got_data = True
                if fr[1] & 8 and fr[22:24] == self.last_seq:
                    return                                  # a repeat of the last one
                self.last_seq = fr[22:24]
                self.on_gip(fr[26 if sub & 8 else 24:])

    @staticmethod
    def tx_flags(pkt):
        """Radiotap TX flags bit 0 means nobody acknowledged the frame."""
        present = struct.unpack_from("<I", pkt, 4)[0]; off, p = 8, present
        while p & (1 << 31):
            p = struct.unpack_from("<I", pkt, off)[0]; off += 4
        for bit, size, al in ((0, 8, 8), (1, 1, 1), (2, 1, 1), (3, 4, 2), (4, 2, 2), (5, 1, 1), (6, 1, 1),
                              (7, 2, 2), (8, 2, 2), (9, 2, 2), (10, 1, 1), (11, 1, 1), (12, 1, 1), (13, 1, 1), (14, 2, 2)):
            if present & (1 << bit):
                off = (off + al - 1) // al * al + size
        if not present & (1 << 15):
            return 0
        return struct.unpack_from("<H", pkt, (off + 1) // 2 * 2)[0]

    def attempt(self, name, use_sta, width, deadline):
        log(f"== {name}")
        self.got_data = self.sta = False; self.assoc_at = self.assoc_req = None; self.inflight = 0
        for k in ("CONNECT REQUEST", "DATA FROM PAD"):
            self.stage.discard(k)
        if not (self.up_sniff() if SNIFF else self.up(use_sta, width)):
            return
        start = time.monotonic()
        while FOREVER or time.monotonic() < max(deadline, (self.assoc_at or -99) + 25):
            now = time.monotonic()
            if self.vpad and now - self.last_rx > 0.5 and self.last_input:
                self.last_input = None; self.vpad.input((0,) * 7); self.vpad.guide(False)     # link lost: let go of everything
            if self.first_input and "TRIAL" in os.environ:
                self.trial(now)
            if FOREVER and now - max(start, self.last_rx) > IDLE:
                log("  no pad for %d s, stopping" % IDLE); break
            if not SNIFF and self.pair_acked and not self.assoc_at and not self.hybrid and now - self.offered > HYBRID \
                    and not self.pair_flag:
                self.hybrid = True; self.next_beacon = now; log("  still quiet, adding exact dongle beacons")
            if not SNIFF and self.hybrid:
                self.tick()
            if SNIFF:
                self.tick()
                if self.sent.get("pair-reply") and not self.pair_acked and now - self.sent["pair-reply"] > 0.05:
                    self.pair_acked = now       # no ack reports in this mode
            stop = now + (0.001 if SNIFF or self.hybrid else 0.02)
            while time.monotonic() < stop:                   # spin: sleeping costs too much time
                self.flood()
                if self.vpad:
                    self.rumble()
                if self.near():
                    continue
                try:
                    pkt = self.s.recv(65535, socket.MSG_DONTWAIT)
                except BlockingIOError:
                    if FOREVER and time.monotonic() - self.last_rx < 0.3:     # but answer a connect request at once
                        select.select([self.s] + ([self.vpad.fd] if self.vpad else []), [], [], 0.005)      # no need to spin
                    continue
                try:
                    v = self.stamp(pkt, time.monotonic_ns() / 1000)
                    self.after = (v - PHASE) % PER / 1000 if v else None
                    self.fast(pkt); self.on_frame(pkt)
                    if self.outq and time.monotonic() - self.last_rx < 0.001:
                        self.flush()
                except (OSError, struct.error, IndexError) as e:
                    log("  frame error", repr(e))
            if self.any_ack and not self.pair_acked and self.pair_flag and now - self.any_ack > 6:   # it sweeps past every 2.9 s
                log("  replies acknowledged but no request seen for 6 s, trying as if paired"); self.assumed = True; self.pair_acked = now; self.any_ack = None
            if self.pair_acked and self.pair_flag and not self.assoc_at:
                self.paired = True; self.offered = now; self.sent_any = True
                log("  paired with channel list", MASKS[self.variant]); self.set_pair(0)
            if FOREVER:
                continue
            if self.first_input and now - self.first_input > PLAY:
                break
            if not self.got_data:
                if self.assoc_at and now - self.assoc_at > 12 and now - start > 14:
                    log("  connected but the pad sent no data, trying another setup"); break
                wait = 8 if self.assumed else REOFFER if self.pair_acked else WAKE
                if not self.pair_flag and not self.assoc_at and now - max(start, self.offered) > wait:
                    log("  no connect request, offering pairing"); self.paired = False; self.pair_acked = None
                    self.sent.pop("pair-reply", None)
                    if self.sent_any and not self.assumed:
                        self.variant += 1
                        if self.variant >= len(MASKS):
                            log("  all variants tried"); self.done = True; break
                    self.assumed = False; log("  trying channel list", MASKS[self.variant])
                    self.set_pair(1); notify("Hold the pairing button AGAIN until the light blinks fast")
        self.switch_off()

    def switch_off(self):
        if self.first_input and self.s and not os.environ.get("MORE"):
            self.outq.clear()
            self.gip(0x05, 0x20, b"\x04"); self.flush(); time.sleep(0.2)   # switch the pad off


def main():
    iface = sys.argv[2]
    probe.log_f = open(f"{probe.HERE}/pair-{probe.TAG}.log", "w")
    phy = "phy" + open(f"/sys/class/net/{iface}/phy80211/index").read().strip()
    base = bytes.fromhex(open(f"/sys/class/net/{iface}/address").read().strip().replace(":", ""))
    mac = bytes([base[0] | 2]) + base[1:5] + bytes([base[5] ^ 1])
    uuid = sh("nmcli", "-g", "GENERAL.CON-UUID", "device", "show", iface, quiet=True)[1]
    uuid = uuid if len(uuid) == 36 else ""
    log("iface", iface, phy, "our address", mac.hex(":"), "saved connection:", bool(uuid))
    link = Link(mac, NL()); link.phy = phy
    unit = "xbox-pair-failsafe"
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    # Everyday use has no time limit: there the systemd unit restores the Wi-Fi (see xbox-pad)
    if not FOREVER and sh("systemd-run", "--collect", f"--unit={unit}", f"--on-active={TOTAL + 60}", sys.executable,
          f"{probe.HERE}/probe.py", "restore", iface, uuid)[0]:
        log("no failsafe timer, not starting"); return 1
    try:
        log("channel flags:", [l.strip() for l in sh("iw", "phy", phy, "info")[1].splitlines() if f"* {FREQ}" in l])
        if not KEEP:
            sh("nmcli", "device", "set", iface, "managed", "no"); sh("ip", "link", "set", iface, "down")
        time.sleep(0.5)
        notify("Press the Xbox button on the pad" if FOREVER else
               "Turn the pad on with the Xbox button. Do NOT press the pairing button yet" if WAKE
               else "Hold the pairing button until the Xbox light blinks fast")
        os.nice(-15); gc.disable()
        lat = open("/dev/cpu_dma_latency", "wb", 0); lat.write(struct.pack("<I", 0))   # until closed: no deep sleep
        deadline = time.monotonic() + TOTAL
        for name, use_sta, width in (("setup A", True, "NOHT"), ("setup B: no station entry", False, "NOHT"),
                                     ("setup C: 802.11n channel", True, "HT20")):
            if time.monotonic() > deadline - 5 or link.first_input or link.done:
                break
            if os.environ.get("ONLY", name) not in name or (SNIFF and name != "setup A"):
                continue
            try:
                link.attempt(name, use_sta, width, deadline)
            except SystemExit:
                link.switch_off(); raise
            finally:
                link.down()
    finally:
        restore(iface, uuid) if not KEEP else drop_ifaces()
        sh("systemctl", "stop", unit + ".timer", quiet=True)
        log("exact beacons sent:", getattr(link, "beacons", 0), "replies queued:", link.flooded, "slots missed:", link.missed, "reports (type, acked): count", link.acks)
        if SNIFF:
            log("beacons sent:", getattr(link, "beacons", 0), "frames seen:", link.counts)
        log("frames from the connected pad:", link.link_rx, "packets sent to it:", link.nulls, "of them vibration:", link.rumbles, "connections lasted (s):", link.spells + [round(max(link.last_rx - link.hello_at, 0), 2)] if link.hello_at else "-")
        if link.inputs:
            import vpad
            log("pressed:", " ".join([n for b, n in vpad.NAMES.items() if link.seen >> b & 1] + ["Xbox"] * (link.seen & 1)) or "nothing")
            log("ranges LT RT LX LY RX RY:", list(zip(link.lo, link.hi)))
        if link.link_rx:
            h = [x for x, _ in link.holes]
            log("pauses in the link: over 20 ms:", len(h), "over 50 ms:", sum(x > 50 for x in h), "over 100 ms:", sum(x > 100 for x in h),
                "| longest (ms, when):", sorted(link.holes, reverse=True)[:6])
        if link.gaps:
            g = sorted(link.gaps); n = len(g)
            log("input reports: received", link.inputs, "lost", link.lost_in, "| ms between reports: median %.1f, 95%% %.1f, longest %.1f" % (g[n // 2] * 1e3, g[n * 95 // 100] * 1e3, g[-1] * 1e3))
        log("reached:", sorted(link.stage), "input reports:", link.inputs)
        f = f"{probe.HERE}/pair-{probe.TAG}.json"
        if not FOREVER:
            json.dump(link.frames, open(f, "w"), indent=0)
        for x in (f, f[:-4] + "log"):
            os.path.exists(x) and os.chmod(x, 0o644)
        if not (link.assoc_at and os.environ.get("MORE")):
            notify("Pad stopped." if FOREVER and KEEP else "Pad stopped, the internet is back." if FOREVER else "Test finished.")
    return 5 if link.assoc_at else 6


if __name__ == "__main__":
    sys.exit(main())
