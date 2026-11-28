#!/usr/bin/env python3
"""Hold ONE static frame of known colours, to tell a colour fault from a bug.

    ~/venvs/blinka_venv/bin/python hardware_test/color_test.py

Everything is on screen at once, so there is no guessing which stage is showing:

    top half     four bars, left to right:  RED | GREEN | BLUE | WHITE
    bottom half  the same gradient menu.py fills text with, unmasked

Read the bars left to right. If they are not red/green/blue/white in that order,
the fault is in the panel or piomatter, not in any drawing code — the pixels
this sends are printed for comparison.
"""

import argparse
import sys
import time

sys.path.insert(0, "/home/admin/arcade-hoop")

import numpy as np
from PIL import Image

import menu

BARS = [("RED", (255, 0, 0)), ("GREEN", (0, 255, 0)),
        ("BLUE", (0, 0, 255)), ("WHITE", (255, 255, 255))]


def build():
    img = Image.new("RGB", (menu.WIDTH, menu.HEIGHT), (0, 0, 0))
    half = menu.HEIGHT // 2
    bar_w = menu.WIDTH // len(BARS)

    for i, (name, rgb) in enumerate(BARS):
        x0 = i * bar_w
        img.paste(rgb, (x0, 0, x0 + bar_w, half))
        print(f"  top    x {x0:2}-{x0 + bar_w - 1:2}: {name:5} {rgb}")

    ramp = menu.rainbow_columns(0.0, half)
    img.paste(ramp, (0, half))
    row = np.asarray(ramp)[0]
    quarter = menu.WIDTH // 4
    print("  bottom half: rainbow ramp, "
          + ", ".join(f"x={x} {row[x].tolist()}"
                      for x in (0, quarter, quarter * 2, menu.WIDTH - 1)))
    return img


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--hold", type=float, default=240.0,
                    help="seconds to hold the frame (default 240)")
    args = ap.parse_args()

    print("sending:")
    img = build()

    lock = menu.acquire_panel()          # must outlive the matrix
    framebuffer = np.asarray(img) + 0
    matrix = menu.open_matrix(framebuffer)
    framebuffer[:] = np.asarray(img)
    matrix.show()
    print(f"\nframe is up, holding {args.hold:.0f}s — read the top bars "
          "left to right", flush=True)

    try:
        time.sleep(args.hold)
    except KeyboardInterrupt:
        pass
    finally:
        img.paste((0, 0, 0), (0, 0, menu.WIDTH, menu.HEIGHT))
        framebuffer[:] = np.asarray(img)
        matrix.show()
        print("panel blanked")
        del lock


if __name__ == "__main__":
    main()
