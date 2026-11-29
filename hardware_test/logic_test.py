#!/usr/bin/env python3
"""Check the sensor logic with no sensor, no encoder and no panel attached.

    ~/venvs/blinka_venv/bin/python hardware_test/logic_test.py

Everything here runs against a fake pin (gpiozero's MockFactory) and fake
pygame events, so it can be run over SSH with the cabinet in pieces. It covers the
one thing about this project that is easy to get silently backwards:

    which edge is a basket

Get that wrong and nothing errors. The count just comes out low, or arrives
~50 ms late on every shot, and you find out by watching a buzzer disagree with
the score. PLAN.md §3 sets SENSOR_BEAM_BREAK from how the sensor is mounted;
this asserts that every path downstream actually honours it.

It also pins down SENSOR_LOCKOUT's behaviour, which is the number most likely to
be edited by hand once real throws are being measured.

What this does NOT prove: that the sensor is powered, aimed, in range, or wired
to the right pin. Nothing in software can -- `gpio_sensor_test.py --watch` is
the test for all of that, and it reports which SENSOR_BEAM_BREAK the hardware
is actually asking for.
"""
import contextlib
import io
import queue
import sys
import time

sys.path.insert(0, "/home/admin/arcade-hoop")

from gpiozero import Device
from gpiozero.pins.mock import MockFactory

import numpy as np

import menu

PASS, FAIL = "  ok  ", "  FAIL"
failures = []


def check(name, got, want):
    ok = got == want
    if not ok:
        failures.append(name)
    print(f"{PASS if ok else FAIL}  {name}"
          f"{'' if ok else f'   got {got!r}, want {want!r}'}")


def drain(q):
    """Empty a SimpleQueue, returning how many items were in it."""
    n = 0
    while True:
        try:
            q.get_nowait()
            n += 1
        except queue.Empty:
            return n


def gpio_edges(beam_break):
    """Drive a fake GPIO through one basket; return (on_interrupt, on_recover).

    Counting total hits is not enough. A ball gives two edges either way round
    -- the beam is interrupted, then it recovers -- so watching the WRONG edge
    still yields exactly one hit per shot and a naive count passes. It just
    arrives late, when the ball has finished falling (PLAN.md §4). Draining the
    queue after each edge separately is what tells those apart.

    Want (1, 0): scored the moment the beam broke, nothing on recovery.
    """
    Device.pin_factory = MockFactory()
    menu.SENSOR_BEAM_BREAK = beam_break
    idle_low = beam_break            # beam-break idles LOW: it sees a return
    pin = Device.pin_factory.pin(menu.SENSOR_PIN)

    def drive(low):
        pin.drive_low() if low else pin.drive_high()
        time.sleep(0.05)             # let the callback thread run

    # gpio_sensor() prints a warning about the idle state on entry, and on the
    # mock it is always wrong -- see below. Swallow it so the report stays
    # readable; gpio_sensor_test.py is where that warning earns its keep.
    with contextlib.redirect_stdout(io.StringIO()):
        with menu.gpio_sensor() as beam:
            assert beam is not None, "gpio_sensor() refused the mock pin"
            hits = beam.hits
            # Settle to idle INSIDE the block. Claiming a MockPin with
            # pull_up=True drives it high, discarding whatever it was set to
            # beforehand, so the idle state has to be established after the
            # Button exists -- and the edge from settling discarded.
            drive(idle_low)
            drain(hits)

            drive(not idle_low)              # ball interrupts the beam
            on_interrupt = drain(hits)
            drive(idle_low)                  # beam recovers behind it
            on_recover = drain(hits)

    Device.pin_factory = None
    return on_interrupt, on_recover


class FakeMatrix:
    def show(self):
        pass


class _NoEvents:
    @staticmethod
    def get():
        return []

    @staticmethod
    def clear():
        pass


class FakePygame:
    JOYBUTTONDOWN, JOYBUTTONUP = 10, 11
    event = _NoEvents


def play_rounds():
    """Drive menu.play_round() for each mode with the clock wound right down.

    The real loop, the real BasketCounter, the real end conditions -- only the
    panel and the durations are fake. Rounds that normally take a minute run in
    under a second, which is the only reason this can live in a test that is
    meant to be run casually.
    """
    from PIL import Image
    img = Image.new("RGB", (menu.WIDTH, menu.HEIGHT))
    fb = np.zeros((menu.HEIGHT, menu.WIDTH, 3), dtype=np.uint8)
    pg, mx = FakePygame(), FakeMatrix()

    saved = (menu.FRAME_DELAY, menu.ROUND_SECONDS, menu.TARGET_21,
             menu.CAP_21, menu.SENSOR_LOCKOUT, menu.level_spec,
             menu.LEVEL_FLASH)
    menu.FRAME_DELAY = 0.0
    menu.SENSOR_LOCKOUT = 0.001
    out = []
    try:
        def baskets(n, spacing=0.01, idle_ok=True):
            """A Beam pre-filled with n detections, spaced past the lockout."""
            q = queue.SimpleQueue()
            t = time.monotonic()
            for i in range(n):
                q.put(t + i * spacing)
            return menu.Beam(q, idle_ok)

        menu.ROUND_SECONDS = 0.3
        r = menu.play_round(menu.MODE_60, baskets(7), img, fb, mx, pg)
        out.append(("60 seconds: scores the basket count", r["score"], 7))
        out.append(("60 seconds: ends on its own", r is not None, True))

        menu.TARGET_21, menu.CAP_21 = 3, 5.0
        r = menu.play_round(menu.MODE_21, baskets(3), img, fb, mx, pg)
        out.append(("21: reaching the target ends the round",
                    r["hits"], 3))
        out.append(("21: scores elapsed time, not baskets",
                    isinstance(r["score"], float) and r["score"] < 1.0, True))

        menu.CAP_21 = 0.3
        r = menu.play_round(menu.MODE_21, baskets(0), img, fb, mx, pg)
        out.append(("21: giving up records no score at all", r["score"], None))

        # Fail level 1: two baskets needed, none delivered, clock 0.3s.
        menu.level_spec = lambda level: (2, 0.3)
        menu.LEVEL_FLASH = 0.05
        r = menu.play_round(menu.MODE_LEVELS, baskets(0), img, fb, mx, pg)
        out.append(("Levels: failing level 1 scores 0", r["score"], 0))

        # Exactly the target: clears level 1, then level 2 times out empty.
        r = menu.play_round(menu.MODE_LEVELS, baskets(2), img, fb, mx, pg)
        out.append(("Levels: scores levels COMPLETED, not reached",
                    r["score"], 1))
        # Double the target, all inside one frame. Still one level: baskets
        # over the target do not bank towards the next one.
        r = menu.play_round(menu.MODE_LEVELS, baskets(4), img, fb, mx, pg)
        out.append(("Levels: surplus baskets do not bank into the next level",
                    r["score"], 1))
    finally:
        (menu.FRAME_DELAY, menu.ROUND_SECONDS, menu.TARGET_21, menu.CAP_21,
         menu.SENSOR_LOCKOUT, menu.level_spec, menu.LEVEL_FLASH) = saved
    return out


def main():
    print(__doc__.split("\n\n")[0], "\n")

    print("GPIO route — the hit must land on the interrupt, not the recovery")
    check("beam-break: (on interrupt, on recover)", gpio_edges(True), (1, 0))
    check("diffuse:    (on interrupt, on recover)", gpio_edges(False), (1, 0))

    print(f"\nLockout — SENSOR_LOCKOUT is {menu.SENSOR_LOCKOUT * 1000:.0f}ms")
    lock = menu.SENSOR_LOCKOUT
    c = menu.BasketCounter()
    check("first detection always scores", c.count(1000.0), True)
    check("ball, then net, half a lockout later -> swallowed",
          c.count(1000.0 + lock / 2), False)
    check("bounce back up, still inside the window -> swallowed",
          c.count(1000.0 + lock * 0.9), False)
    check("next real shot, a full lockout after the last bounce -> scores",
          c.count(1000.0 + lock * 0.9 + lock * 1.1), True)
    check("hits counts baskets", c.hits, 2)
    check("raw counts every detection", c.raw, 4)

    # The quiet period runs from the last DETECTION, not the last scored hit:
    # a net that keeps swinging through the beam past one lockout is still the
    # same basket. This is the double-count seen on the mounted hoop.
    c = menu.BasketCounter()
    c.count(2000.0)
    for i in range(1, 6):
        c.count(2000.0 + lock * 0.6 * i)        # runs to 3x the lockout
    check("a bounce train longer than one lockout is still one basket",
          c.hits, 1)
    check("and the shot after it has gone quiet scores",
          c.count(2000.0 + lock * 3.0 + lock * 1.1), True)

    # ...but not forever: a line that never goes quiet must not swallow the
    # rest of the round.
    cap = menu.SENSOR_LOCKOUT_MAX
    c = menu.BasketCounter()
    t = 3000.0
    c.count(t)
    while t < 3000.0 + cap * 2.5:
        t += lock * 0.5
        c.count(t)
    check("a line that never goes quiet scores once per SENSOR_LOCKOUT_MAX",
          c.hits, 3)

    # --- game (PLAN.md milestone 4) ---
    print("\nHighscore direction — per mode, and the one that bites silently")
    check("60 seconds: more baskets wins",
          menu.is_best(menu.MODE_60, 12, {menu.MODE_60: 9}), True)
    check("60 seconds: fewer does not",
          menu.is_best(menu.MODE_60, 5, {menu.MODE_60: 9}), False)
    # MODE_21 scores the TIME to sink 21, so smaller is better. Getting this
    # backwards records the slowest run ever played as the record, and it can
    # then never be beaten.
    check("21: a faster time wins",
          menu.is_best(menu.MODE_21, 31.0, {menu.MODE_21: 44.0}), True)
    check("21: a slower time does not",
          menu.is_best(menu.MODE_21, 52.0, {menu.MODE_21: 44.0}), False)
    check("any mode: first ever score is a best",
          menu.is_best(menu.MODE_21, 999.0, {}), True)

    print("\nLevel ramp")
    specs = [menu.level_spec(n) for n in range(1, 16)]
    targets = [t for t, _ in specs]
    seconds = [sec for _, sec in specs]
    check("targets strictly increase", targets == sorted(set(targets)), True)
    check("seconds never increase", seconds == sorted(seconds, reverse=True),
          True)
    check("seconds hit a floor and stay there", min(seconds) >= 15.0, True)
    check("the ramp keeps steepening past the floor",
          targets[-1] > targets[-2] and seconds[-1] == seconds[-2], True)

    print("\nScore formatting")
    check("clock pads seconds", menu.clock(47), "0:47")
    check("clock rolls minutes", menu.clock(65), "1:05")
    check("clock clamps negatives", menu.clock(-3), "0:00")
    check("a count formats bare", menu.format_score(menu.MODE_60, 12), "12")
    check("a time formats with a unit",
          menu.format_score(menu.MODE_21, 44.25), "44.2s")

    print("\nHighscore file — must never raise, whatever is in it")
    import json as _json, tempfile, os as _os
    real = menu.HIGHSCORE_PATH
    tmpdir = tempfile.mkdtemp()
    try:
        menu.HIGHSCORE_PATH = _os.path.join(tmpdir, "highscores.json")
        check("missing file reads as empty", menu.load_highscores(), {})
        menu.save_highscores({menu.MODE_60: 12, menu.MODE_21: 44.2})
        check("round-trips what was saved",
              menu.load_highscores(), {menu.MODE_60: 12, menu.MODE_21: 44.2})
        with open(menu.HIGHSCORE_PATH, "w") as f:
            f.write("{not json at all")
        check("corrupt file reads as empty", menu.load_highscores(), {})
        with open(menu.HIGHSCORE_PATH, "w") as f:
            _json.dump(["a", "list"], f)
        check("wrong shape reads as empty", menu.load_highscores(), {})
        with open(menu.HIGHSCORE_PATH, "w") as f:
            _json.dump({menu.MODE_60: "twelve", "Bogus": 3}, f)
        check("junk values and unknown modes are dropped",
              menu.load_highscores(), {})
    finally:
        menu.HIGHSCORE_PATH = real
        __import__("shutil").rmtree(tmpdir, ignore_errors=True)

    print("\nIdle verdict — a misaimed sensor must be detectable before a round")
    for beam_break, idle_low, want in [(True, True, True), (True, False, False),
                                       (False, False, True), (False, True, False)]:
        got = menu.beam_idle_ok(idle_low, beam_break=beam_break)
        mount = "beam-break" if beam_break else "diffuse   "
        level = "LOW " if idle_low else "HIGH"
        check(f"{mount}, idle {level} -> beam {'ready' if want else 'NOT ready'}",
              got, want)

    print("\nNothing the game can put on screen clips off the panel")
    worst = []
    for level in range(1, 40):
        target, allowed = menu.level_spec(level)
        worst.append(menu.level_label(level, allowed))
        worst.append(f"{target}/{target}")
    worst += ["GET READY", "GAME OVER", "NEW BEST!", "CLEARED", "GO!", "DNF",
              "CHECK SENSOR", "NO BEAM",
              menu.clock(0), menu.clock(599), "999",
              menu.format_score(menu.MODE_21, 299.95),
              f"{menu.TARGET_21}/{menu.TARGET_21}"]
    budget = menu.WIDTH - menu.FIT_MARGIN
    over = [t for t in worst
            if min(menu.fit_font(t, menu.LABEL_FONTS).getlength(t),
                   menu.fit_font(t).getlength(t)) > budget]
    check(f"every label and value fits in {menu.WIDTH}px", over, [])

    print("\nRound end conditions — real loop, fake panel and clock")
    for name, got, want in play_rounds():
        check(name, got, want)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {', '.join(failures)}")
        return 1
    print("all good — the polarity and lockout logic agree with PLAN.md §3/§4.")
    print("This says nothing about the wiring. gpio_sensor_test.py is for that.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
