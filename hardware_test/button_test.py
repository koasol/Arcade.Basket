#!/usr/bin/env python3
"""Print button events from the USB arcade encoder, ignoring analog axis noise."""
import struct, time

# Stable across reboots — bare event numbers are not. This was event5 when
# PLAN.md §2 was written and is event9 now: the Razer mouse enumerates first.
DEV = ("/dev/input/by-id/"
       "usb-DragonRise_Inc._Generic_USB_Joystick-event-joystick")
FMT = "llHHi"
SIZE = struct.calcsize(FMT)
EV_KEY, EV_ABS = 0x01, 0x03

# Physical port label + the index pygame will report for it.
BTN = {288 + i: f"K{i + 1} / pygame button {i}" for i in range(12)}
# ABS_Z/RX/RZ are unconnected analog axes on this board and jitter constantly.
NOISY_AXES = {2, 3, 5}
HAT = {16: "ABS_HAT0X", 17: "ABS_HAT0Y", 0: "ABS_X", 1: "ABS_Y"}

print(f"reading {DEV} — press K1 (axis noise suppressed)", flush=True)
t0 = time.time()
presses = 0
with open(DEV, "rb") as f:
    while True:
        sec, usec, etype, code, value = struct.unpack(FMT, f.read(SIZE))
        t = time.time() - t0
        if etype == EV_KEY:
            if value == 1:
                presses += 1
            state = {0: "RELEASE", 1: "PRESS", 2: "HOLD"}.get(value, value)
            print(f"[{t:7.3f}s] *** {state:8} code={code} ({BTN.get(code, '?')})"
                  f"   total presses={presses}", flush=True)
        elif etype == EV_ABS and code not in NOISY_AXES:
            print(f"[{t:7.3f}s] AXIS {HAT.get(code, code)} = {value}", flush=True)
