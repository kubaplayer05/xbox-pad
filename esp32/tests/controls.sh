#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run through lab.sh: every control in gamepad mode, back to serial, automatic switch-off.
cd "$(dirname "$0")"; U="runuser -u $(stat -c %U .) --"; X=../../laptop/tests; what() { lsusb | grep -o "303a:1001\|045e:028e" || echo nothing; }
tell() { P=$(ls /dev/serial/by-id/*Espressif* | head -1); stty -F $P raw -echo -hupcl; printf "$1" > $P; sleep 0.5; }
tell "k020000001234\n"; echo "before: $(what)"
python3 $X/fakepad.py already real air sweep > /dev/null & PAD=$!
for i in $(seq 40); do [ -e /dev/input/js0 ] && break; sleep 0.25; done; echo "with pad: $(what)"; sleep 0.5; $U python3 sweepcheck.py 21; python3 ../usbstats.py
kill $PAD; date +"%T pad gone"; for i in $(seq 60); do [ "$(what)" = 303a:1001 ] && break; sleep 0.25; done; date +"%T now $(what)"
sleep 1.5; tell "k020000001234\ni6\n"; echo "== a pad nobody touches, limit 6 s"; python3 -u $X/fakepad.py already real air still & PAD=$!; sleep 14; kill $PAD
