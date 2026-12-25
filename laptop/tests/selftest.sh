#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Tests the laptop version with a simulated pad on simulated radios (mac80211_hwsim). Root; about 75 seconds.
# The real Wi-Fi card is not touched.
#   tests/selftest.sh [pair] [connect] [play] [taps] [vibration]     without a name: all of them
cd "$(dirname "$(readlink -f "$0")")/.." || exit 1
[ "$(id -u)" = 0 ] || { echo "needs root"; exit 1; }
lsmod | grep -q mac80211_hwsim && { echo "mac80211_hwsim is already loaded, stopping"; exit 1; }
systemctl is-active -q xbox-pad && { echo "xbox-pad is running, stop it first"; exit 1; }
ls -d /sys/class/net/xb* >/dev/null 2>&1 && { echo "an interface of xbox-pad is still there"; exit 1; }
TESTS=${*:-pair connect play taps vibration}; T=$(mktemp -d); FAILED=0; FAKE=

cleanup() {
  systemctl stop xbox-pad 2>/dev/null; [ -n "$FAKE" ] && kill "$FAKE" 2>/dev/null
  iw dev simpad del 2>/dev/null; sleep 1; modprobe -r mac80211_hwsim; rm -rf "$T"
}
trap cleanup EXIT

# Two radios: one for the program, one for the pad (simpad sends and listens, simack acknowledges)
ls /sys/class/ieee80211 | sort > "$T/before"
modprobe mac80211_hwsim radios=2 || exit 1
sleep 2
mapfile -t P < <(ls /sys/class/ieee80211 | sort | comm -13 "$T/before" -)
I0=$(ls "/sys/class/ieee80211/${P[0]}/device/net" | head -1); I1=$(ls "/sys/class/ieee80211/${P[1]}/device/net" | head -1)
for i in "$I0" "$I1"; do nmcli device set "$i" managed no; ip link set "$i" down; done
iw phy "${P[1]}" interface add simpad type monitor; sleep 0.3; nmcli device set simpad managed no 2>/dev/null; ip link set simpad up
iw phy "${P[1]}" interface add simack type __ap addr 02:00:00:00:12:34; nmcli device set simack managed no; sleep 0.5
ip link set simack down; iw dev simack set type __ap; ip link set simack up
H=80000000ffffffffffff0200000012340200000012340000000000000000000064000100
iw dev simack ap start x 2412 NOHT 100 2 head ${H}000178 tail 010182 || exit 1
export IFACE=$I0 PAD=02:00:00:00:12:34 CHAN=1 TAG=sim IDLE_SECS=4; LOG=pair-sim.log

pad() { python3 -u tests/fakepad.py "$@" > "$T/pad" & FAKE=$!; }
nopad() { kill "$FAKE" 2>/dev/null; wait "$FAKE" 2>/dev/null; FAKE=; }
check() {
  if [ "$2" = 0 ]; then echo "PASS  $1"; else
    echo "FAIL  $1"; FAILED=1; echo "  program:"; tail -n 12 $LOG | cut -c1-160 | sed 's/^/    /'; echo "  simulated pad:"; tail -n 6 "$T/pad"
  fi
}
input() { for _ in $(seq 48); do grep -qs "INPUT RECEIVED" $LOG && return 0; sleep 0.25; done; return 1; }
play() {
  # A search for networks interrupts simulated radios, so keep NetworkManager away from a shared card
  [ "$1" = online ] && { nmcli device set "$I0" managed no; ip link set "$I0" up; sleep 1; }
  rm -f $LOG; ./xbox-pad play "$1" > /dev/null; input
}
gone() {      # the program has ended, removed its interfaces, and given the card back if it had it to itself
  for _ in $(seq 40); do systemctl is-active -q xbox-pad || break; sleep 0.25; done; sleep 0.5
  ! systemctl is-active -q xbox-pad && ! ls -d /sys/class/net/xb* >/dev/null 2>&1 &&
    { [ "$1" = online ] || [ "$(nmcli -g GENERAL.NM-MANAGED device show "$I0")" = yes ]; }
}

for t in $TESTS; do case $t in
pair)
  pad picky; rm -f $LOG
  SCHED=0 KEEP=1 WAKE_SECS=0 REOFFER_SECS=8 TOTAL_SECS=12 PLAY_SECS=1 python3 pair.py run "$I0" > /dev/null
  grep -q "pair reply" "$T/pad" && grep -q "INPUT RECEIVED" $LOG; check "a new pad pairs and sends input" $?; nopad ;;
connect)
  pad already real; rm -f $LOG
  SCHED=1 KEEP=1 WAKE_SECS=10 REOFFER_SECS=8 TOTAL_SECS=12 PLAY_SECS=1 ONLY="setup B" python3 pair.py run "$I0" > /dev/null
  grep -q "PAD IDENTIFIED ITSELF" $LOG && grep -q "INPUT RECEIVED" $LOG; check "a paired pad connects and sends input" $? ; nopad ;;
play)
  pad already real quits; play online && gone online && grep -q "no pad for" $LOG; check "ends by itself when the pad is switched off" $?; nopad
  pad already real; play online && ./xbox-pad stop > /dev/null && gone online; check "ends with 'xbox-pad stop'" $?; nopad
  pad already real; play offline && systemctl kill -s KILL xbox-pad && gone offline; check "gives the Wi-Fi card back after a crash" $?; nopad ;;
taps)
  # 0.1 s taps, every second release is lost on the air: no button may stay down for long
  pad already real taps; play online; python3 tests/tapcheck.py 8 | tee "$T/taps"; ./xbox-pad stop > /dev/null; nopad
  N=$(sed -n 's/^presses \([0-9]*\).*/\1/p' "$T/taps"); L=$(sed -n 's/.*longest \[(\([0-9]*\).*/\1/p' "$T/taps")
  [ "${N:-0}" -ge 6 ] && [ "${L:-999}" -lt 400 ]; check "lost button releases are corrected within 0.4 s" $? ;;
vibration)
  pad already real; play online; sleep 0.7; runuser -u "$(stat -c %U .)" -- python3 tests/rumbletest.py > /dev/null
  ./xbox-pad stop > /dev/null; nopad
  grep -q "left 100 right 0 " "$T/pad" && grep -q "left 0 right 100 " "$T/pad" && grep -q "left 20 right 20 " "$T/pad" &&
    grep vibration "$T/pad" | tail -1 | grep -q "left 0 right 0 "; check "vibration reaches the pad and stops" $? ;;
*) echo "no test called '$t'"; FAILED=1 ;;
esac; done
exit $FAILED
