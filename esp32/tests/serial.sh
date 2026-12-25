#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Run through lab.sh: the laptop's card plays the pad for the ESP32 adapter.
cd "$(dirname "$0")"; U="runuser -u $(stat -c %U .) --"; X=../../laptop/tests
echo "== 1. input and vibration"; $U python3 -u ../espad.py mac 02:00:00:00:12:34 & sleep 1
python3 $X/fakepad.py already real air & PAD=$!; sleep 5; $U python3 $X/rumbletest.py
kill $PAD; sleep 1.2; $U pkill -TERM -f "espad.py mac"; sleep 1
echo "== 2. taps with lost releases"; $U python3 -u ../espad.py mac 02:00:00:00:12:34 & sleep 1
python3 $X/fakepad.py already real air taps & PAD=$!; sleep 5; $U python3 $X/tapcheck.py 9
$U pkill -TERM -f "espad.py mac"; sleep 0.8; kill $PAD
