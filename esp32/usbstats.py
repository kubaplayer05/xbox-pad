# SPDX-License-Identifier: GPL-3.0-or-later
"""Statistics from the adapter while it is a USB gamepad (needs root)."""
import ctypes, fcntl, glob, os, struct
for d in glob.glob("/sys/bus/usb/devices/*/idVendor"):
    d = os.path.dirname(d); r = lambda n: open(d + "/" + n).read().strip()
    if r("idVendor") == "045e" and r("idProduct") == "028e" and "ESP32" in r("product"):
        fd = os.open("/dev/bus/usb/%03d/%03d" % (int(r("busnum")), int(r("devnum"))), os.O_RDWR); b = ctypes.create_string_buffer(256)
        n = fcntl.ioctl(fd, 0xC0185500, bytearray(struct.pack("<BBHHHIxxxxQ", 0xC0, 0x43, 0, 0, 255, 1000, ctypes.addressof(b))), True)
        print("adapter:", b.raw[:n].decode()); break
else: print("the adapter is not a gamepad right now")
