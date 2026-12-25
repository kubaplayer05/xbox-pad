#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Broadcast an Xbox-dongle-style beacon and record whether a pad answers.

probe.py run IFACE     real test (needs root); IFACE is restored afterwards
probe.py restore IFACE CONN_UUID   put Wi-Fi back (also used by the failsafe)
Only frames involving our own address, reserved-type management frames and
Xbox-style beacons are saved. Everything else is just counted.
"""
import collections, json, os, pwd, select, socket, struct, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
AP, MON = "xbap0", "xbmon0"
MS_IE = bytes.fromhex("0050f211")
SECS = int(os.environ.get("PHASE_SECS", "13"))
TAG = os.environ.get("TAG", "real")
USER = pwd.getpwuid(os.stat(HERE).st_uid).pw_name       # whose desktop gets the notifications
log_f = None


def log(*a):
    line = time.strftime("%H:%M:%S ") + " ".join(str(x) for x in a)
    print(line, flush=True)
    if log_f:
        log_f.write(line + "\n"); log_f.flush()


def sh(*cmd, quiet=False, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        rc, out = r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        rc, out = 124, "timeout"
    if rc and not quiet:
        log("  FAILED", rc, " ".join(cmd)[:160], "->", out[:300])
    return rc, out


def notify(msg):
    if TAG not in ("real", "play"):
        return
    uid = subprocess.run(["id", "-u", USER], capture_output=True, text=True).stdout.strip()
    sh("runuser", "-u", USER, "--", "env", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
       "notify-send", "-u", "critical", "-t", "15000", "Xbox pad", msg, quiet=True, timeout=5)


def drop_ifaces():
    sh("iw", "dev", AP, "ap", "stop", quiet=True)
    for i in (MON, AP):
        if os.path.exists(f"/sys/class/net/{i}"):
            sh("iw", "dev", i, "del")


def restore(iface, uuid):
    drop_ifaces()
    sh("ip", "link", "set", iface, "up")
    sh("nmcli", "device", "set", iface, "managed", "yes")
    if uuid:
        for _ in range(6):
            time.sleep(3)
            rc, out = sh("nmcli", "-t", "-g", "GENERAL.STATE", "device", "show", iface, quiet=True)
            if out.startswith("100"):
                break
            sh("nmcli", "-w", "20", "connection", "up", "uuid", uuid, quiet=True, timeout=30)
        log("Wi-Fi state after restore:", out)


def beacon(mac, chan):
    hdr = struct.pack("<HH", 0x0080, 0) + b"\xff" * 6 + mac + mac + b"\0\0"
    fixed = struct.pack("<QHH", 0, 100, 0xC631)
    ssid = b"\x00\x00"
    ie = b"\xdd\x10" + MS_IE + bytes([1, 0x10, 1, 0xA5, 0x30, 0x99, chan]) + b"\0" * 5
    assert len(ie) == 18
    return hdr + fixed + ssid, ie


def parse(pkt):
    """Return (rssi, is_tx, frame) with the radiotap header removed."""
    if len(pkt) < 8:
        return None
    rlen = struct.unpack_from("<H", pkt, 2)[0]
    present, off = [], 4
    while True:
        p = struct.unpack_from("<I", pkt, off)[0]
        present.append(p); off += 4
        if not p & (1 << 31):
            break
    rssi, is_tx = None, bool(present[0] & (1 << 15))  # TX flags => our own frame
    for bit, size, align in ((0, 8, 8), (1, 1, 1), (2, 1, 1), (3, 4, 2), (4, 2, 2), (5, 1, 1)):
        if present[0] & (1 << bit):
            off = (off + align - 1) // align * align
            if bit == 5:
                rssi = struct.unpack_from("b", pkt, off)[0]
            off += size
    return rssi, is_tx, pkt[rlen:]


def listen(mac, inject, secs):
    s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(3))
    s.bind((MON, 0))
    counts, hits = collections.Counter(), []
    # radiotap: rate 6 Mbit/s, TX flags = no ack expected
    rtap = struct.pack("<BBHIBBH", 0, 0, 12, (1 << 2) | (1 << 15), 12, 0, 0x0008)
    t0 = nxt = time.monotonic(); seq = 0; errs = collections.Counter()
    while time.monotonic() - t0 < secs:
        now = time.monotonic()
        if inject and now >= nxt:
            f = bytearray(inject)
            struct.pack_into("<H", f, 22, (seq & 0xFFF) << 4)
            struct.pack_into("<Q", f, 24, int((now - t0) * 1e6))
            try:
                s.send(rtap + bytes(f)); counts["injected"] += 1
            except OSError as e:
                errs[str(e)] += 1
            seq += 1; nxt += 0.1024
        wait = max(0, min(0.2, nxt - time.monotonic())) if inject else 0.2
        if not select.select([s], [], [], wait)[0]:
            continue
        try:
            r = parse(s.recv(65535))
        except (OSError, struct.error):
            counts["bad"] += 1; continue
        if not r or len(r[2]) < 10:
            continue
        rssi, is_tx, fr = r
        if is_tx:
            counts["tx-loopback"] += 1; continue
        ftype, sub = (fr[0] >> 2) & 3, fr[0] >> 4
        counts[f"rx type{ftype}/sub{sub}"] += 1
        a1 = fr[4:10]; a2 = fr[10:16] if len(fr) >= 16 else b""
        why = None
        if a2 == mac:
            continue
        if ftype == 0 and sub == 7:
            why = "RESERVED-MGMT" + (" PAIR-REQUEST" if fr[24:26] == b"\x70\x01" else "")
        elif a1 == mac:
            why = "TO-US " + ("ASSOC-REQUEST" if ftype == 0 and sub == 0 else f"type{ftype}/sub{sub}")
        elif ftype == 0 and sub == 8 and MS_IE in fr[36:]:
            why = "OTHER-XBOX-BEACON"
        if why:
            counts["HIT " + why] += 1
            if len(hits) < 400:
                hits.append(dict(t=round(time.monotonic() - t0, 3), why=why, rssi=rssi,
                                 to_us=a1 == mac, src=a2.hex(":"), frame=fr[:200].hex()))
    s.close()
    return counts, hits, errs


def phase(name, phy, mac, chan, freq, mode):
    log(f"== {name}")
    head, tail = beacon(mac, chan)
    m, res = mac.hex(":"), dict(phase=name, ok=False)
    try:
        if mode == "ap":
            if sh("iw", "phy", phy, "interface", "add", AP, "type", "__ap", "addr", m)[0]:
                return res
            # NetworkManager may grab the new interface and switch it to client mode
            for _ in range(5):
                rc, _o = sh("nmcli", "device", "set", AP, "managed", "no", quiet=True)
                if rc == 0:
                    break
                time.sleep(0.2)
            time.sleep(0.3)
            sh("ip", "link", "set", AP, "down")
            sh("iw", "dev", AP, "set", "type", "__ap")
            sh("ip", "link", "set", AP, "up")
            log("  mode before start:", [l.strip() for l in sh("iw", "dev", AP, "info")[1].splitlines() if "type" in l])
            if sh("iw", "dev", AP, "ap", "start", "XBOX", str(freq), "NOHT", "100", "2", "hidden-ssid",
                  "head", head.hex(), "tail", tail.hex())[0]:
                return res
            sh("iw", "dev", AP, "set", "txpower", "fixed", "1000", quiet=True)
        if sh("iw", "phy", phy, "interface", "add", MON, "type", "monitor")[0]:
            return res
        sh("nmcli", "device", "set", MON, "managed", "no", quiet=True)
        sh("ip", "link", "set", MON, "up")
        if mode == "inject":
            if sh("iw", "dev", MON, "set", "freq", str(freq))[0]:
                return res
            sh("iw", "dev", MON, "set", "txpower", "fixed", "1000", quiet=True)
        log(sh("iw", "dev", AP if mode == "ap" else MON, "info", quiet=True)[1].replace("\n", " | "))
        counts, hits, errs = listen(mac, head + tail if mode == "inject" else None, SECS)
        res.update(ok=True, counts=dict(counts), hits=hits, errors=dict(errs))
        log("  counts:", dict(counts), "errors:", dict(errs))
        for h in hits[:12]:
            log("  ", h["t"], h["why"], "rssi", h["rssi"], "to_us", h["to_us"], h["src"], h["frame"][:120])
    finally:
        drop_ifaces()
    return res


def main():
    global log_f
    if sys.argv[1] == "restore":
        return restore(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else "")
    iface = sys.argv[2]
    log_f = open(f"{HERE}/{TAG}.log", "w")
    phy = "phy" + open(f"/sys/class/net/{iface}/phy80211/index").read().strip()
    base = bytes.fromhex(open(f"/sys/class/net/{iface}/address").read().strip().replace(":", ""))
    mac = bytes([base[0] | 2]) + base[1:5] + bytes([base[5] ^ 1])
    uuid = sh("nmcli", "-g", "GENERAL.CON-UUID", "device", "show", iface, quiet=True)[1]
    if len(uuid) != 36:
        uuid = ""
    log("iface", iface, phy, "our address", mac.hex(":"), "saved connection:", bool(uuid))
    unit = "xbox-probe-failsafe"
    limit = SECS * 4 + 60
    if sh("systemd-run", "--collect", f"--unit={unit}", f"--on-active={limit}",
          sys.executable, os.path.abspath(__file__), "restore", iface, uuid)[0]:
        log("no failsafe timer, not starting"); return 1
    results = []
    try:
        sh("nmcli", "device", "set", iface, "managed", "no")
        sh("ip", "link", "set", iface, "down")
        time.sleep(1)
        plan = [("1/4 injected beacon, channel 149", 149, 5745, "inject"),
                ("2/4 access point, channel 149", 149, 5745, "ap"),
                ("3/4 injected beacon, channel 1", 1, 2412, "inject"),
                ("4/4 access point, channel 1", 1, 2412, "ap")]
        for name, chan, freq, mode in plan:
            notify(f"Step {name[:3]}: hold the pairing button until the Xbox light blinks fast")
            flags = [l.strip() for l in sh("iw", "phy", phy, "info")[1].splitlines()
                     if f"* {freq}" in l]
            log("channel flags:", flags)
            results.append(phase(name, phy, mac, chan, freq, mode))
    finally:
        restore(iface, uuid)
        sh("systemctl", "stop", unit + ".timer", quiet=True)
        rc, k = sh("journalctl", "-k", "--since", f"-{SECS * 4 + 60}s", "--no-pager", quiet=True)
        log("kernel wifi messages:\n" + "\n".join(
            l for l in k.splitlines() if any(w in l for w in ("iwlwifi", AP, MON, "WARNING", "cfg80211")))[-4000:])
        json.dump(results, open(f"{HERE}/{TAG}.json", "w"), indent=1)
        for x in (f"{HERE}/{TAG}.log", f"{HERE}/{TAG}.json"):
            os.chmod(x, 0o644)
        notify("Finished. Wi-Fi is back, you can release the pad.")
    log("done")


if __name__ == "__main__":
    sys.exit(main())
