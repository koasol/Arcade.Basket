#!/usr/bin/env python3
"""Three-button menu on the 128x64 LED matrix.

K3 moves the pointer up, K2 moves it down, K1 selects (pygame buttons 2, 1
and 0 -- the silkscreen is one ahead of pygame).

    ~/venvs/blinka_venv/bin/python menu.py

Layout can be checked without the panel attached:

    ~/venvs/blinka_venv/bin/python menu.py --preview /tmp/m.png --screen play

Panel geometry is lifted verbatim from ~/player_display.py — see PLAN.md §1,
the wrong pinout lights nothing and raises no error.
"""

import argparse
import colorsys
import contextlib
import fcntl
import json
import os
import queue
import signal
import subprocess
import sys
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# --- panel wiring (PLAN.md §1) ---
# One 128x64 HUB75 panel at 2.5mm pitch, 1/32 scan: 2 RGB lanes x 32 addresses.
# This was a 64x32 panel (WIDTH 64, N_ADDR_LINES 4) until 2026-09-28.
#
# Both numbers were wrong for the new panel and they went wrong differently,
# which is why the symptom was two flickering copies side by side:
#
#   WIDTH 64 on a 128-wide panel clocks half a row into the shift register
#   before the latch, so every row shows the new 64 pixels next to whatever
#   the register still held from the row before -- the image, twice.
#
#   N_ADDR_LINES 4 leaves the E address line undriven, so the panel's 32
#   address pairs are addressed as 16 and each frame is lit for half the duty
#   it should be -- the flicker, and the vertical doubling underneath it.
#
# Changing N_ADDR_LINES to 5 makes piomatter drive GPIO15 (Matrix E). That is
# a change to the bonnet's behaviour and not just to this file: see the
# SENSOR_PIN note below, and check the bonnet's Addr-E slide switch lands E on
# the IDC pad this panel expects (PLAN.md §2).
WIDTH = 128
N_LANES = 2
N_ADDR_LINES = 5
HEIGHT = N_LANES << N_ADDR_LINES        # 64

# --- menus ---
MAIN, PLAY, SETTINGS, LANGS, THEMES_MENU = (
    "main", "play", "settings", "language", "theme")

# Menus hold stable item *ids*, never display text. Two reasons, both of which
# would otherwise bite the moment a second language exists:
#   - highscores.json is keyed by mode id ("60 seconds", "21", "Levels"), so a
#     translated label used as a key would orphan every stored score the first
#     time someone switched to Norsk.
#   - dispatch below matches on id, so it keeps working in any language.
# menu_label() is the only thing that turns an id into words.
MENUS = {
    MAIN:        ["play", "highscore", "settings", "sleep"],
    PLAY:        ["Levels", "21", "60 seconds", "back"],
    SETTINGS:    ["test", "calibration", "language", "theme", "wifi", "update",
                  "back"],
    LANGS:       ["lang:en", "lang:no", "back"],
    THEMES_MENU: ["theme:classic", "theme:amber", "theme:neon", "back"],
}

# Where "back" goes from each submenu. MAIN has no parent and no Back entry.
PARENT = {PLAY: MAIN, SETTINGS: MAIN, LANGS: SETTINGS, THEMES_MENU: SETTINGS}

# 20px rows, doubled with the panel from the 10px that 32px of height held.
# Still 3 of them and not the 4 that 64px would now fit at ROW_H 16: the
# point of the taller panel is the 9->18pt jump in the face, and at a 16px
# pitch the descenders of adjacent rows collide again, which on the panel
# reads as one grey smear.
ROW_H = 20
VISIBLE = 3

FONT_DIR = "/usr/share/fonts/truetype/liberation/"
# PLAN.md §8 reaches for Liberation Sans *Narrow*, but that is a constraint of
# the long attract-mode string. These labels are short, so the full-width Bold
# face fits ("60 seconds" is the widest at 98px of the 102px budget) and has
# much heavier strokes, which is what carries on an LED matrix. Labels beyond
# ~10 characters will overflow into the scroll arrows — measure before adding
# one: the budget is WIDTH - TEXT_X - the arrow gutter, not WIDTH.
FONT = ImageFont.truetype(FONT_DIR + "LiberationSans-Bold.ttf", 18)

TEXT_X = 16                             # leaves room for the pointer

# --- themes ---
# Every colour the UI draws lives in a theme, and THEME is swapped wholesale at
# runtime, so nothing may capture a colour at import time. That is why draw_big
# takes fill=None rather than fill=THEME["idle"] as a default argument: a
# default is evaluated once, when the module loads, and would pin the first
# theme forever no matter what the menu said afterwards.
#
# The brightness work applies to all three: "selected" is the panel's ceiling
# and cannot be raised, so each theme's legibility rests on keeping "idle" well
# clear of black. Measured luma (Rec.709) of idle is ~112-130 in all three,
# against ~195-255 for selected -- roughly the 2:1 that survived on the real
# panel. A new theme that dims idle much below 100 will look washed out in the
# room, not just on screen.
THEMES = {
    # The original palette: white on grey with an orange pointer.
    "classic": {"selected": (255, 255, 255), "idle":     (130, 130, 130),
                "pointer":  (255, 150, 0),   "scroll":   (100, 100, 100),
                "bar_ok":   (0, 200, 60),    "bar_warn": (255, 170, 0),
                "bar_low":  (255, 40, 40),   "warn_dim": (146, 32, 32)},
    # Monochrome amber, as in a CRT arcade cabinet: one hue throughout, so the
    # bars read by brightness rather than by colour.
    "amber":   {"selected": (255, 190, 60),  "idle":     (170, 105, 20),
                "pointer":  (255, 225, 150), "scroll":   (120, 70, 10),
                "bar_ok":   (255, 170, 0),   "bar_warn": (255, 120, 0),
                "bar_low":  (255, 60, 0),    "warn_dim": (140, 35, 0)},
    # Cyan and magenta. The loudest of the three and the one that shows off
    # what the panel can do, at the cost of the calmest menu.
    "neon":    {"selected": (120, 255, 255), "idle":     (130, 110, 200),
                "pointer":  (255, 60, 220),  "scroll":   (80, 60, 130),
                "bar_ok":   (0, 255, 180),   "bar_warn": (255, 230, 0),
                "bar_low":  (255, 40, 120),  "warn_dim": (150, 25, 70)},
}
DEFAULT_THEME = "classic"
# Mutated in place by apply_theme, never rebound, so a module-level reference
# taken at import still sees the current colours.
THEME = dict(THEMES[DEFAULT_THEME])


def apply_theme(name):
    """Swap the live palette. Unknown names fall back rather than crash."""
    if name not in THEMES:
        print(f"settings: unknown theme {name!r}; using {DEFAULT_THEME}")
        name = DEFAULT_THEME
    THEME.clear()
    THEME.update(THEMES[name])
    return name

# Labels drawn as a flowing rainbow rather than flat white/grey. A menu holding
# one of these redraws every frame instead of only on input.
RAINBOW_LABELS = {"highscore"}
RAINBOW_IDLE_VALUE = 0.65               # dimmed to match THEME["idle"]'s weight

# --- highscore screen ---
# Narrow Bold is the widest face that still fits "Highscore" across 128px at a
# size worth looking at: 112px at 28pt, vs 137px for the full-width Bold.
HIGHSCORE_FONT = ImageFont.truetype(FONT_DIR + "LiberationSansNarrow-Bold.ttf", 28)
# Turns of the colour wheel spanned by the text, so the whole spectrum lands
# inside the word regardless of how wide it is. Above 1.0 the ramp repeats.
RAINBOW_SPREAD = 1.0
RAINBOW_SPEED = 0.15                    # hue turns per second; 0 freezes it

# --- test screen (PLAN.md milestone 3) ---
# Big enough to read across a room, and the tallest that still leaves room for
# the label above it. Narrow Bold keeps 3 digits inside 128px.
TEST_FONT = ImageFont.truetype(FONT_DIR + "LiberationSansNarrow-Bold.ttf", 36)
TEST_LABEL_Y = 2
# Tried largest-first by fit_font. Narrow Bold keeps three digits inside 128px;
# the 26 catches "NO BEAM" and the like, which the 36 does not.
BIG_FONTS = [TEST_FONT,
             ImageFont.truetype(FONT_DIR + "LiberationSansNarrow-Bold.ttf", 26),
             FONT]
# Labels get the same fitting treatment as values. PLAN.md §8: long strings
# clip silently, and "LEVEL 15   15s" is 123px of the 124px budget -- a level
# the ramp genuinely reaches. Narrow Bold at the same size buys ~25%, which is
# what catches "CHECK SENSOR" and the three-digit levels past it.
LABEL_FONTS = [FONT,
               ImageFont.truetype(FONT_DIR + "LiberationSansNarrow-Bold.ttf", 18)]
BAR_H = 4                               # time strip along the bottom, px
# --- sensor (PLAN.md §3) ---
# The E18 is on GPIO0, physical pin 27, powered from the bonnet's 3.3V pad.
# The encoder route was dropped on 2026-09-20 after it failed on the bench; the
# buttons are still on the encoder, only the sensor moved off it.
#
# Running the sensor at 3.3V rather than 5V is what makes this safe with no
# divider and no shifter: its output cannot rise above its own supply, so the
# worst it can present to the pin is exactly the 3.3V the pin wants. Do not
# move it back to 5V without re-reading PLAN.md §3.
#
# GPIO0, not GPIO15. On the Adafruit Triple bonnet GPIO15 is the Matrix E
# address line, wired into a 74AHCT245 and out to the IDC pads. It was
# undriven while N_ADDR_LINES was 4; at 5 piomatter drives it as a PIO output,
# so anything wired there is now shorted against a push-pull driver.
#
# PLAN.md §2 named this as the one way the sensor route could fail
# catastrophically, and said it would fail the moment the panel changed rather
# than when a wire moved. The panel changed on 2026-09-28 and it cost nothing,
# because the sensor came off GPIO15 on 2026-09-20.
#
# GPIO0/GPIO1 are the only pins the bonnet leaves alone, and this bonnet has no
# HAT ID EEPROM, so the usual reason to avoid them does not apply.
# See PLAN.md §2.
SENSOR_PIN = 0
# Which way round the beam is, which is a mounting decision and not a
# preference. The E18 is reflective -- emitter and receiver in one head, output
# sinking LOW while it sees a return, open (HIGH) otherwise.
#
#   True   beam-break. It watches a reflector across the hoop and sees a
#          return continuously; a ball interrupts it. Line idles LOW, a basket
#          is the RISING edge.
#   False  diffuse. It watches open air with the range pot wound down and sees
#          nothing; the ball itself reflects. Line idles HIGH, a basket is the
#          FALLING edge.
#
# **Measured 2026-09-21: beam-break.** Idle reads LOW 60/60 samples, and
# crossing the beam drives it HIGH. That is the sensor watching something that
# reflects and the ball interrupting it, which is the arrangement PLAN.md §3
# argues for anyway -- the thing being detected is a surface you aimed, not
# dark rubber at an unknown angle.
#
# This was False until 2026-09-21 and that mismatch is why crossings read as
# unreliable: the basket was being scored on the falling edge, i.e. when the
# beam came *back*, after the ball had finished passing. A crossing that never
# fully restored, or restored during the lockout, scored nothing at all.
#
# `gpio_sensor_test.py --watch` prints what the line actually does and names
# the setting on exit. Set this from that, never from intent -- and do not flip
# it to "fix" a line stuck in the wrong state, because an unpowered E18 sinks
# its output too. The indicator LED is the only honest signal about power.
SENSOR_BEAM_BREAK = True
# K4 on the encoder is a manual basket. Shorting its two pins is
# indistinguishable from a real hit by the time it reaches the counter below,
# which is what keeps milestones 3 and 4 testable with no beam mounted.
# This was K2 until 2026-11-29, when K2 became the menu's Down button: a
# button the player can reach must not score. Leave K4 unwired on the cabinet
# front, or anyone can press their way to a highscore.
SENSOR_BUTTON = 3
# PLAN.md §4: the ball, then the net, then a bounce back up can each break the
# beam, so one shot can arrive as several events. After a scored basket the
# beam has to stay quiet for this long before the next detection can score.
#
# Quiet since the last *detection*, not since the scored hit. It ran from the
# scored hit until 2026-11-29 and that double- and triple-counted on the
# mounted hoop: a net still swinging through the beam 0.4s after the ball is
# outside a fixed window, and scored again. Every detection now pushes the
# window out, so one shot is one basket however long the net keeps moving.
#
# This is the number most likely to need tuning on real throws -- the screen
# prints counted vs raw on exit so the two can be compared. Raise it if one
# shot still scores twice; lower it if two quick shots score once.
SENSOR_LOCKOUT = 0.4
# The longest one basket may hold the lockout open. Without it a line that
# never goes quiet (a loose wire, the sensor aimed at the swinging net) would
# score once and then swallow every shot for the rest of the round.
SENSOR_LOCKOUT_MAX = 2.0
# Most detections this many per frame, then give up and say so. A real hand
# pass is ~20 edges (measured 2026-09-20), so this is 25x a normal burst and
# nothing legitimate should ever reach it.
DRAIN_LIMIT = 500

# --- game (PLAN.md milestone 4) ---
# The three Play entries. Each ends differently, so they are three loops rather
# than one parameterised one, but they share the sensor, the lockout, the
# countdown and the game-over screen.
MODE_60, MODE_21, MODE_LEVELS = "60 seconds", "21", "Levels"
MODES = {
    # lower_is_better: "21" scores the time taken to sink 21, so a smaller
    # number wins. The other two score a count, where bigger wins. Getting this
    # backwards would quietly record the *worst* run as the highscore.
    # The on-panel abbreviation for each mode lives in STRINGS (BLURB_KEY),
    # because it is display text and has to follow the language.
    MODE_60:     {"lower_is_better": False, "unit": ""},
    MODE_21:     {"lower_is_better": True,  "unit": "s"},
    MODE_LEVELS: {"lower_is_better": False, "unit": ""},
}
ROUND_SECONDS = 60.0                    # MODE_60
TARGET_21 = 21                          # MODE_21
CAP_21 = 300.0                          # MODE_21 gives up rather than hanging
COUNTDOWN_FROM = 3                      # "3", "2", "1", then "GO!"
COUNTDOWN_STEP = 0.8                    # seconds per count
GAME_OVER_SECONDS = 12.0                # auto-return, so a cabinet never sticks
BEAM_WARNING_SECONDS = 2.5              # held before a round the sensor cannot score
LEVEL_FLASH = 1.0                       # "LEVEL 4" held between levels

# --- language ---
# Display text only. Nothing here is ever used as a dict key, a highscore key
# or a dispatch value -- see the MENUS comment for why that separation matters.
#
# The Norwegian column is not a literal translation everywhere: the panel is
# 128px wide and several honest translations do not fit. "GET READY" is "KLAR"
# rather than "GJOER DEG KLAR", and "GAME OVER" is "SLUTT" rather than
# "SPILLET ER SLUTT", because the shorter word survives at a readable size and
# the longer one only survives by shrinking to something nobody reads from a
# metre away. menu_font() and fit_font() catch what is left.
LANG_EN, LANG_NO = "en", "no"
STRINGS = {
    LANG_EN: {
        "play": "Play", "highscore": "Highscore", "settings": "Settings",
        "sleep": "Sleep", "test": "Test", "calibration": "Calibration",
        "language": "Language", "theme": "Theme", "back": "Back",
        "update": "Update", "update.title": "UPDATE",
        "update.busy": "...", "update.latest": "LATEST",
        "update.done": "DONE", "update.failed": "FAILED",
        "wifi": "Wifi", "wifi.title": "WIFI", "wifi.none": "NONE",
        "mode.60": "60 seconds", "mode.21": "21", "mode.levels": "Levels",
        "blurb.60": "60s", "blurb.21": "21", "blurb.levels": "Lvl",
        "theme.classic": "Classic", "theme.amber": "Amber",
        "theme.neon": "Neon",
        "get_ready": "GET READY", "go": "GO!", "cleared": "CLEARED",
        "game_over": "GAME OVER", "new_best": "NEW BEST!", "dnf": "DNF",
        "check_sensor": "CHECK SENSOR", "no_beam": "NO BEAM", "hits": "HITS",
        "level": "LEVEL {level}  {seconds}s",
    },
    LANG_NO: {
        "play": "Spill", "highscore": "Rekord", "settings": "Innstillinger",
        "sleep": "Dvale", "test": "Test", "calibration": "Kalibrering",
        "language": "Spr\u00e5k", "theme": "Tema", "back": "Tilbake",
        "update": "Oppdater", "update.title": "OPPDATER",
        "update.busy": "...", "update.latest": "NYESTE",
        "update.done": "FERDIG", "update.failed": "FEIL",
        "wifi": "Wifi", "wifi.title": "WIFI", "wifi.none": "INGEN",
        "mode.60": "60 sekunder", "mode.21": "21", "mode.levels": "Niv\u00e5er",
        "blurb.60": "60s", "blurb.21": "21", "blurb.levels": "Niv",
        "theme.classic": "Klassisk", "theme.amber": "Rav",
        "theme.neon": "Neon",
        "get_ready": "KLAR", "go": "KJ\u00d8R!", "cleared": "KLART",
        "game_over": "SLUTT", "new_best": "NY REKORD!", "dnf": "DNF",
        "check_sensor": "SJEKK SENSOR",
        # "INGEN STRAALE" is the literal translation and is 134px even at the
        # smallest of BIG_FONTS, with nothing below it to fall back to -- it
        # would clip on the panel. "UTEN LYS" is what the sensor fault
        # actually is (no light reaching it) and lands on the same font size
        # as the English "NO BEAM".
        "no_beam": "UTEN LYS",
        "hits": "TREFF",
        "level": "NIV\u00c5 {level}  {seconds}s",
    },
}
# Two parallel tables drift the moment someone adds a string to one of them,
# and the symptom is a KeyError on a screen nobody previewed. Caught at import
# instead, where it is a traceback on the next restart rather than mid-game.
assert STRINGS[LANG_EN].keys() == STRINGS[LANG_NO].keys(), (
    "language tables disagree: "
    f"{STRINGS[LANG_EN].keys() ^ STRINGS[LANG_NO].keys()}")

# Language names are shown in their own language, which is the convention
# every OS picker follows -- someone who has landed in the wrong language has
# to be able to find their way out of it.
LANG_NAMES = {LANG_EN: "English", LANG_NO: "Norsk"}
# The display label for a mode id. Modes are ids, so they need the same
# id -> words step every other menu entry gets.
MODE_KEY = {MODE_60: "mode.60", MODE_21: "mode.21", MODE_LEVELS: "mode.levels"}
BLURB_KEY = {MODE_60: "blurb.60", MODE_21: "blurb.21",
             MODE_LEVELS: "blurb.levels"}


def T(key, **fmt):
    """The current language's text for `key`, formatted with `fmt`.

    Falls back to English rather than raising: a missing translation should
    cost one English word on one screen, not take the cabinet down mid-round.
    """
    table = STRINGS.get(CONFIG["language"], STRINGS[LANG_EN])
    text = table.get(key) or STRINGS[LANG_EN].get(key, key)
    return text.format(**fmt) if fmt else text


# --- settings (language + theme, persisted next to the highscores) ---
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "settings.json")
CONFIG = {"language": LANG_EN, "theme": DEFAULT_THEME}


def load_config():
    """Read settings.json into CONFIG. Never raises, ever.

    Same bargain as load_highscores: a cabinet that will not boot because a
    settings file was hand-edited is worse than one that came up in English.
    Every bad value degrades to its default independently, so one junk key
    does not discard the other.
    """
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return
    except Exception as exc:                        # noqa: BLE001
        print(f"settings: {CONFIG_PATH} unreadable ({exc}); using defaults")
        return
    if not isinstance(data, dict):
        print(f"settings: {CONFIG_PATH} is not an object; using defaults")
        return
    if data.get("language") in STRINGS:
        CONFIG["language"] = data["language"]
    elif "language" in data:
        print(f"settings: unknown language {data['language']!r}; using English")
    if data.get("theme") in THEMES:
        CONFIG["theme"] = data["theme"]
    elif "theme" in data:
        print(f"settings: unknown theme {data['theme']!r}; using {DEFAULT_THEME}")


def save_config():
    """Write settings.json atomically -- see save_highscores for why."""
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(CONFIG, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_PATH)
    except Exception as exc:                        # noqa: BLE001
        print(f"settings: could not save ({exc})")


def set_language(code):
    """Switch language and remember it. Takes effect on the next frame."""
    if code not in STRINGS:
        print(f"settings: unknown language {code!r}; ignored")
        return
    CONFIG["language"] = code
    save_config()
    print(f"settings: language {code}")


def set_theme(name):
    """Switch palette and remember it. Takes effect on the next frame."""
    CONFIG["theme"] = apply_theme(name)
    save_config()
    print(f"settings: theme {CONFIG['theme']}")


def menu_label(item):
    """The words for a menu item id, in the current language."""
    if item in MODE_KEY:                            # a Play entry
        return T(MODE_KEY[item])
    if item.startswith("lang:"):
        return LANG_NAMES.get(item[5:], item[5:])
    if item.startswith("theme:"):
        return T("theme." + item[6:])
    return T(item)


def level_label(level, seconds_left):
    """The top line during a Levels round.

    A function rather than an inline f-string so the clipping test can check
    the real thing. A test that reimplements the format checks its own copy,
    and goes on passing after the real one grows a word.
    """
    return T("level", level=level, seconds=int(seconds_left + 0.5))


def level_spec(level):
    """(baskets needed, seconds allowed) for 1-based `level`.

    Targets climb by one a level while the clock drops two seconds, down to a
    15s floor -- past which only the target grows, so the ramp keeps steepening
    and every game eventually ends. Tune on real throws: these numbers are a
    guess at what is hard, made before anyone had thrown a ball at it.
    """
    return 2 + level, max(15.0, 36.0 - 2.0 * level)


# Next to menu.py, not /tmp: this is the one piece of state meant to outlive a
# reboot. The service runs with WorkingDirectory here and as the owning user,
# so it is writable without any extra permission.
HIGHSCORE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "highscores.json")


def load_highscores():
    """Best score per mode. Returns {} rather than raising, ever.

    A cabinet that will not boot because its scoreboard file is corrupt is a
    worse outcome than a cabinet that forgot the scores, so every failure here
    -- missing, unreadable, truncated, hand-edited into nonsense -- degrades to
    an empty table.
    """
    try:
        with open(HIGHSCORE_PATH) as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as exc:                        # noqa: BLE001
        print(f"highscores: {HIGHSCORE_PATH} unreadable ({exc}); starting empty")
        return {}
    if not isinstance(data, dict):
        print(f"highscores: {HIGHSCORE_PATH} is not an object; starting empty")
        return {}
    return {k: v for k, v in data.items()
            if k in MODES and isinstance(v, (int, float))}


def save_highscores(scores):
    """Write the table, atomically.

    Arcade cabinets get switched off at the wall mid-frame. A partial write to
    the real path would be the corrupt file load_highscores() has to tolerate;
    writing a temp file and renaming means the file is either the old table or
    the new one and never half of each.
    """
    tmp = HIGHSCORE_PATH + ".tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(scores, f, indent=2, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())        # rename is only atomic once it is on disk
        os.replace(tmp, HIGHSCORE_PATH)
    except Exception as exc:                        # noqa: BLE001
        print(f"highscores: could not save ({exc})")


def is_best(mode, score, scores):
    """True if `score` beats the stored best for `mode` (or there is none)."""
    previous = scores.get(mode)
    if previous is None:
        return True
    if MODES[mode]["lower_is_better"]:
        return score < previous
    return score > previous


def format_score(mode, score):
    """One short string for a score, for the panel."""
    if MODES[mode]["lower_is_better"]:               # a time
        return f"{score:.1f}{MODES[mode]['unit']}"
    return f"{int(score)}{MODES[mode]['unit']}"


def clock(seconds):
    """M:SS, clamped at zero -- a negative clock on the panel reads as a bug."""
    seconds = max(0, int(seconds + 0.5))
    return f"{seconds // 60}:{seconds % 60:02d}"


# --- input (PLAN.md §2) ---
# Three push buttons on the USB encoder. The stick that used to move the
# pointer was replaced by K2/K3 on 2026-11-29. No axis is read at all now:
# axes 2-4 are unconnected and emit ~125 noise events/sec, and every loop
# below filters on button events, which drains and drops them.
BUTTON_SELECT = 0                       # silkscreened K1
BUTTON_DOWN = 1                         # silkscreened K2
BUTTON_UP = 2                           # silkscreened K3
MOVE = {BUTTON_UP: -1, BUTTON_DOWN: 1}  # button -> pointer step
REPEAT_DELAY = 0.4                      # hold-to-scroll: first repeat
REPEAT_RATE = 0.15                      # hold-to-scroll: subsequent repeats
FRAME_DELAY = 0.03                      # ~33 fps, matches player_display.py
# Sleep draws nothing, so there is no frame to pace -- this paces the wake
# check instead. 0.1s is the slowest poll that still feels instant on the
# button (100ms is under the ~150ms an input starts to read as laggy) while
# costing a third of the wakeups the frame loop would spend showing black.
SLEEP_POLL = 0.1


def row_baseline(font):
    """Y offset that vertically centers this font's glyphs inside a row."""
    top, bottom = font.getbbox("Ayg")[1], font.getbbox("Ayg")[3]
    return (ROW_H - (bottom - top)) // 2 - top


BASELINE = row_baseline(FONT)


def pointer_center(font):
    """Y offset of a row's *optical* centre, measured from the row top.

    Not ROW_H // 2. row_baseline centers the ink box of "Ayg" -- deliberately
    including descenders -- inside the row, so every label is placed with room
    for a descender reserved beneath it. Labels that have none ("Test",
    "Calibration", "Back") therefore sit about 2px above the row's geometric
    middle, and a pointer centered on that middle reads as two pixels low.
    Measured on the 18px Bold face: the gap is 2.0-2.5px for descender-free
    labels and 0.5px for "Play" and "Highscore", which is why it looked like a
    pointer fault rather than a text one.

    Anchoring to a descender-free reference instead puts the pointer on the
    cap-to-baseline mass the eye actually centers on. One fixed height for
    every row, so the arrow does not hop as the selection scrolls past a
    label that happens to have a 'y' in it.
    """
    top, bottom = font.getbbox("AH")[1], font.getbbox("AH")[3]
    return row_baseline(font) + (top + bottom) // 2


POINTER_CY = pointer_center(FONT)


def rainbow_columns(phase, height, value=1.0, origin=0.0, span=None):
    """A horizontal hue ramp, `height` tall, rotated around the wheel by `phase`.

    The ramp covers RAINBOW_SPREAD turns of the wheel over `span` pixels
    starting at `origin`, so a caller can fit the full spectrum across just the
    width of its text. One hue per column rather than per character: across a
    9-character word at this size, per-character stepping reads as stripes.
    `value` dims the whole ramp, for a rainbow row that is not selected.
    """
    span = span or WIDTH
    column = np.zeros((1, WIDTH, 3), dtype=np.uint8)
    for x in range(WIDTH):
        hue = ((x - origin) / span * RAINBOW_SPREAD + phase) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 1.0, value)
        column[0, x] = (int(r * 255), int(g * 255), int(b * 255))
    return Image.fromarray(np.repeat(column, height, axis=0))


def paint_rainbow_text(img, text, font, x, y, phase, value=1.0, antialias=True):
    """Draw `text` at (x, y) filled with the scrolling rainbow.

    The glyphs become a mask and the gradient shows through them, so the colour
    follows the pixel's position on the panel rather than which letter it
    belongs to.
    """
    mask = Image.new("L", (WIDTH, HEIGHT), 0)
    mask_draw = ImageDraw.Draw(mask)
    # Antialiasing flatters the big 28px title, but in an 18px menu row it
    # turns half the strokes into partly-lit pixels, which the matrix renders
    # as mush. Worth re-judging on the new panel -- 18px has twice the stroke
    # to work with -- but flip it by measuring, not by assuming.
    mask_draw.fontmode = "L" if antialias else "1"
    mask_draw.text((x, y), text, font=font, fill=255)
    img.paste(rainbow_columns(phase, HEIGHT, value,
                              origin=x, span=font.getlength(text)),
              (0, 0), mask)


def draw_rainbow_text(img, text, font, phase):
    """Paint `text` centered on `img`, filled with the scrolling rainbow."""
    top, bottom = font.getbbox(text)[1], font.getbbox(text)[3]
    paint_rainbow_text(img, text, font,
                       (WIDTH - font.getlength(text)) / 2,
                       (HEIGHT - (bottom - top)) // 2 - top,
                       phase)


# Labels start at TEXT_X and the scroll arrows start at WIDTH - 8, so this is
# the room a row actually has, less a 2px gap so a full-width label does not
# touch an arrow. Norwegian is what made this a constant rather than a comment:
# "60 sekunder" is 105px in the Bold face and would have clipped silently.
MENU_BUDGET = WIDTH - 8 - TEXT_X - 2


def menu_font(items):
    """The largest face in which *every* label of `items` fits a row."""
    for font in LABEL_FONTS:
        if all(font.getlength(menu_label(i)) <= MENU_BUDGET for i in items):
            return font
    return LABEL_FONTS[-1]


def draw_menu(img, items, selected, top, phase=0.0):
    """Render the visible window of `items`. `top` is the first item shown."""
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
    # Hard on/off pixels. Antialiasing at this size renders as dim grey mush on
    # an LED matrix rather than as smoother type (PLAN.md §8).
    draw.fontmode = "1"

    rows = min(VISIBLE, len(items))
    pad_y = (HEIGHT - ROW_H * rows) // 2      # centers a short menu vertically
    # One face for the whole menu, not per row: "60 sekunder" needs the Narrow
    # face and "21" does not, and letting each row pick for itself puts two
    # different widths of the same alphabet in one list, which reads as a
    # rendering fault. The widest label decides for everyone.
    font = menu_font(items)
    baseline = row_baseline(font)
    pointer_cy = pointer_center(font)

    for row, index in enumerate(range(top, min(top + VISIBLE, len(items)))):
        y = pad_y + row * ROW_H
        is_selected = index == selected
        if is_selected:
            cy = y + pointer_cy
            draw.polygon([(2, cy - 6), (2, cy + 6), (11, cy)],
                         fill=THEME["pointer"])
        item = items[index]
        label = menu_label(item)
        if item in RAINBOW_LABELS:
            paint_rainbow_text(
                img, label, font, TEXT_X, y + baseline, phase,
                value=1.0 if is_selected else RAINBOW_IDLE_VALUE,
                antialias=False)
        else:
            draw.text((TEXT_X, y + baseline), label, font=font,
                      fill=THEME["selected"] if is_selected else THEME["idle"])

    # More items off-screen above/below: mark the edge so the list doesn't just
    # appear to end.
    # Anchored to WIDTH rather than written out as 60..63: the 64px version of
    # these had the panel width baked in, and that is exactly what silently
    # walked off the edge when the panel grew.
    if top > 0:
        draw.polygon([(WIDTH - 8, 6), (WIDTH - 1, 6), (WIDTH - 4, 0)],
                     fill=THEME["scroll"])
    if top + VISIBLE < len(items):
        draw.polygon([(WIDTH - 8, HEIGHT - 7), (WIDTH - 1, HEIGHT - 7),
                      (WIDTH - 4, HEIGHT - 1)], fill=THEME["scroll"])


# The gutter fit_font keeps at each edge, so nothing sits hard against the
# outermost column. A named constant because logic_test.py asserts against the
# same budget, and a copy of the number there would have gone stale with the
# panel.
FIT_MARGIN = 4


def fit_font(text, fonts=None):
    """Largest of `fonts` whose `text` fits the panel width.

    PLAN.md §8: long strings clip silently, and the game puts strings of
    unknown width up ("12/21", "0:47", a three-digit score). Falling back a
    size is visibly worse than the big font and invisibly better than losing
    the last character.
    """
    fonts = fonts or BIG_FONTS
    for font in fonts:
        if font.getlength(text) <= WIDTH - FIT_MARGIN:
            return font
    return fonts[-1]


def draw_big(img, label, value, label_fill=None, value_fill=None, bar=None,
             value_fonts=None):
    """A small centered label over one big centered value.

    Every in-game screen is this shape -- the Test screen's HITS, the round
    clock, the level progress, the final score -- so they share it and stay
    visually identical. `bar` is a 0..1 fraction drawn as a time strip along
    the bottom, or None for no strip.
    """
    # Resolved here, not in the signature: a default argument is evaluated
    # once at import and would pin whichever theme was live then.
    label_fill = THEME["idle"] if label_fill is None else label_fill
    value_fill = THEME["selected"] if value_fill is None else value_fill
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
    draw.fontmode = "1"                  # see draw_menu: no antialiasing
    label_font = fit_font(label, LABEL_FONTS)
    draw.text(((WIDTH - label_font.getlength(label)) / 2, TEST_LABEL_Y),
              label, font=label_font, fill=label_fill)

    font = fit_font(value, value_fonts)
    # Center the digits in whatever is left under the label, measured rather
    # than hardcoded so changing the font does not push them off the panel.
    # Measured on "0" so the block does not shuffle as the value changes: "1"
    # alone is no shorter, but a digit with no round overshoot is.
    top, bottom = font.getbbox("0")[1], font.getbbox("0")[3]
    below = TEST_LABEL_Y + ROW_H
    room = HEIGHT - below - (BAR_H + 1 if bar is not None else 0)
    y = below + (room - (bottom - top)) // 2 - top
    draw.text(((WIDTH - font.getlength(value)) / 2, y),
              value, font=font, fill=value_fill)

    if bar is not None:
        y0 = HEIGHT - BAR_H
        draw.rectangle((0, y0, WIDTH - 1, HEIGHT - 1), fill=THEME["scroll"])
        lit = int(round(max(0.0, min(1.0, bar)) * WIDTH))
        if lit:
            # Green while there is room, amber then red as it runs out, so the
            # clock reads from across a room without reading the digits.
            colour = (THEME["bar_ok"] if bar > 0.5 else
                      THEME["bar_warn"] if bar > 0.2 else THEME["bar_low"])
            draw.rectangle((0, y0, lit - 1, HEIGHT - 1), fill=colour)


def draw_test_screen(img, hits):
    """Label plus a big hit count, centered."""
    draw_big(img, T("hits"), str(hits))


@contextlib.contextmanager
def gpio_sensor():
    """Baskets off the sensor pin, as a queue of monotonic timestamps.

    Nothing latches the pulse on this route (PLAN.md §4), so polling the pin
    once a frame would drop the ~50ms break of a real ball. gpiozero registers
    an edge watch with lgpio and fires it on its own thread; the queue is what
    carries it back to the frame loop. Timestamp in the callback, not on the
    far side of the queue, or a slow frame smears the lockout timing.

    Yields None if the pin cannot be claimed. That is not fatal -- K4 is still
    a manual basket -- so the screen has to stay usable without it.
    """
    try:
        from gpiozero import Button
    except Exception as exc:                        # noqa: BLE001
        print(f"sensor: gpiozero unavailable ({exc}); K4 only")
        yield None
        return

    hits = queue.SimpleQueue()
    try:
        # pull_up=True is load-bearing here, not a formality: this E18 has no
        # pull-up of its own (PLAN.md §3), so the internal ~50k is the only
        # thing holding the line up. That is also why the edges are soft -- see
        # §4, and the 10k that fixes it.
        #
        # bounce_time stays None: the lockout below is the debounce, and it is
        # tuned from timings that a hardware debounce would have discarded.
        sensor = Button(SENSOR_PIN, pull_up=True, bounce_time=None)
    except Exception as exc:                        # noqa: BLE001
        print(f"sensor: GPIO{SENSOR_PIN} unavailable ({exc}); K4 only")
        yield None
        return

    # gpiozero's "pressed" is the line being LOW, which is the sensor seeing a
    # return. Which edge that makes a basket is the whole of SENSOR_BEAM_BREAK.
    #
    # The idle state is checked once, here, and carried on the Beam. It is the
    # only cheap way to know the sensor is actually pointed at something before
    # a round starts: an aimed-at-nothing sensor and a perfectly working one
    # both sit silent, and silence is indistinguishable from "nobody has scored
    # yet" once the game is running.
    idle_ok = beam_idle_ok(sensor.is_pressed)
    if SENSOR_BEAM_BREAK:
        sensor.when_released = lambda: hits.put(time.monotonic())
    else:
        sensor.when_pressed = lambda: hits.put(time.monotonic())
    if not idle_ok:
        print(f"sensor: WARNING GPIO{SENSOR_PIN} is {beam_idle_reason()}.")
    # Grab these before close(), which sets sensor.pin to None.
    pin = sensor.pin
    try:
        yield Beam(hits, idle_ok)
    finally:
        sensor.close()
        # close() does NOT release the line. gpiozero's lgpio pin says so in
        # as many words -- "Closing is really just resetting the function of
        # the pin; we let the factory close deal with actually freeing stuff"
        # -- and re-claims it as an input instead. The claim therefore survives
        # for the life of the process, and every other process sees
        # "GPIO busy" until menu.py exits. That makes hardware_test scripts
        # unrunnable alongside the service for no reason, so free it properly.
        #
        # Private attributes, hence best-effort: a gpiozero that rearranges
        # them should cost a stale claim, not a crashed Test screen.
        try:
            import lgpio
            lgpio.gpio_free(pin.factory._handle, pin._number)
        except Exception as exc:                    # noqa: BLE001
            print(f"sensor: could not release GPIO{SENSOR_PIN} ({exc}); "
                  "it stays claimed until this process exits")


def beam_idle_ok(line_is_low, beam_break=None):
    """Is a line resting at `line_is_low` the correct state for the mounting?

    Beam-break watches a reflector and so rests LOW (seeing a return); diffuse
    watches open air and rests HIGH. One line, but it is the difference between
    a sensor that will score and one that will sit silent all game, so it is a
    function with a test rather than an expression inside the claim path -- a
    mock pin cannot be made to present an arbitrary level at claim time, which
    makes the claim path itself awkward to test directly.
    """
    bb = SENSOR_BEAM_BREAK if beam_break is None else beam_break
    return bool(line_is_low) if bb else not line_is_low


def beam_idle_reason(beam_break=None):
    """Why a wrong idle state is wrong, in words, for the log."""
    bb = SENSOR_BEAM_BREAK if beam_break is None else beam_break
    if bb:
        return ("high with the hoop clear, so the beam is not landing on its "
                "reflector. Aim it, or wind the range pot up")
    return ("already low. Check the sensor's LED -- dark means no power, not a "
            "stuck beam")


class Beam:
    """The sensor's detection queue, plus what its idle state looked like.

    A bare queue cannot answer "is this sensor actually pointed at anything",
    and that question has now cost two debugging sessions: a misaimed sensor
    produces no events, which on a scoreboard is identical to nobody having
    scored. Carrying the verdict means the game can say so on the panel.
    """

    def __init__(self, hits, idle_ok):
        self.hits = hits
        self.idle_ok = idle_ok


def drain_baskets(beam):
    """Yield queued detection timestamps, bounded.

    Bounded, not `while True`: an unbounded drain is fine while the sensor is
    well behaved and becomes a livelock the moment it is not. A line
    oscillating faster than the loop can empty it would never let the frame
    render, and the panel would freeze on a stale score with no error anywhere
    -- which, on a sensor that has already been seen free-running at 94 edges
    per basket (PLAN.md §4), is not hypothetical. The cap is far above a real
    burst, so reaching it means something is wrong and it says so.
    """
    if beam is None:
        return
    for _ in range(DRAIN_LIMIT):
        try:
            yield beam.hits.get_nowait()
        except queue.Empty:
            return
    print(f"  WARNING drained {DRAIN_LIMIT} detections in one frame and there "
          "are more waiting -- the line is oscillating, not being broken. "
          "See PLAN.md §4.")


def poll_buttons(pygame):
    """Drain pygame once. Returns (abort, manual_baskets).

    Buttons only, so PLAN.md §2's noise axes are drained and dropped here. K4
    is a manual basket and is deliberately indistinguishable from a real one by
    the time it reaches the counter -- which is what keeps the game playable
    and tunable with no beam, or with the beam misbehaving.
    """
    abort = False
    manual = 0
    for event in pygame.event.get():
        if event.type != pygame.JOYBUTTONDOWN:
            continue
        if event.button == BUTTON_SELECT:
            abort = True
        elif event.button == SENSOR_BUTTON:
            manual += 1
    return abort, manual


class BasketCounter:
    """One counter with SENSOR_LOCKOUT applied, and no I/O of its own.

    Pulled out of test_screen so it can be tested without a panel, an encoder
    or a sensor -- `hardware_test/logic_test.py` drives it directly, and the
    lockout is the one number here that gets tuned by hand and so is the one
    most worth a regression test. PLAN.md §5 wants this shape in input.py.
    """

    def __init__(self, lockout=None, lockout_max=None):
        self.lockout = SENSOR_LOCKOUT if lockout is None else lockout
        # Never shorter than the lockout itself, so winding SENSOR_LOCKOUT up
        # past the cap cannot quietly shorten the window.
        self.lockout_max = max(
            self.lockout,
            SENSOR_LOCKOUT_MAX if lockout_max is None else lockout_max)
        self.hits = 0                   # scored, i.e. after the lockout
        self.raw = 0                    # every detection, including swallowed
        self.last = None                # monotonic time of the last scored hit
        self.seen = None                # ... of the last detection, scored or not

    def count(self, at):
        """Offer one detection at monotonic time `at`.

        Returns True if it scored. A False means the lockout swallowed it --
        the ball, the net and a bounce back up are one basket, not three.

        A swallowed detection restarts the quiet period (see SENSOR_LOCKOUT),
        up to SENSOR_LOCKOUT_MAX after the basket it belongs to.
        """
        self.raw += 1
        if (self.last is not None
                and at - self.seen < self.lockout
                and at - self.last < self.lockout_max):
            self.seen = at
            return False
        self.last = self.seen = at
        self.hits += 1
        return True

    def since_last(self, at):
        """Seconds between `at` and the last scored hit, or None if first."""
        return None if self.last is None else at - self.last


def test_screen(img, framebuffer, matrix, pygame):
    """Count sensor hits live until K1 is pressed (milestone 3).

    The panel shows the count *with* SENSOR_LOCKOUT applied, because that is
    what the game will score. The raw number of detections is tracked alongside
    and both are printed on exit: if they diverge, the lockout is doing real
    work and the gap is the evidence for tuning it.

    Two sources feed one counter here: the sensor on GPIO0, and K4 on the
    encoder as a manual stand-in. They are deliberately indistinguishable past
    the lockout -- that merge is the thing PLAN.md §5 wants in input.py.
    """
    counter = BasketCounter()
    swallowed = [0]                     # chatter since the last scored hit

    def count(at):
        """One detection at time `at`. Returns nothing; prints its verdict.

        Swallowed detections are counted, not printed. Measured 2026-09-20,
        one hand pass produces ~20 edges in a burst about a millisecond wide
        (349 swallowed against 17 scored), and printing each one put hundreds
        of journald writes inside a single frame. The count is the useful part
        and it rides along on the next hit.
        """
        if counter.count(at):
            extra = f"  (+{swallowed[0]} chatter)" if swallowed[0] else ""
            print(f"  hit {counter.hits}{extra}")
            swallowed[0] = 0
        else:
            swallowed[0] += 1

    print(f"test: GPIO{SENSOR_PIN}, "
          f"{'beam-break' if SENSOR_BEAM_BREAK else 'diffuse'} -- "
          "K4 is a manual basket, K1 exits")

    with gpio_sensor() as beam:
        while True:
            now = time.monotonic()
            # The queued timestamp, not `now`: the callback fired when the
            # beam actually broke, possibly frames ago.
            for at in drain_baskets(beam):
                count(at)

            for event in pygame.event.get():
                # Buttons only, so the noise axes of PLAN.md §2 are drained
                # and dropped here.
                if event.type != pygame.JOYBUTTONDOWN:
                    continue
                if event.button == BUTTON_SELECT:
                    print(f"test: {counter.hits} counted, "
                          f"{counter.raw} raw detections")
                    return
                if event.button == SENSOR_BUTTON:
                    count(now)

            draw_test_screen(img, counter.hits)
            framebuffer[:] = np.asarray(img)
            matrix.show()
            time.sleep(FRAME_DELAY)


def show(img, framebuffer, matrix):
    """Push `img` to the panel and pace the frame."""
    framebuffer[:] = np.asarray(img)
    matrix.show()
    time.sleep(FRAME_DELAY)


def beam_warning_screen(img, framebuffer, matrix, pygame):
    """Say on the PANEL that the sensor is not going to score anything.

    The log already said it, and the log is not where anyone is looking while
    standing at a hoop with a ball. Three games were played to a score of zero
    before anybody read a journal. Held briefly rather than blocking: K4 still
    works, so a round with no beam is playable, just manual.
    """
    until = time.monotonic() + BEAM_WARNING_SECONDS
    while time.monotonic() < until:
        abort, _ = poll_buttons(pygame)
        if abort:
            return False
        # Flashing, because a static warning on an LED panel reads as decor.
        on = int((time.monotonic() * 2)) % 2
        draw_big(img, T("check_sensor"), T("no_beam"),
                 label_fill=THEME["idle"],
                 value_fill=THEME["bar_low"] if on else THEME["warn_dim"])
        show(img, framebuffer, matrix)
    return True


def countdown_screen(img, framebuffer, matrix, pygame, beam):
    """3, 2, 1, GO. Returns False if K1 aborted it.

    Detections during the countdown are drained and thrown away. A ball still
    rolling through from the last game, or a hand steadying the hoop, must not
    land on the new scoreboard -- and because the sensor is already claimed by
    now, those events are queued and would otherwise arrive on frame one.
    """
    for n in range(COUNTDOWN_FROM, 0, -1):
        until = time.monotonic() + COUNTDOWN_STEP
        while time.monotonic() < until:
            abort, _ = poll_buttons(pygame)
            if abort:
                return False
            for _ in drain_baskets(beam):
                pass
            draw_big(img, T("get_ready"), str(n), value_fill=THEME["pointer"])
            show(img, framebuffer, matrix)

    until = time.monotonic() + COUNTDOWN_STEP
    while time.monotonic() < until:
        for _ in drain_baskets(beam):
            pass
        poll_buttons(pygame)
        draw_big(img, "", T("go"), value_fill=THEME["bar_ok"])
        show(img, framebuffer, matrix)
    return True


def play_round(mode, beam, img, framebuffer, matrix, pygame):
    """Run one round. Returns a result dict, or None if K1 aborted it.

    One loop with three end conditions rather than three loops, because
    everything before the end condition -- draining the sensor, applying the
    lockout, counting K4, drawing -- is identical and worth having in one
    place. `score` is what goes in the highscore table and its meaning is
    per-mode: baskets for MODE_60, seconds for MODE_21, completed levels for
    MODE_LEVELS. None means the round did not produce a score at all.
    """
    counter = BasketCounter()
    chatter = 0
    start = time.monotonic()

    level = 1
    level_base = 0                      # counter.hits when this level began
    level_start = start
    target, allowed = level_spec(level)
    flash_until = 0.0                   # holding "LEVEL n" between levels

    def finish(score):
        return {"score": score, "hits": counter.hits, "raw": counter.raw,
                "chatter": chatter, "elapsed": time.monotonic() - start,
                "level": level}

    while True:
        now = time.monotonic()
        abort, manual = poll_buttons(pygame)
        if abort:
            print(f"play: {mode} aborted after {now - start:.0f}s, "
                  f"{counter.hits} scored")
            return None

        flashing = now < flash_until
        for at in drain_baskets(beam):
            if flashing:
                continue                # between levels; not this level's ball
            if not counter.count(at):
                chatter += 1
        if not flashing:
            for _ in range(manual):
                counter.count(now)

        if mode == MODE_60:
            left = ROUND_SECONDS - (now - start)
            if left <= 0:
                return finish(counter.hits)
            label, value = clock(left), str(counter.hits)
            bar, ramp = left / ROUND_SECONDS, True

        elif mode == MODE_21:
            elapsed = now - start
            if counter.hits >= TARGET_21:
                return finish(elapsed)
            if elapsed >= CAP_21:
                # No score: a run that never reached 21 has no time to record,
                # and recording the cap would look like a real (and unbeatable
                # -- lower is better) result.
                return finish(None)
            label = clock(elapsed)
            value = f"{counter.hits}/{TARGET_21}"
            # Progress, not time: the 5-minute cap barely moves and tells the
            # player nothing, whereas how close 21 is, is the whole game.
            bar, ramp = counter.hits / TARGET_21, False

        else:                                       # MODE_LEVELS
            if flashing:
                draw_big(img, T("cleared"), f"L{level}",
                         value_fill=THEME["bar_ok"])
                show(img, framebuffer, matrix)
                continue
            if flash_until and level_start < flash_until:
                level_start = now       # the new level's clock starts here
            got = counter.hits - level_base
            left = allowed - (now - level_start)
            if got >= target:
                level += 1
                # Rebase on the running total, so baskets sunk over the target
                # do NOT bank towards the next level. Each level is its own
                # count from zero. Banking would let one hot streak auto-clear
                # several levels with no play in them, which is both a worse
                # game and a way to post a score nobody can see happen.
                level_base = counter.hits
                target, allowed = level_spec(level)
                flash_until = now + LEVEL_FLASH
                print(f"play: level {level - 1} cleared, next is "
                      f"{target} in {allowed:.0f}s")
                continue
            if left <= 0:
                return finish(level - 1)            # completed levels
            label = level_label(level, left)
            value = f"{got}/{target}"
            bar, ramp = left / allowed, True

        draw_big(img, label, value, bar=bar if ramp else None)
        if not ramp:
            _draw_progress(img, bar)
        show(img, framebuffer, matrix)


def _draw_progress(img, fraction):
    """A steady-colour strip, for progress rather than time remaining.

    draw_big's own bar ramps green->amber->red as a clock runs down. Reusing
    that for progress would start every MODE_21 game in alarm red and end it
    in calm green, which is exactly backwards.
    """
    draw = ImageDraw.Draw(img)
    y0 = HEIGHT - BAR_H
    draw.rectangle((0, y0, WIDTH - 1, HEIGHT - 1), fill=THEME["scroll"])
    lit = int(round(max(0.0, min(1.0, fraction)) * WIDTH))
    if lit:
        draw.rectangle((0, y0, lit - 1, HEIGHT - 1), fill=THEME["pointer"])


def game_over_screen(mode, result, best, img, framebuffer, matrix, pygame):
    """Final score until a button, or GAME_OVER_SECONDS.

    The timeout matters more than it looks: without it a cabinet left alone
    sits on a game-over screen forever and reads as crashed.
    """
    score = result["score"]
    value = T("dnf") if score is None else format_score(mode, score)
    until = time.monotonic() + GAME_OVER_SECONDS
    start = time.monotonic()

    print(f"play: {mode} over -- {value}"
          f" ({result['hits']} baskets, {result['raw']} raw,"
          f" {result['chatter']} chatter, {result['elapsed']:.0f}s)"
          f"{'  NEW BEST' if best else ''}")

    while time.monotonic() < until:
        for event in pygame.event.get():
            if event.type == pygame.JOYBUTTONDOWN:
                return
        phase = (time.monotonic() - start) * RAINBOW_SPEED
        if best:
            # Alternate rather than pick one: "NEW BEST" alone loses the fact
            # that the round ended, and "GAME OVER" alone buries the reason to
            # be pleased.
            label = T("new_best") if int(phase * 4) % 2 else T("game_over")
            draw_big(img, label, value, label_fill=THEME["pointer"],
                     value_fill=THEME["selected"])
            paint_rainbow_text(img, value, fit_font(value),
                               (WIDTH - fit_font(value).getlength(value)) / 2,
                               _big_value_y(value), phase)
        else:
            draw_big(img, T("game_over"), value)
        show(img, framebuffer, matrix)


def _big_value_y(value):
    """The y draw_big() puts its value at, so an overlay can match it."""
    font = fit_font(value)
    top, bottom = font.getbbox("0")[1], font.getbbox("0")[3]
    below = TEST_LABEL_Y + ROW_H
    return below + (HEIGHT - below - (bottom - top)) // 2 - top


def play_screen(mode, img, framebuffer, matrix, pygame):
    """One whole game: countdown, round, score, game over.

    The sensor is claimed once for the countdown and the round together, so a
    basket cannot slip through the gap between them, and released before the
    game-over screen -- which needs no sensor and would otherwise hold GPIO0
    for another twelve seconds (PLAN.md §8).
    """
    print(f"play: {mode} starting")
    with gpio_sensor() as beam:
        if beam is None or not beam.idle_ok:
            # Not fatal, so not a refusal to start -- K4 still scores and the
            # round is still playable. But it must not start silently, which
            # is what left three games at zero with no clue why.
            print("play: sensor will not score -- "
                  + ("pin unavailable" if beam is None else "beam not landing")
                  + "; K4 is the only way to score")
            if not beam_warning_screen(img, framebuffer, matrix, pygame):
                print(f"play: {mode} aborted at the beam warning")
                return
        if not countdown_screen(img, framebuffer, matrix, pygame, beam):
            print(f"play: {mode} aborted during countdown")
            return
        result = play_round(mode, beam, img, framebuffer, matrix, pygame)
    if result is None:
        return

    scores = load_highscores()
    best = result["score"] is not None and is_best(mode, result["score"], scores)
    if best:
        scores[mode] = result["score"]
        save_highscores(scores)
    game_over_screen(mode, result, best, img, framebuffer, matrix, pygame)


def scroll_window(selected, top, count):
    """Keep `selected` inside the visible window."""
    return min(max(top, selected - VISIBLE + 1), selected, max(count - VISIBLE, 0))


# Two processes driving the panel at once does not fail — both keep blitting and
# the result is a dim flicker, which looks like a wiring or brightness fault
# rather than a second process. Worth guarding now: come milestone 5 a systemd
# unit will be holding the panel whenever someone runs this by hand.
# A fixed path, not $XDG_RUNTIME_DIR: the systemd unit has no login session, so
# it would fall back to /tmp while a by-hand run over SSH used /run/user/1000 --
# two different files, and the guard below would never fire in the one case it
# exists for. The unit leaves PrivateTmp off so this really is one shared file.
LOCK_PATH = "/tmp/arcade-hoop-matrix.lock"


def acquire_panel(path=LOCK_PATH):
    """Fail fast if another process already drives the matrix.

    The returned handle must stay referenced for as long as the panel is in
    use — closing it releases the lock.
    """
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit(
            f"another arcade-hoop process already has the panel ({path}).\n"
            "Two processes driving it makes the display flicker and go dim.\n"
            "Stop the other one first. Usually it is the boot service:\n"
            "  sudo systemctl stop arcade-hoop\n"
            "otherwise:  pkill -f arcade-hoop/menu.py")
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


def open_matrix(framebuffer):
    import adafruit_blinka_raspberry_pi5_piomatter as piomatter
    from adafruit_blinka_raspberry_pi5_piomatter.pixelmappers import (
        simple_multilane_mapper,
    )

    pixelmap = simple_multilane_mapper(WIDTH, HEIGHT, N_ADDR_LINES, N_LANES)
    # n_planes and n_temporal_planes are unchanged from the 64x32 panel, but
    # they are no longer free: the 128x64 panel is 4x the pixels, so the PIO
    # shifts 4x the bits per frame and the refresh rate falls by about that
    # much. If the panel still shimmers after the geometry fix -- evenly, over
    # the whole surface, rather than as two halves -- this is the knob, not the
    # geometry. Drop n_temporal_planes first (4 -> 2 -> 0), then n_planes
    # (10 -> 8). Both trade colour depth for refresh, and dithering noise is
    # more visible than a missing bit of red.
    geometry = piomatter.Geometry(width=WIDTH, height=HEIGHT,
                                  n_addr_lines=N_ADDR_LINES, n_planes=10,
                                  n_temporal_planes=4, map=pixelmap,
                                  n_lanes=N_LANES)
    # Active3*BGR*, not Active3: this panel has its R and B channels swapped.
    # Verified 2026-09-17 on the real panel with hardware_test/color_test.py --
    # under plain Active3 the R|G|B|W bars came back B|G|R|W. Fixing it here
    # rather than swapping channels in the drawing code keeps every caller and
    # the --preview PNGs in ordinary RGB.
    return piomatter.PioMatter(colorspace=piomatter.Colorspace.RGB888Packed,
                               pinout=piomatter.Pinout.Active3BGR,
                               framebuffer=framebuffer,
                               geometry=geometry)


def highscore_screen(img, draw, framebuffer, matrix, pygame):
    """The best score per mode, until a button is pressed.

    One row per mode, which is what the panel holds at ROW_H with a row to
    spare. No title: the menu entry that got here said "Highscore" and there
    is no room to say it twice. The values animate through the rainbow so the screen is
    alive, which is what the placeholder this replaced was for.
    """
    scores = load_highscores()
    start = time.monotonic()
    while True:
        for event in pygame.event.get():
            # Anything on the noise axes is drained here and ignored.
            if event.type == pygame.JOYBUTTONDOWN:
                return
        phase = (time.monotonic() - start) * RAINBOW_SPEED
        draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
        draw.fontmode = "1"
        for row, mode in enumerate(MODES):
            y = row * ROW_H + 2
            draw.text((2, y), T(BLURB_KEY[mode]), font=FONT, fill=THEME["idle"])
            score = scores.get(mode)
            text = "--" if score is None else format_score(mode, score)
            x = WIDTH - 2 - FONT.getlength(text)
            if score is None:
                draw.text((x, y), text, font=FONT, fill=THEME["scroll"])
            else:
                paint_rainbow_text(img, text, FONT, x, y, phase)
        show(img, framebuffer, matrix)


def draw_calibration(img):
    """Fill the whole panel with one static turn of the colour wheel.

    Every column is a different hue at full saturation and value, so all of
    the panel's colours are on screen at once and can be checked against each
    other -- which is what makes it worth having after the Active3BGR fix
    (see open_matrix): a channel swap or a dead colour shows up here as the
    ramp running the wrong way or a missing band, with nothing else on the
    panel to explain it away.

    Static by design. The title rainbow animates to look alive, but a
    calibration target that moves cannot be compared against anything.

    span is scaled by RAINBOW_SPREAD so exactly one full turn lands across the
    panel whatever that constant is set to: rainbow_columns multiplies the
    two, and here the wheel has to close at the right edge or the ramp is no
    longer a reference.
    """
    img.paste(rainbow_columns(0.0, HEIGHT, span=WIDTH * RAINBOW_SPREAD), (0, 0))


def calibration_screen(img, framebuffer, matrix, pygame):
    """Hold the static rainbow until a button is pressed.

    Drawn and pushed once rather than per frame: piomatter keeps refreshing
    the panel from what it was last shown, so re-blitting an image that never
    changes would only burn CPU next to the running game loop.
    """
    print("calibration: static rainbow -- any button exits")
    draw_calibration(img)
    show(img, framebuffer, matrix)
    while True:
        for event in pygame.event.get():
            # Buttons only; the noise axes of PLAN.md §2 drain and drop here.
            if event.type == pygame.JOYBUTTONDOWN:
                return
        time.sleep(FRAME_DELAY)


def sleep_screen(img, framebuffer, matrix, pygame):
    """Blank the panel and hold it dark until a button wakes it.

    Black *is* off for this panel: piomatter exposes no power or brightness
    control (PioMatter has only .fps and .show), so an unlit framebuffer is the
    whole of what "screen off" can mean here. The PIO keeps refreshing from it,
    which is why one show() is enough to stay dark.

    The event queue is cleared on the way in. Without that, a second press
    landing while the menu was still dispatching the first would be sitting in
    the queue already and wake the panel in the same breath as blanking it,
    which reads as the option not working at all.
    """
    print("sleep: panel off -- any button wakes")
    pygame.event.clear()
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, WIDTH, HEIGHT), fill=(0, 0, 0))
    show(img, framebuffer, matrix)
    while True:
        for event in pygame.event.get():
            # Buttons only: the noise axes of PLAN.md §2 must not wake the
            # panel, or a knocked cabinet un-sleeps it on its own.
            if event.type == pygame.JOYBUTTONDOWN:
                print("sleep: woken")
                return
        time.sleep(SLEEP_POLL)


def preview(path, scale, selected, screen):
    img = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    if screen == "highscore":
        draw_rainbow_text(img, T("highscore"), HIGHSCORE_FONT, 0.0)
        note = f"'{T('highscore')}' rainbow, phase 0"
    elif screen == "calibration":
        draw_calibration(img)
        note = "calibration: static rainbow"
    elif screen == "wifi":
        ssid = wifi_ssid()
        draw_wifi(img, ssid)
        note = f"wifi: {ssid or 'not connected'}"
    elif screen == "test":
        # --selected doubles as the hit count here, to check digit widths.
        draw_test_screen(img, selected)
        note = f"test screen, {selected} hits"
    else:
        items = MENUS[screen]
        selected %= len(items)
        top = scroll_window(selected, 0, len(items))
        draw_menu(img, items, selected, top)
        note = (f"{screen}: selected={selected} '{menu_label(items[selected])}'"
                f" [{items[selected]}], window from {top}")
    img.resize((WIDTH * scale, HEIGHT * scale), Image.NEAREST).save(path)
    print(f"wrote {path} ({note})")



# --- self-update (Settings > Update) ---
REPO_DIR = os.path.dirname(os.path.abspath(__file__))
UPDATE_BRANCH = "main"
UPDATE_TIMEOUT = 60.0                   # seconds; a dead network must not hang the cabinet
UPDATE_RESULT_SECONDS = 8.0             # auto-return, same reasoning as GAME_OVER_SECONDS
UPDATE_DONE_SECONDS = 2.0               # "DONE" held before the restart


class RestartRequested(Exception):
    """Raised out of run() after a successful update so main() can re-exec.

    Raised rather than exec'd in place so run()'s finally blanks the panel and
    releases the panel lock first -- the new process takes that lock at once.
    """


def _git(*args):
    """Run git in the repo. Never prompts: no terminal is attached under systemd."""
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    return subprocess.run(["git", "-C", REPO_DIR, *args], env=env,
                          capture_output=True, text=True,
                          timeout=UPDATE_TIMEOUT)


def pull_latest():
    """Fast-forward the checkout to origin/main. Returns "latest", "done" or "failed".

    --ff-only so local edits on the Pi are never merged or overwritten: a
    diverged checkout reports FAILED and is left for someone at a keyboard.
    The new menu.py is compiled before it is kept; if it does not even parse,
    the pull is rolled back, because a restart into a SyntaxError would loop
    under Restart=always with no menu left to update from.
    """
    try:
        before = _git("rev-parse", "HEAD").stdout.strip()
        pull = _git("pull", "--ff-only", "origin", UPDATE_BRANCH)
        print(f"update: git pull exit {pull.returncode}\n"
              f"{pull.stdout.strip()}\n{pull.stderr.strip()}".rstrip())
        if pull.returncode != 0:
            return "failed"
        after = _git("rev-parse", "HEAD").stdout.strip()
        if after == before:
            return "latest"
        check = subprocess.run(
            [sys.executable, "-m", "py_compile",
             os.path.join(REPO_DIR, "menu.py")],
            capture_output=True, text=True, timeout=UPDATE_TIMEOUT)
        if check.returncode != 0:
            print(f"update: new menu.py does not compile, rolling back to "
                  f"{before[:7]}\n{check.stderr.strip()}")
            _git("reset", "--hard", before)
            return "failed"
        print(f"update: {before[:7]} -> {after[:7]}")
        return "done"
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"update: {exc}")
        return "failed"


def update_screen(img, framebuffer, matrix, pygame):
    """Pull the latest code and report it. Raises RestartRequested if it changed."""
    print("update: pulling origin/" + UPDATE_BRANCH)
    draw_big(img, T("update.title"), T("update.busy"))
    show(img, framebuffer, matrix)
    result = pull_latest()
    draw_big(img, T("update.title"), T("update." + result),
             value_fill=THEME["bar_low"] if result == "failed" else None)
    show(img, framebuffer, matrix)
    # Presses made while git was running belong to nobody.
    pygame.event.clear()
    if result == "done":
        time.sleep(UPDATE_DONE_SECONDS)
        raise RestartRequested
    until = time.monotonic() + UPDATE_RESULT_SECONDS
    while time.monotonic() < until:
        for event in pygame.event.get():
            if event.type == pygame.JOYBUTTONDOWN:
                return
        time.sleep(FRAME_DELAY)


# --- wifi (Settings > Wifi) ---
WIFI_TIMEOUT = 5.0                      # seconds per lookup command
WIFI_SECONDS = 8.0                      # auto-return, as UPDATE_RESULT_SECONDS
# A network name can be 32 characters, far past what BIG_FONTS holds, so this
# screen may step down further than a score ever needs to. Whatever still does
# not fit at the smallest size is cut short by wifi_text().
WIFI_FONTS = BIG_FONTS + [
    ImageFont.truetype(FONT_DIR + "LiberationSansNarrow-Bold.ttf", size)
    for size in (18, 14, 11)]


def _nmcli_active_ssid(out):
    """The SSID from `nmcli -t -f ACTIVE,SSID device wifi`, or ""."""
    for line in out.splitlines():
        if line.startswith("yes:"):
            # Terse mode escapes ':' and '\' inside values.
            return line[4:].replace("\\:", ":").replace("\\\\", "\\")
    return ""


def wifi_ssid():
    """Name of the wifi network the Pi is connected to, or None.

    iwgetid first because it is instant; nmcli as the fallback because current
    Raspberry Pi OS ships NetworkManager but not always wireless-tools.
    """
    env = dict(os.environ, LC_ALL="C")   # nmcli's "yes" is translated otherwise
    for cmd, parse in (
            (["iwgetid", "-r"], str.strip),
            (["nmcli", "-t", "-f", "ACTIVE,SSID", "device", "wifi"],
             _nmcli_active_ssid)):
        try:
            done = subprocess.run(cmd, env=env, capture_output=True, text=True,
                                  timeout=WIFI_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"wifi: {cmd[0]}: {exc}")
            continue
        ssid = parse(done.stdout)
        if ssid:
            return ssid
    return None


def wifi_text(ssid):
    """`ssid` as it goes on the panel: cut with ".." if no font holds it."""
    small = WIFI_FONTS[-1]
    if small.getlength(ssid) <= WIDTH - FIT_MARGIN:
        return ssid
    while ssid and small.getlength(ssid + "..") > WIDTH - FIT_MARGIN:
        ssid = ssid[:-1]
    return ssid + ".."


def draw_wifi(img, ssid):
    if ssid:
        draw_big(img, T("wifi.title"), wifi_text(ssid), value_fonts=WIFI_FONTS)
    else:
        draw_big(img, T("wifi.title"), T("wifi.none"),
                 value_fill=THEME["bar_low"])


def wifi_screen(img, framebuffer, matrix, pygame):
    """Show which wifi network the Pi is on, until a button or WIFI_SECONDS."""
    ssid = wifi_ssid()
    print(f"wifi: {ssid or 'not connected'}")
    draw_wifi(img, ssid)
    show(img, framebuffer, matrix)
    pygame.event.clear()                 # presses made during the lookup
    until = time.monotonic() + WIFI_SECONDS
    while time.monotonic() < until:
        for event in pygame.event.get():
            if event.type == pygame.JOYBUTTONDOWN:
                return
        time.sleep(FRAME_DELAY)


def _terminate(signum, frame):
    """Unwind SIGTERM through the same path as Ctrl-C.

    systemd stops and restarts the service with SIGTERM, whose default action
    kills the process outright and so skips the panel teardown in `run`.
    """
    raise KeyboardInterrupt


def run():
    # Must be set before pygame is imported, or SDL tries to open a display and
    # fails under systemd at boot (PLAN.md §5).
    os.environ["SDL_VIDEODRIVER"] = "dummy"
    import pygame

    pygame.init()
    pygame.joystick.init()
    if pygame.joystick.get_count() == 0:
        raise SystemExit("no joystick found — is the encoder plugged in?")
    js = pygame.joystick.Joystick(0)
    js.init()
    print(f"using {js.get_name()}: "
          f"{js.get_numaxes()} axes, {js.get_numbuttons()} buttons")

    load_config()
    apply_theme(CONFIG["theme"])
    print(f"settings: language {CONFIG['language']}, theme {CONFIG['theme']}")

    panel_lock = acquire_panel()             # must outlive the matrix
    img = Image.new("RGB", (WIDTH, HEIGHT), (0, 0, 0))
    draw = ImageDraw.Draw(img)
    framebuffer = np.asarray(img) + 0        # mutable copy
    matrix = open_matrix(framebuffer)

    current = MAIN
    cursor = {name: 0 for name in MENUS}     # remembered per menu
    top = 0
    held = 0                                 # -1 up, 0 released, +1 down
    next_repeat = 0.0
    start = time.monotonic()
    signal.signal(signal.SIGTERM, _terminate)
    print("K3 up, K2 down, K1 to select, Ctrl-C to exit")

    try:
        while True:
            now = time.monotonic()
            items = MENUS[current]

            # Drain the queue every frame. Only the buttons are read; the
            # noise axes are dropped here.
            for event in pygame.event.get():
                if event.type == pygame.JOYBUTTONUP:
                    # Releasing the button that is repeating stops the repeat.
                    # Releasing the other one (both were down) does not.
                    if MOVE.get(event.button) == held:
                        held = 0
                elif event.type == pygame.JOYBUTTONDOWN:
                    if event.button in MOVE:
                        # Move once on the press, then repeat while held. The
                        # latest press wins if both are down.
                        held = MOVE[event.button]
                        cursor[current] = (cursor[current] + held) % len(items)
                        next_repeat = now + REPEAT_DELAY
                        continue
                    if event.button != BUTTON_SELECT:
                        print(f"button {event.button} (K{event.button + 1})")
                        continue

                    # An id, never the words on screen: see the MENUS
                    # comment. The log prints the id too, so a journal from a
                    # cabinet running in Norsk is still readable.
                    item = items[cursor[current]]
                    print(f"selected: {item}")

                    # Navigation. "back" asks PARENT rather than assuming
                    # MAIN, or Back inside Settings > Language would skip two
                    # levels at once.
                    if item == "play":
                        current, top = PLAY, 0
                    elif item == "settings":
                        current, top = SETTINGS, 0
                    elif item == "language":
                        current, top = LANGS, 0
                    elif item == "theme":
                        current, top = THEMES_MENU, 0
                    elif item == "back":
                        current, top = PARENT.get(current, MAIN), 0

                    # Settings that apply in place. No screen and no return to
                    # the parent menu: the menu behind the pointer redraws in
                    # the new language or palette on the very next frame, so
                    # staying put is what makes the change visible, and it
                    # lets someone flip through the themes to compare them.
                    elif item.startswith("lang:"):
                        set_language(item[len("lang:"):])
                    elif item.startswith("theme:"):
                        set_theme(item[len("theme:"):])

                    # Screens. Each drops whatever arrived while it was up, or
                    # an Up/Down press made during it -- or the button that
                    # closed it -- would move the pointer on return.
                    elif item == "highscore":
                        highscore_screen(img, draw, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item == "test":
                        test_screen(img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item == "calibration":
                        calibration_screen(img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item == "wifi":
                        wifi_screen(img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item == "update":
                        update_screen(img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item == "sleep":
                        sleep_screen(img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    elif item in MODES:
                        play_screen(item, img, framebuffer, matrix, pygame)
                        pygame.event.clear()
                        held, next_repeat = 0, 0.0
                    else:
                        print(f"  '{item}' not implemented yet")
                    break                        # `items` is stale after a switch

            # Hold Up or Down to keep scrolling.
            if held and now >= next_repeat:
                items = MENUS[current]
                cursor[current] = (cursor[current] + held) % len(items)
                next_repeat = now + REPEAT_RATE

            # Redrawn unconditionally rather than only on input: a rainbow label has
            # to keep flowing while the menu just sits there.
            items = MENUS[current]
            top = scroll_window(cursor[current], top, len(items))
            draw_menu(img, items, cursor[current], top,
                      (now - start) * RAINBOW_SPEED)
            framebuffer[:] = np.asarray(img)
            matrix.show()

            time.sleep(FRAME_DELAY)
    finally:
        # Blank the panel on the way out. Whatever was on it stays lit
        # otherwise -- on a `systemctl restart` that reads as the new
        # process having hung on the old frame.
        framebuffer[:] = 0
        matrix.show()
        panel_lock.close()
        pygame.quit()                    # let go of the encoder before any re-exec


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--preview", metavar="PNG",
                    help="render one frame to a PNG instead of the panel")
    ap.add_argument("--scale", type=int, default=4,
                    help="preview upscale factor (default 4)")
    ap.add_argument("--selected", type=int, default=0,
                    help="which item to highlight in the preview")
    ap.add_argument("--screen",
                    choices=(MAIN, PLAY, SETTINGS, LANGS, THEMES_MENU,
                             "highscore", "test", "calibration", "wifi"),
                    default=MAIN,
                    help="which screen to preview (default main)")
    ap.add_argument("--lang", choices=sorted(STRINGS),
                    help="preview in this language instead of the saved one")
    ap.add_argument("--theme", choices=sorted(THEMES),
                    help="preview in this theme instead of the saved one")
    args = ap.parse_args()

    # Previews follow the cabinet's saved settings unless overridden, so what
    # comes out of --preview is what is actually on the panel.
    load_config()
    if args.lang:
        CONFIG["language"] = args.lang
    apply_theme(args.theme or CONFIG["theme"])

    if args.preview:
        preview(args.preview, args.scale, args.selected, args.screen)
    else:
        try:
            run()
        except KeyboardInterrupt:
            print()
        except RestartRequested:
            # Same interpreter, same arguments: works under systemd and for a
            # by-hand run over SSH alike.
            print("update: restarting")
            sys.stdout.flush()
            os.execv(sys.executable, [sys.executable] + sys.argv)


if __name__ == "__main__":
    main()
