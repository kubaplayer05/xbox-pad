// SPDX-License-Identifier: GPL-3.0-or-later
// Copy to addresses.h.
// HOST_ADDRESS: the adapter's own address. Any made-up one that starts with 02. To take over a pairing made with
// ../laptop/xbox-pad, use the laptop's ("our address" in pair-real.log).
// PAD_ADDRESS: your pad ("connect request from" in the same log). Zeros if you want to pair with the BOOT button.
#define HOST_ADDRESS { 0x02, 0x58, 0x42, 0x4f, 0x58, 0x01 }
#define PAD_ADDRESS  { 0, 0, 0, 0, 0, 0 }
