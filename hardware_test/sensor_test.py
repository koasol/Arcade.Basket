#!/usr/bin/env python3
"""Print one line per basket, sensor on the USB encoder — PLAN.md milestone 2.

    python3 hardware_test/sensor_test.py

Stdlib only and no venv needed: this route touches nothing but /dev/input.
gpio_sensor_test.py is the GPIO15 counterpart and prints the same two numbers,
so the routes can be compared throw for throw:

    break        how long the beam stayed interrupted (a thrown ball is ~50 ms)
    gap          time since the previous detection

A gap under LOCKOUT_MS is flagged DOUBLE? — that is one physical event the
encoder reported twice, and it is what the software lockout has to swallow.
Tune SENSOR_LOCKOUT in menu.py from the gaps this prints on real throws.

Polarity, which is the whole of the difference from the 2026-09-18 version of
this script. The E18 is reflective: emitter and receiver in one head, output
sinking LOW while it sees a return, and its indicator LED lit while it does.

    --beam-break (default)  it watches a reflector across the rim and sees a
                            return continuously. The encoder therefore reads
                            its button as HELD, and a basket is the RELEASE.
    --diffuse               it watches open air, pot wound down, and the ball
                            itself reflects. Button idle open, basket is the
                            PRESS.

The sensor is just another button to the encoder (PLAN.md §3), so any button
code may be the one you wired it to; this watches all of them and reports
whichever fires.
"""
import argparse
import array
import fcntl
import os
import struct
import time

# Stable across reboots — bare event numbers are not. The encoder was event5
# when PLAN.md §2 was written, was event9 for a while because the Razer mouse
# enumerated ahead of it, and is event5 again today. Hence the by-id path.
DEV = ("/dev/input/by-id/"
       "usb-DragonRise_Inc._Generic_USB_Joystick-event-joystick")

FMT = "llHHi"
SIZE = struct.calcsize(FMT)
EV_KEY = 0x01
BTN_FIRST = 288                     # BTN_TRIGGER, silkscreened K1
BTN_COUNT = 12
# Kept in step with menu.py's SENSOR_LOCKOUT by hand; this script only flags,
# menu.py is what actually enforces it.
LOCKOUT_MS = 400.0

KEY_MAX = 0x2ff
KEY_BYTES = (KEY_MAX + 7) // 8
EVIOCGKEY = (2 << 30) | (ord("E") << 8) | 0x18 | (KEY_BYTES << 16)


def held_codes(f):
    """Which buttons are down *right now*.

    Reading the device only ever yields transitions, so the starting state is
    invisible to the report loop -- and on --beam-break the starting state is
    the interesting one, because a working sensor sits held and a dead one sits
    open, with neither emitting anything.
    """
    buf = array.array("B", [0] * KEY_BYTES)
    fcntl.ioctl(f, EVIOCGKEY, buf, True)
    return [c for c in range(BTN_FIRST, BTN_FIRST + BTN_COUNT)
            if buf[c // 8] >> (c % 8) & 1]


def names(codes):
    return ", ".join(f"K{c - BTN_FIRST + 1}" for c in codes) or "--"


def check_idle(f, beam_break):
    """Print a verdict on the state the sensor is sitting in before any edges."""
    held = held_codes(f)
    if beam_break:
        if held:
            print(f"idle state looks right: {names(held)} held, so the beam is "
                  "landing on its reflector.\n", flush=True)
        else:
            print("WARNING: nothing is held with the hoop clear.\n"
                  "  On --beam-break a working sensor sits HELD -- it should be\n"
                  "  seeing its reflector continuously. Nothing held means the\n"
                  "  beam is not getting back, so every shot will read as a\n"
                  "  miss and this script will print nothing at all.\n"
                  "  Aim it at the reflector, or wind the range pot up. If the\n"
                  "  indicator LED is dark it is a supply fault instead.\n",
                  flush=True)
    else:
        if held:
            print(f"WARNING: {names(held)} already held with the hoop clear.\n"
                  "  Check the indicator LED before touching the pot: dark\n"
                  "  means no power (an unpowered E18 sinks its output too, so\n"
                  "  it looks identical to detecting everything), lit means the\n"
                  "  pot is wound far enough to see a surface. Turn it down --\n"
                  "  a release prints below.\n", flush=True)
        else:
            print("idle state clean: nothing held\n", flush=True)


def watch(path, beam_break):
    """Print the held set whenever it changes, for aiming and pot tuning.

    The edge-driven report needs edges, so it says nothing useful while the
    output sits stuck -- which is exactly when you are turning the pot. This
    polls the state instead. Wind the pot until the held set matches what the
    mode wants: something held on --beam-break, nothing on --diffuse.
    """
    want = "something held (K-number = the input you wired)" if beam_break \
        else "nothing held"
    print(f"watching {path} — state prints on every change, Ctrl-C to stop\n"
          f"with the hoop clear you want: {want}\n", flush=True)
    # Non-blocking: the ioctl reports state without consuming events, so the
    # queue still has to be drained or it fills and backs up.
    f = open(path, "rb")
    fcntl.fcntl(f, fcntl.F_SETFL, os.O_NONBLOCK)
    previous = object()
    start = time.monotonic()
    while True:
        try:
            while f.read(SIZE):
                pass
        except BlockingIOError:
            pass
        current = held_codes(f)
        if current != previous:
            print(f"[{time.monotonic() - start:6.1f}s] held: {names(current)}",
                  flush=True)
            previous = current
        time.sleep(0.05)


def report(path, beam_break):
    """One line per basket, with the two numbers PLAN.md §4 needs."""
    # On --beam-break the ball *releases* the button, so value 0 opens the
    # detection and value 1 closes it. --diffuse is the other way round. Past
    # this one line the loop below does not care which mode it is in.
    detect_value = 0 if beam_break else 1

    print(f"reading {path}", flush=True)
    print(f"mode: {'beam-break (basket = release)' if beam_break else 'diffuse (basket = press)'}",
          flush=True)
    print("wave a hand through the hoop — Ctrl-C to stop\n", flush=True)

    detections = 0
    doubles = 0
    broke_at = None
    last_detect = None

    with open(path, "rb") as f:
        check_idle(f, beam_break)

        while True:
            _, _, etype, code, value = struct.unpack(FMT, f.read(SIZE))
            if etype != EV_KEY or value == 2:       # ignore autorepeat
                continue
            now = time.monotonic()

            if value == detect_value:               # beam interrupted
                detections += 1
                broke_at = now
                if last_detect is None:
                    gap, flag = "    first", ""
                else:
                    gap_ms = (now - last_detect) * 1000
                    gap, flag = f"gap {gap_ms:7.0f}ms", ""
                    if gap_ms < LOCKOUT_MS:
                        doubles += 1
                        flag = f"  <-- DOUBLE? under {LOCKOUT_MS:.0f}ms lockout"
                last_detect = now
                print(f"DETECT #{detections:<4} K{code - BTN_FIRST + 1:<3} "
                      f"{gap}{flag}", flush=True)
            elif broke_at is not None:              # beam restored
                print(f"         break {(now - broke_at) * 1000:7.0f}ms",
                      flush=True)
                broke_at = None


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--device", default=DEV, help="input device (default: the "
                    "encoder by-id path)")
    ap.add_argument("--diffuse", action="store_true",
                    help="sensor watches open air and the ball reflects, so a "
                         "basket is a button PRESS (default: beam-break, where "
                         "it is a RELEASE)")
    ap.add_argument("--watch", action="store_true",
                    help="print live held state on every change, instead of "
                         "the per-detection report (use this to tune the pot)")
    args = ap.parse_args()
    beam_break = not args.diffuse

    if args.watch:
        watch(args.device, beam_break)
    else:
        report(args.device, beam_break)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nstopped")
