#!/usr/bin/env python3
"""Print one line per basket, sensor on GPIO0 — PLAN.md milestone 2.

    ~/venvs/blinka_venv/bin/python hardware_test/gpio_sensor_test.py

This is the GPIO counterpart of sensor_test.py, which reads the same sensor
through the USB encoder. Output format is deliberately identical so the two
routes can be compared throw for throw:

    break        how long the beam stayed interrupted (a thrown ball is ~50 ms)
    gap          time since the previous detection

STOP — §3's level gate has been measured, and it came back the expensive way.
Measured 2026-09-20, sensor powered from a Pi USB port, output otherwise
unconnected: the line sits at 5 V whenever the sensor sees nothing and drops to
0 V when it sees a return. That is an internal pull-up to Vcc, so this batch
CANNOT go straight to the pin — no Pi GPIO is 5 V tolerant and the idle level is
the damaging one.

Two ways past it, in the order worth trying:

    1. Move Vcc to 3.3 V -- the `3` pad in the bonnet's lower left corner, or a
       STEMMA QT cable, which needs no soldering. The pull-up then idles at
       3.3 V, which is exactly what the pin wants, and there is nothing to
       build. Check the indicator LED still lights and that it still detects at
       the range the hoop actually needs -- range falls off with supply, so
       check it mounted, not on the bench. No added components and no failure
       mode of its own.
    2. A divider, if it will not run at 3.3 V. The internal pull-up is in
       series with it and its value is not known, so the divider cannot be
       designed on paper -- it has to be measured:

           OUT --[R1 1k]--+-- GPIO0 (pin 27)
                          |
                       [R2]
                          |
                         GND

       R1 is PLAN.md §3's protection resistor. Start R2 at 15k, power the
       sensor with the hoop clear, and measure the junction to GND *before*
       connecting the pin. Want 2.6-3.2 V. Under 2.6, raise R2; over 3.2, lower
       it. One iteration usually lands it.

The USB encoder did not care which variant this was. A GPIO pin cares a great
deal, which is why the encoder route (sensor_test.py) stays working as the
fallback.

Why GPIO0 and not GPIO15. On the Adafruit Triple bonnet GPIO15 is the Matrix E
address line, into a 74AHCT245 and out to the IDC pads. It was undriven while
N_ADDR_LINES was 4; since the 128x64 panel of 2026-09-28 it is 5, so piomatter
drives GPIO15 as an output and a sensor wired there would be fighting it.
GPIO0/GPIO1 are the only pins the bonnet does not use at all, this bonnet has no
HAT ID EEPROM, and both were verified floating on 2026-09-20. Pin 27 also sits
next to a ground pin (25) in its row, where pin 10 sits between two PIO-driven
ones. See PLAN.md §2.

Polarity. The E18 is reflective -- emitter and receiver in one head, output
sinking LOW while it sees a return -- so which edge is a basket depends on what
it is aimed at, and that is a mounting decision:

    --beam-break (default)  aimed at a reflector across the rim, seeing a return
                            continuously. Line idles LOW; basket is the RISING
                            edge. gpiozero calls that when_released.
    --diffuse               aimed at open air, pot wound down, ball reflects.
                            Line idles HIGH; basket is the FALLING edge.

Nothing here latches a pulse in firmware -- that was the encoder's doing and it
is gone on this route -- so the 50 ms break of §4 has to be caught by an
interrupt rather than by polling. gpiozero registers an edge callback with lgpio
and fires it on its own thread; the queue below is what carries that across to
the printing loop, and is the same shape menu.py uses to bridge GPIO into the
frame loop.

Modes:
    (default)   one line per detection, with break and gap timings
    --watch     live level on every change — use this to tune the range pot
    --soak N    count edges for N seconds with nothing in the hoop

--soak is the one check this route needs and the encoder does not. The header
runs PIO-driven pins right alongside this one, and a high-impedance input next
to a fast edge is where phantom triggers come from. Run the matrix, run
--soak 120, and expect zero. A non-zero count is crosstalk or a long unshielded
cable (§4), not a bad sensor.

Bare-pin baselines with the matrix live, 2026-09-20: GPIO0 and GPIO15 both zero
edges in 45 s. That is the floor, not the answer -- **re-run it with the sensor
and its full cable attached**, because the cable is the antenna, not the pin.
"""
import argparse
import queue
import sys
import time

sys.path.insert(0, "/home/admin/arcade-hoop")

from gpiozero import Button

# Read the defaults from menu.py rather than repeating them. Polarity drifting
# between the test script and the game is the exact bug this project keeps
# nearly making: the test says one thing, the panel counts another, and both
# look fine in isolation. One definition, in the file that scores.
try:
    import menu
    SENSOR_PIN = menu.SENSOR_PIN
    DEFAULT_BEAM_BREAK = menu.SENSOR_BEAM_BREAK
    LOCKOUT_MS = menu.SENSOR_LOCKOUT * 1000
    SOURCE = "menu.py"
except Exception as exc:                            # noqa: BLE001
    print(f"note: could not import menu.py ({exc}); using local defaults")
    SENSOR_PIN, DEFAULT_BEAM_BREAK, LOCKOUT_MS = 0, False, 400.0
    SOURCE = "local fallback"

# gpiozero's "pressed" is the line being LOW, which on this sensor means it is
# seeing a return -- NOT that a basket happened. Which of those is the basket is
# `beam_break`, and it is the only place in this file that knows.
#
# pull_up=True stays on even though the E18 brings its own pull-up: the internal
# one is ~50k against a ~15k divider leg, so it moves the high level by
# millivolts, and it leaves the pin defined if the sensor is unplugged.
#
# bounce_time is deliberately None. Debouncing here would hide the very numbers
# this script exists to measure; the lockout belongs in the game loop.
def claim(pin, pull_up=True):
    """Claim `pin`, or exit with something more useful than a traceback.

    Every claim in this file goes through here, including the pull-down probe
    -- which runs first, so a guard that only wrapped sensor() would never see
    the collision.
    """
    try:
        return Button(pin, pull_up=pull_up, bounce_time=None)
    except Exception as exc:                        # noqa: BLE001
        if "busy" not in str(exc).lower():
            raise
        raise SystemExit(
            f"\nGPIO{pin} is already claimed by another process.\n\n"
            "  Almost always menu.py: its Test screen holds the pin for as\n"
            "  long as it is open. Press K1 to leave that screen, or stop the\n"
            "  service:\n\n"
            "      sudo systemctl stop arcade-hoop\n"
            "      ... run this script ...\n"
            "      sudo systemctl start arcade-hoop\n\n"
            "  To see which process it is:\n"
            f"      sudo cat /sys/kernel/debug/gpio | grep 'gpio-{pin} '\n"
            "      sudo lsof /dev/gpiochip0\n\n"
            "  A consumer shown as `lg` is lgpio, i.e. one of these Python\n"
            "  programs. Note that a menu.py from before 2026-09-21 leaks the\n"
            "  claim even after its Test screen is closed and only frees it on\n"
            "  exit -- restart the service if that is the version running.\n")


def sensor(pin):
    # pull_up=True is the only pull-up in the circuit: this E18 has none of its
    # own (PLAN.md §3). It is also why the edges are soft -- see §4.
    #
    # bounce_time is deliberately None. Debouncing here would hide the very
    # numbers this script exists to measure; the lockout belongs in the game
    # loop.
    return claim(pin, pull_up=True)


def check_idle(button, beam_break):
    """Print a verdict on the state the line is sitting in before any edges.

    Worth doing on entry rather than waiting for edges, because on --beam-break
    a working sensor, a sensor aimed at nothing and a sensor with no power all
    emit nothing at all, and only the first sits in the right state.
    """
    low = button.is_pressed
    if beam_break:
        if low:
            print("idle state looks right: line is low, so the beam is landing "
                  "on its reflector.\n", flush=True)
        else:
            print(f"WARNING: GPIO{button.pin.number} is high with the hoop clear.\n"
                  "  On --beam-break a working sensor holds the line LOW -- it\n"
                  "  should be seeing its reflector continuously. High means\n"
                  "  the beam is not getting back, so every shot reads as a\n"
                  "  miss and nothing prints below. Aim it, or wind the range\n"
                  "  pot up. A dark indicator LED means a supply fault instead.\n",
                  flush=True)
        return
    if not low:
        print("idle state clean: line is high\n", flush=True)
        return
    print(f"WARNING: GPIO{button.pin.number} is already low with nothing in the beam.\n"
          "  Check the sensor's indicator LED before touching the pot:\n"
          "    LED dark  -> no power. The output sinks low unpowered, so this\n"
          "                 is a supply fault, not a sensitivity problem.\n"
          "    LED lit   -> powered and detecting. Wind the range pot down; a\n"
          "                 release prints below.\n", flush=True)


def externally_driven(pin):
    """True if something outside the Pi is holding `pin` up.

    The internal pull-down is ~50k. A powered E18 whose output stage has a
    pull-up to Vcc wins against that easily; nothing at all does not. This is
    the one test that separates "the wire is landing" from "the wire is not",
    and it only works before the internal pull-up is engaged -- so it runs
    first, on its own claim of the pin.

    It is not a complete answer. A true open-collector output with no pull-up
    is genuinely floating while it sees nothing, and reads the same as a
    disconnected wire. Waving a hand is what settles that; see watch().
    """
    probe = claim(pin, pull_up=False)
    time.sleep(0.3)
    driven = probe.is_pressed           # pull_up=False -> pressed means HIGH
    probe.close()
    return driven


def watch(pin, beam_break):
    """Live beam test: break the beam, watch the line respond.

    This is the script to run first with a freshly wired sensor, before the
    per-detection report below. It does not assume the polarity is configured
    correctly -- it prints what the line actually does and tells you what to
    set at the end, which is the right order when the mounting is still being
    decided.
    """
    driven = externally_driven(pin)
    button = sensor(pin)                # internal pull-up from here on
    idle_low = button.is_pressed

    print(f"GPIO{pin} live beam test — internal pull-up on, Ctrl-C to finish\n")
    if idle_low:
        print("idle: line LOW. Something is sinking it, which is the sensor")
        print("      seeing a return -- so it is powered and detecting. That is")
        print("      the correct resting state for a BEAM-BREAK mounting.\n")
    elif driven:
        print("idle: line HIGH, held up by the sensor's own pull-up. It is")
        print("      powered and seeing nothing. That is the correct resting")
        print("      state for a DIFFUSE mounting.\n")
    else:
        print("idle: line HIGH, but nothing external is holding it up -- the")
        print("      Pi's own pull-up is. Two causes, and one wave tells you")
        print("      which:")
        print("        * open-collector output with no pull-up, currently not")
        print("          detecting. Normal. A wave will pull the line LOW.")
        print("        * black is not reaching the pin at all. A wave does")
        print("          nothing, and nothing below will ever print.")
        print("      If it is the second: check the pin number first, then")
        print("      that the sensor's indicator LED is lit at all.\n")

    print("wave your hand through the beam now.")
    print("  LOW  = the sensor is seeing a return; HIGH = it is not.")
    print("  Which of those means 'ball' depends on what it is aimed at, so")
    print("  the second column reads it against the idle state above.\n",
          flush=True)

    events = queue.SimpleQueue()
    button.when_pressed = lambda: events.put((time.monotonic(), True))
    button.when_released = lambda: events.put((time.monotonic(), False))

    start = time.monotonic()
    changed_at = start
    low = idle_low
    time_low = 0.0
    detections = []          # (duration of each LOW spell)
    highs = []               # (duration of each HIGH spell)
    detect_times = []

    try:
        while True:
            try:
                at, now_low = events.get(timeout=0.25)
            except queue.Empty:
                continue
            if now_low == low:
                continue
            held = at - changed_at
            if low:
                time_low += held
                detections.append(held)
            else:
                highs.append(held)
            if now_low:
                detect_times.append(at)
            # Two readings on one line. The electrical one is what the pin
            # sees; the hoop one is what it means, worked out from the idle
            # state measured above rather than from any configured polarity.
            # Reporting only the first is what makes a beam-break setup look
            # "mixed" -- LOW while clear and HIGH while crossed is perfectly
            # consistent, it is just the opposite way round from diffuse.
            electrical = "LOW " if now_low else "HIGH"
            meaning = "beam clear" if now_low == idle_low \
                else "BEAM INTERRUPTED"
            label = f"{electrical}  {meaning}"
            print(f"  [{at - start:7.2f}s] {label}   "
                  f"(previous state held {held * 1000:.0f}ms)", flush=True)
            low, changed_at = now_low, at
    except KeyboardInterrupt:
        pass
    finally:
        elapsed = time.monotonic() - start
        if low:
            time_low += time.monotonic() - changed_at
        button.close()
        _verdict(pin, elapsed, time_low, detections, highs, detect_times,
                 driven, beam_break)


def _verdict(pin, elapsed, time_low, lows, highs, detect_times, driven,
             beam_break):
    """Say what the run proved, and what to put in menu.py."""
    print(f"\n--- {elapsed:.0f}s, {len(lows) + len(highs)} transitions ---")
    if not lows and not highs:
        print("The line never moved.")
        if not driven:
            print("  Nothing was holding it up either, so the most likely")
            print(f"  cause is that the sensor's output is not on GPIO{pin}.")
            print("  Check the pin number, then the crimp, then that the")
            print("  indicator LED is lit (dark = no power, not a bad aim).")
        else:
            print("  The sensor is connected and powered but never changed")
            print("  state. Wind the range pot -- it is either seeing")
            print("  everything or nothing at its current threshold.")
        return

    pct_low = 100 * time_low / elapsed
    print(f"line was LOW {pct_low:.0f}% of the time")

    def spread(name, xs):
        if not xs:
            return
        xs = sorted(xs)
        print(f"  {name:22} {len(xs):3}  min {xs[0]*1000:6.0f}ms  "
              f"median {xs[len(xs)//2]*1000:6.0f}ms  max {xs[-1]*1000:6.0f}ms")

    spread("LOW spells (detecting)", lows)
    spread("HIGH spells (clear)", highs)

    # Whichever state the line spends most of its time in is the idle one, and
    # the basket is the departure from it. That is the whole of the setting.
    idle_is_low = pct_low > 50
    want = idle_is_low
    print(f"\nidle state looks like {'LOW' if idle_is_low else 'HIGH'}, so this "
          f"is a {'BEAM-BREAK' if want else 'DIFFUSE'} mounting:")
    print(f"    SENSOR_BEAM_BREAK = {want}      "
          f"# basket is the {'RISING' if want else 'FALLING'} edge")
    if want != beam_break:
        print(f"  ** menu.py currently has {beam_break}. Change it, or the "
              "count will\n     score on the wrong edge -- late, and on the "
              "wrong event.")
    else:
        print("  menu.py already agrees.")

    gaps = [b - a for a, b in zip(detect_times, detect_times[1:])]
    if gaps:
        print(f"\nshortest gap between detections: {min(gaps)*1000:.0f}ms")
        print(f"  SENSOR_LOCKOUT is {LOCKOUT_MS:.0f}ms. It must be shorter than "
              "the gap between\n  two real shots and longer than the ball/net/"
              "bounce train of one.")


def soak(pin, seconds, beam_break):
    """Count edges with nothing in the hoop. Run the matrix while this runs."""
    events = queue.SimpleQueue()
    button = sensor(pin)
    # Watch the edge a basket would arrive on, not just any edge -- a spurious
    # pulse that never produces a scoring edge is not what this is looking for.
    if beam_break:
        button.when_released = lambda: events.put(time.monotonic())
    else:
        button.when_pressed = lambda: events.put(time.monotonic())
    print(f"soaking GPIO{pin} for {seconds}s — keep the hoop clear.\n"
          "Expect 0. Anything else is crosstalk or cable pickup, not the "
          "sensor.\n", flush=True)

    start = time.monotonic()
    count = 0
    while time.monotonic() - start < seconds:
        try:
            at = events.get(timeout=0.5)
        except queue.Empty:
            continue
        count += 1
        print(f"  spurious edge #{count} at {at - start:6.1f}s", flush=True)

    rate = count / seconds * 60
    print(f"\n{count} edges in {seconds}s ({rate:.1f}/min)", flush=True)
    print("clean." if not count else
          "NOT clean -- see the --soak note in this file's docstring.",
          flush=True)


def report(pin, beam_break):
    """One line per detection, with the two numbers §4 needs."""
    events = queue.SimpleQueue()
    button = sensor(pin)
    # Timestamped in the callback, not in the loop, so a slow print below
    # cannot smear the gap measurements. `True` here means "the beam is
    # interrupted", which is the rising edge on --beam-break and the falling
    # one on --diffuse; past this pair the loop does not care which mode it is.
    button.when_pressed = lambda: events.put((time.monotonic(), not beam_break))
    button.when_released = lambda: events.put((time.monotonic(), beam_break))

    print(f"reading GPIO{pin}", flush=True)
    print(f"mode: {'beam-break (basket = rising edge)' if beam_break else 'diffuse (basket = falling edge)'}",
          flush=True)
    print("wave a hand through the hoop — Ctrl-C to stop\n", flush=True)
    check_idle(button, beam_break)

    detections = 0
    doubles = 0
    broke_at = None
    last_detect = None

    while True:
        now, pressed = events.get()

        if pressed:                                 # beam interrupted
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
            print(f"DETECT #{detections:<4} GPIO{pin:<3} {gap}{flag}",
                  flush=True)
        elif broke_at is not None:                  # beam restored
            print(f"         break {(now - broke_at) * 1000:7.0f}ms",
                  flush=True)
            broke_at = None


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--pin", type=int, default=SENSOR_PIN,
                    help=f"BCM pin (default: {SENSOR_PIN}, from menu.py)")
    mount = ap.add_mutually_exclusive_group()
    mount.add_argument("--diffuse", dest="beam_break", action="store_false",
                       help="sensor watches open air and the ball reflects: "
                            "line idles HIGH, basket is the FALLING edge")
    mount.add_argument("--beam-break", dest="beam_break", action="store_true",
                       help="sensor watches a reflector and the ball "
                            "interrupts it: line idles LOW, basket is the "
                            "RISING edge")
    ap.set_defaults(beam_break=DEFAULT_BEAM_BREAK)
    ap.add_argument("--watch", action="store_true",
                    help="print the live line state on every change, instead "
                         "of the per-detection report (use this to tune the "
                         "pot)")
    ap.add_argument("--soak", type=float, metavar="SECONDS",
                    help="count edges for SECONDS with the beam clear, to "
                         "check for matrix crosstalk")
    args = ap.parse_args()
    beam_break = args.beam_break
    print(f"({SOURCE}: GPIO{SENSOR_PIN}, "
          f"{'beam-break' if DEFAULT_BEAM_BREAK else 'diffuse'}, "
          f"lockout {LOCKOUT_MS:.0f}ms)\n")

    if args.watch:
        watch(args.pin, beam_break)
    elif args.soak:
        soak(args.pin, args.soak, beam_break)
    else:
        report(args.pin, beam_break)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nstopped")
