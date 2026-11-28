#!/usr/bin/env python3
"""Fill the WHOLE panel with one colour at a time, to isolate a dead channel.

    ~/venvs/blinka_venv/bin/python hardware_test/channel_test.py

color_test.py puts four bars up at once, which cannot tell "green is dead" from
"green is drawn in the wrong place". This draws one solid full-screen colour per
step, so each step has only two outcomes — the panel is that colour, or it is
not. Two things to report per step:

    the COLOUR   wrong colour  -> channel mapping; nothing at all -> dead channel
    the COVERAGE solid fill    -> addressing is fine
                 lines/bands   -> address lines or lane mapping, not colour

The last two steps are deliberate: DIM RED separates a real red channel from a
stuck-on one (a stuck channel cannot dim), and ROW WALK lights four single rows
to show which rows the panel can reach at all.
"""

import argparse
import sys
import time

sys.path.insert(0, "/home/admin/arcade-hoop")

import numpy as np
from PIL import Image

import menu

STEPS = [("RED",      (255, 0, 0)),
         ("GREEN",    (0, 255, 0)),
         ("BLUE",     (0, 0, 255)),
         ("WHITE",    (255, 255, 255)),
         ("DIM RED",  (40, 0, 0))]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hold", type=float, default=6.0,
                    help="seconds per step (default 6)")
    args = ap.parse_args()

    lock = menu.acquire_panel()          # must outlive the matrix
    framebuffer = np.zeros((menu.HEIGHT, menu.WIDTH, 3), dtype=np.uint8)
    matrix = menu.open_matrix(framebuffer)

    try:
        for name, rgb in STEPS:
            framebuffer[:] = rgb
            matrix.show()
            print(f"  full screen {name:8} {str(rgb):15} "
                  f"-- solid? right colour?", flush=True)
            time.sleep(args.hold)

        # Four single white rows, one per step, spread across the panel. A
        # panel that shows bands rather than fills will light the wrong row
        # here, or several.
        for y in (0, 8, 16, 24):
            framebuffer[:] = 0
            framebuffer[y, :] = (255, 255, 255)
            matrix.show()
            print(f"  row walk: ONE white row at y={y:2} "
                  "-- how many rows light, and where?", flush=True)
            time.sleep(args.hold)
    except KeyboardInterrupt:
        pass
    finally:
        framebuffer[:] = 0
        matrix.show()
        print("panel blanked")
        del lock


if __name__ == "__main__":
    main()
