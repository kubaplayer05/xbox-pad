#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run through lab.sh: gamepad mode, with the laptop's card as the pad.
cd "$(dirname "$0")"; U="runuser -u $(stat -c %U .) --"; X=../../laptop/tests; what() { lsusb | grep -i "303a\|045e" || echo "nothing on USB"; }
echo "before: $(what)"; P=$(ls /dev/serial/by-id/*Espressif* | head -1); stty -F $P raw -echo -hupcl; echo "k020000001234" > $P; sleep 0.5
python3 $X/fakepad.py already real air > /dev/null & PAD=$!
for i in $(seq 40); do ls /dev/input/js0 2>/dev/null && break; sleep 0.25; done; echo "with pad: $(what)"
grep -h "X-Box" /proc/bus/input/devices; sleep 1; $U python3 $X/tapcheck.py 6
kill $PAD; sleep 2; echo "== vibration"; python3 $X/fakepad.py already real air & PAD=$!; sleep 4; $U python3 $X/rumbletest.py; python3 ../usbstats.py
kill $PAD; date +"%T pad gone"; for i in $(seq 60); do lsusb | grep -q 303a && break; sleep 0.25; done; date +"%T $(what)"
