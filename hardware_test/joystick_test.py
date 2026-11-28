#!/usr/bin/env python3
"""Report joystick direction + button presses from the USB arcade encoder.

Ignores ABS_Z/RX/RZ, which are unconnected analog axes that jitter constantly.
"""
import struct, time

DEV = "/dev/input/event5"
FMT = "llHHi"
SIZE = struct.calcsize(FMT)
EV_KEY, EV_ABS = 0x01, 0x03
ABS_X, ABS_Y = 0, 1
NOISY_AXES = {2, 3, 5}

# Physical port label + the index pygame will report for it.
BTN = {288 + i: f"K{i + 1} / pygame button {i}" for i in range(12)}
CENTER, DEADZONE = 127, 64          # flat=15, so 64 is a safe digital threshold


def direction(x, y):
    h = "LEFT" if x < CENTER - DEADZONE else "RIGHT" if x > CENTER + DEADZONE else ""
    v = "UP" if y < CENTER - DEADZONE else "DOWN" if y > CENTER + DEADZONE else ""
    return f"{v}-{h}" if v and h else v or h or "CENTER"


print(f"reading {DEV} — move the stick through each direction", flush=True)
t0 = time.time()
x = y = CENTER
last = "CENTER"
seen = set()

with open(DEV, "rb") as f:
    while True:
        sec, usec, etype, code, value = struct.unpack(FMT, f.read(SIZE))
        t = time.time() - t0
        if etype == EV_ABS and code not in NOISY_AXES:
            if code == ABS_X:
                x = value
            elif code == ABS_Y:
                y = value
            else:
                print(f"[{t:7.3f}s] AXIS code={code} = {value}", flush=True)
                continue
            now = direction(x, y)
            if now != last:
                if now != "CENTER":
                    seen.add(now)
                print(f"[{t:7.3f}s] STICK {now:10} (x={x:3} y={y:3})"
                      f"   seen: {len(seen)} {sorted(seen)}", flush=True)
                last = now
        elif etype == EV_KEY:
            state = {0: "RELEASE", 1: "PRESS", 2: "HOLD"}.get(value, value)
            print(f"[{t:7.3f}s] *** {state:8} code={code} ({BTN.get(code, '?')})",
                  flush=True)
