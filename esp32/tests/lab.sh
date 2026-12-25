#!/bin/bash
# SPDX-License-Identifier: GPL-3.0-or-later
# lab.sh COMMAND...  - run a command while the laptop's Wi-Fi card plays the pad's part (02:00:00:00:12:34, channel 1).
# The internet stays on. Interfaces: simpad (listen and send), simack (acknowledges frames for the pad).
export ESP_ADDRESS=$(sed -n 's/^#define HOST_ADDRESS *{\([^}]*\)}.*/\1/p' "$(dirname "$0")/../src/addresses.h" | sed "s/0x//g" | tr -d ", ")   # the board's own address
I=${IFACE:-wlo1}; W=phy$(cat "/sys/class/net/$I/phy80211/index") || exit 1
iw dev "$I" link | grep -q "freq: 2412" || { echo "the laptop is not on channel 1"; exit 1; }
trap 'iw dev simack ap stop 2>/dev/null; iw dev simpad del 2>/dev/null; iw dev simack del 2>/dev/null' EXIT
iw phy "$W" interface add simack type __p2pgo addr 02:00:00:00:12:34 || exit 1
nmcli device set simack managed no; sleep 0.4; ip link set simack down; iw dev simack set type __p2pgo; ip link set simack up
H=80000000ffffffffffff0200000012340200000012340000000000000000000064000100
iw dev simack ap start x 2412 NOHT 100 2 hidden-ssid head ${H}000178 tail 010182 || exit 1
iw phy "$W" interface add simpad type monitor; nmcli device set simpad managed no; ip link set simpad up; sleep 0.3
"$@"
