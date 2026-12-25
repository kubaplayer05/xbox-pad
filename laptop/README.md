# Laptop version

    ./xbox-pad play      # then press the Xbox button on the pad
    ./xbox-pad stop
    ./xbox-pad pair      # only needed once, may take a few tries
    ./xbox-pad status

Needs root (it asks through sudo), Python 3, `iw`, NetworkManager, and `pad.conf` (see `pad.conf.example`). The Wi-Fi interface is `wlo1`,
or `IFACE=...`. If the router is not on channel 1, the internet is off while playing.

`pair.py` does the work, `probe.py` holds shared parts, `vpad.py` is the virtual gamepad.

## Tests

    sudo tests/selftest.sh             # simulated pad on simulated radios; the real Wi-Fi card is not touched
    python3 tests/rumbletest.py        # makes a connected pad vibrate the way a game does

`tests/fakepad.py` is the simulated pad. The tests of the ESP32 adapter use it too.
