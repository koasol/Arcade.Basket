# Basketball Arcade — Plan

A physical basketball hoop that detects made shots with an IR beam sensor and
shows the score on a 128x64 RGB LED matrix, driven by a Raspberry Pi 5.

Status: **milestone 5**. Panel, encoder and beam sensor all work, and all
three game modes are playable with persistent high scores. Attract mode is next.

---

## 1. Hardware

| Part | Detail |
|---|---|
| Computer | Raspberry Pi 5 Model B Rev 1.1 |
| Matrix driver | Active-3 triple bonnet (`piomatter.Pinout.Active3`) |
| Panel | One 128x64 HUB75, 2.5mm pitch, 1/32 scan: 2 lanes, 5 address lines |
| Sensor | E18-D80NK IR proximity, adjustable 3–80 cm — **3.3 V, on GPIO0** |
| Input | ARC-968 USB arcade encoder ("zero-delay", ~$8) — buttons. Sensor is on GPIO0 |
| Software | `gpiozero` 2.0.1 + `lgpio` 0.2.2.0 + `pygame` 2.6.1 in `~/venvs/blinka_venv` (Python 3.13.5) |

### Working display config

```python
total_width = 128
n_lanes, n_addr_lines = 2, 5
total_height = n_lanes << n_addr_lines        # 64
pixelmap = simple_multilane_mapper(128, 64, 5, 2)
geometry = piomatter.Geometry(width=128, height=64, n_addr_lines=5,
                              n_planes=10, n_temporal_planes=4,
                              map=pixelmap, n_lanes=2)
matrix = piomatter.PioMatter(colorspace=piomatter.Colorspace.RGB888Packed,
                             pinout=piomatter.Pinout.Active3BGR, ...)
```

The pinout fails silently if it is wrong — the code runs perfectly and lights
nothing — so change it only against `single_panel_test.py`. `Active3BGR` rather
than `Active3`: this panel's R and B are swapped, measured with
`hardware_test/color_test.py`. **Re-run that test after any panel swap**, since
it is a property of the panel and not of the bonnet.

#### Panel change, 2026-09-28: 64x32 → 128x64 @ 2.5mm

`WIDTH` went 64 → 128 and `N_ADDR_LINES` went 4 → 5. The old values on the new
panel showed **two flickering copies of the frame side by side**, which is two
faults at once and worth being able to recognise:

- **Too few columns.** A 128-wide panel told it is 64 wide gets half a row
  clocked into the shift register before the latch, so each row shows the new
  64 pixels beside whatever the register still held. That is the side-by-side
  doubling.
- **Too few address lines.** Four lines leave E undriven, so 32 address pairs
  are addressed as 16 — each frame lit for half the duty it should be, and the
  lower half of the panel repeating the upper half. That is the flicker.

Two consequences beyond geometry, both in this document already:

1. **GPIO15 is now a driven output** (§2). The sensor left it on 2026-09-20, so
   nothing is wired to it — but check the bonnet's **Addr-E slide switch** puts
   E on the IDC pad this panel wants, 4th or 8th.
2. **Power scales with LED count, not with panel count** (§3). Four times the
   pixels is roughly four times the full-white draw. Do not assume the supply
   that ran the 64x32 panel runs this one.

Layout constants in `menu.py` doubled with the panel — `ROW_H`, `TEXT_X`,
`BAR_H`, `TEST_LABEL_Y` and every font size. The scroll arrows, which had the
old panel width written into them as literal x=60..63, are now anchored to
`WIDTH`; that is the kind of constant that walks off the edge in silence.

---

## 2. Input path — buttons on USB, sensor on GPIO0

**Decision: the buttons go through the USB arcade encoder. The sensor goes on
GPIO0, physical pin 27. The encoder stays wired as the sensor's fallback.**

Revised three times in four days. The history is worth keeping, because each
move was made for a different reason and two of them were made on bad
information.

- **Originally everything was on the encoder.** Milestone 2 stalled there: the
  sensor never powered up from the arcade 5 V tap.
- **2026-09-18 the sensor moved to GPIO15.** Reaching pin 10 means reaching the
  header, and the header's 5 V is a real rail — so the move fixed the power
  fault as a side effect. That was the whole point of it.
- **2026-09-20, morning: back to the encoder.** The power fault has a cheaper
  fix — a Pi USB port's VBUS — and with power solved independently, GPIO15 was
  left carrying only its cost: §3's level gate, which had just been measured and
  came back the expensive way.
- **2026-09-20, afternoon: GPIO0.** Two things came out of actually reading the
  bonnet's pinout. §3's gate can be closed for nothing, because **the bonnet
  exposes 3.3 V**, which removes the only real objection to a GPIO route. And
  **GPIO15 was never the right pin** — it is the bonnet's Matrix E line, free
  only by accident of this panel's geometry. GPIO0 is genuinely unconnected.

**The measurement behind the gate.** Sensor powered, output otherwise
unconnected, measured against its own ground: **5 V whenever it sees nothing,
0 V when it sees a return.** An internal pull-up to Vcc, so the idle level is
5 V — the damaging one — on a pin that is not 5 V tolerant. Running the sensor
at 3.3 V instead makes the problem vanish at its source rather than dividing it
down; see §3.

**What the GPIO route cost:** getting past the bonnet's socket to reach pin 27,
and the loss of the encoder's firmware latch — which showed up immediately as
the chatter in §4. **What it buys:** a real interrupt instead of a 125 Hz poll,
an input not shared with eleven buttons, and a sensor supply that cannot
overdrive the pin.

**The encoder was tried for the sensor and dropped**, twice, on 2026-09-20.
It stays for the buttons, and K2 stays wired as a manual basket — which is now
the only way to exercise the counter with no working beam. The sensor-on-encoder
code is gone from `menu.py`; `git` and this section are the record of it.

The encoder is a small PCB that turns plain mechanical switches into a USB
gamepad: a USB cable to the Pi on one end, ten to twelve 2-pin button leads on
the other, no driver needed. Buttons push straight onto the microswitch spade
terminals — no soldering, no polarity.

### Why USB rather than the header

The matrix leaves almost nothing to work with. Measured on this machine (reset
GPIO2–27 to inputs, started the matrix, diffed `pinctrl get 0-27`):

```
Claimed by piomatter:  GPIO2–14, GPIO16–27   (25 pins -> PIO alt function, "a7")
Unclaimed:             GPIO15                 (pin 10 — but see below: Matrix E)
Unconnected:           GPIO0, GPIO1           (pins 27, 28 — no HAT EEPROM here)
```

Three pins, and the third line took until 2026-09-20 to get right: GPIO0/1 were
written off as "reserved, do not use" on the HAT-spec convention, which does not
apply to a bonnet with no ID EEPROM. Even so, three pins cannot serve a start
button, a player-select button and a sensor, let alone the reset or coin door
that come later — which is why the sensor gets one and the buttons do not. USB
sidesteps the budget
entirely: the bonnet covers the header, but the USB ports are on the opposite
edge of the board and are unobstructed by it. Three of the four are free (only a
mouse is plugged in; the keyboard is Bluetooth).

Beyond the pin count, USB is the better design here anyway:

- **Arcade buttons on 2-pin leads are the right physical part for a cabinet.**
  They were going to be needed regardless.
- **It removes all electrical risk to the Pi**, for the buttons at least. A
  dry contact on a 5 V board cannot reach the Pi at all. The sensor no longer
  gets that protection — see §3.
- **It scales.** Twelve inputs instead of one, so player-select, reset or a coin
  door cost nothing later.

### Measured on this encoder — verified 2026-09-17

Milestone 1 is done. The board enumerates as DragonRise `0079:0006`, no driver,
appearing as `/dev/input/event5` and `/dev/input/js0`. `pygame` sees 5 axes,
12 buttons and 1 hat. Reproduce any of this with `hardware_test/`.

| Physical | evdev | pygame |
|---|---|---|
| K1 button | code 288 (`BTN_TRIGGER`) | button **0** |
| K2..K12 | codes 289..299 | buttons 1..11 |
| Stick left/right | `ABS_X`, values 0 / 127 / 255 | axis 0, -1 / 0 / +1 |
| Stick up/down | `ABS_Y`, values 0 / 127 / 255 | axis 1, -1 / 0 / +1 |
| nothing — unconnected | `ABS_Z`, `ABS_RX`, `ABS_RZ` | axes 2, 3, 4 |

Note the off-by-one: the port silkscreened **K1 is pygame button 0**.

**Debounce is fine — §4's risk is retired for buttons.** 24 presses gave 24
strictly alternating press/release pairs, no bounce doubles, and the shortest
press (40 ms) still arrived as a distinct event. The device polls at 125 Hz
(8 ms), so the ~50 ms beam break of §4 is ~6 polls wide. That last point is
moot for the sensor now that it is off this board, but it is why K2 still works
as a manual basket for testing.

**The unconnected analog axes emit constant noise.** With nothing touched, axis 2
(`ABS_Z`) jitters around 122-127 forever: ~125 events/sec, 2472 of them in a
45-second capture. Harmless to detection, fatal to a naive event loop — it will
flood `pygame.event.get()` every single frame.

> Read only `JOYBUTTONDOWN` and axes 0 and 1. Ignore axes 2-4 entirely.

**The stick is 8-way and hard digital.** All 8 directions register; values are
exactly 0, 127 or 255, never intermediate, with no drift off center. The driver
advertises `flat=15`, so a deadzone anywhere around +-0.5 (pygame) or 64 (evdev)
is safe. No calibration needed.

**Diagonals arrive as two events, not one.** The stick closes a cardinal
microswitch before the second one, so up-left shows up as `UP` and then
`UP-LEFT` 16-64 ms later. Any menu driven by the stick must either use cardinals
only or swallow direction changes within ~50 ms, or a diagonal push will move
the cursor once along the wrong axis first.

### Dead ends — do not re-investigate

- **Reclaiming the Active-3's unused third lane.** Those pins leave the bonnet
  through line buffers as outputs no matter what piomatter's pinout claims. They
  can never be inputs.
- **An I2C expander on `/dev/i2c-13` / `i2c-14`.** These buses are real (the
  RP1's CAM/DISP connectors) and do avoid GPIO2/3, but reaching them needs a
  22-pin FPC breakout. Not worth it against an $8 USB board.

### What the bonnet actually exposes — resolved 2026-09-20

The board is the **Adafruit Triple LED Matrix Bonnet for Raspberry Pi, PID
6358** ([guide](https://learn.adafruit.com/adafruit-triple-led-matrix-bonnet-for-raspberry-pi-with-hub75/pinouts)).
It carries no HAT ID EEPROM — `/proc/device-tree/hat` does not exist — which
matters below.

**Power is exposed; signals are not.** Lower left corner of the board:

| Pad | What |
|---|---|
| `5` | 5 V |
| `3` | **3.3 V** |
| `G` | GND |

plus a **STEMMA QT** port, which also carries 3.3 V and GND. Its SDA/SCL are
GPIO2/GPIO3, which are Matrix port 3's G1/B1 and therefore permanently busy —
but that only rules out using it as an I2C port. **As a source of 3.3 V and GND
it is fine**, and a STEMMA QT cable with flying leads is the no-soldering way to
get both.

So the answer to "can the sensor be powered from 3.3 V without reaching the
header" is yes, twice over. §3's level gate can be closed the cheap way.

**GPIO15 is not a spare pin on this board. It is Matrix E.**

```
Pi GPIO #15/RxD - Matrix E (address E) pin
  "Used for 64-pixel tall displays only. Behavior is controlled by the
   slide switch."
```

It goes into a **74AHCT245** level shifter and out to the IDC connectors, with
the on-board slide switch choosing whether it lands on the 4th or 8th IDC pad.
Three consequences, none of which stop the plan but all of which have to be
written down:

1. **It is free only because this panel is 64x32.** `N_ADDR_LINES = 4` means
   piomatter drives A–D and never E. Confirmed live with the matrix up:

   ```
   2-14, 16-27: a7  (PIO)        <- claimed by piomatter
   15:          no  pd | --      <- function none, undriven
   0, 1:        ip  pu | hi      <- plain inputs
   ```

   **Move to a 64-row panel and GPIO15 becomes a PIO-driven output**, at which
   point anything wired to it is shorted against a push-pull driver. This is the
   one thing that would make the sensor route fail catastrophically rather than
   noisily, and it would fail the moment the panel changed, not when the wire
   was moved.

   **This happened on 2026-09-28.** The 128x64 panel took `N_ADDR_LINES` to 5
   and GPIO15 is now driven. Confirmed live, against the capture above:

   ```
   14: a7    pd | lo // GPIO14 = PIO14
   15: a7    pd | hi // GPIO15 = PIO15    <- was `no pd | --`, now PIO-driven
   16: a7    pd | lo // GPIO16 = PIO16
    0: ip    pu | lo // GPIO0 = input     <- sensor, untouched, idle LOW
   ```

   It cost nothing, because the sensor moved to GPIO0 eight days earlier —
   which is the whole argument for that move, arriving on schedule. Item 3
   below goes away with it: E is now a real address line carrying real address
   data, not a stray sensor level. Note GPIO0 reads **lo**, which is the
   beam-break idle state `SENSOR_BEAM_BREAK = True` expects (§3), so the panel
   change left the sensor reading correctly.

2. **The pin is a '245 input, which is why the bias test passed.** An AHCT input
   draws ~1 µA, so a ~50k internal pull-up or pull-down wins easily — that is
   the 2026-09-18 measurement explained. The sensor will drive it just as
   easily. The trace to the switch and the buffer is a stub, so re-run
   `--soak 120` with the full sensor cable attached before trusting it.

3. **Driving GPIO15 also drives the panel's E pad.** Whatever the sensor puts
   on the pin goes through the '245 to the IDC connector. On a 1/16-scan 64x32
   panel the 8th pad is usually **GND**, so a high on GPIO15 could be a '245
   output into a short. On the beam-break mounting the line idles LOW and only
   goes high for the ~50 ms of a basket, which a '245 shrugs off — but on
   `SENSOR_BEAM_BREAK = False` it would idle high and sit there. **Check the
   panel's 8th IDC pad for continuity to GND before wiring, and if it is
   grounded, keep the beam-break mounting or flip the Addr-E slide switch.**

### The sensor goes on GPIO0 — decided 2026-09-20

**GPIO0 and GPIO1 are the only pins the bonnet does not connect to anything.**
It uses GPIO2–27 and nothing else, and the usual reason to leave GPIO0/1 alone —
the HAT ID EEPROM — does not apply here: this board has none. Verified, not
assumed:

```
/proc/device-tree/hat       does not exist      -> no HAT ID EEPROM
/dev/i2c-0                  does not exist      -> Linux exposes no ID bus
pinctrl set 0-1 ip pd       -> 0: lo   1: lo    -> no external pull-ups
pinctrl set 0-1 ip pu       -> 0: hi   1: hi    -> genuinely floating
gpiozero Button(0) / (1)    claims cleanly, both biases take
```

Physical pins **27** (GPIO0) and **28** (GPIO1). Four reasons this beats GPIO15:

1. **No '245 and no panel pad downstream**, so items 2 and 3 above evaporate.
2. **It survives a panel change.** Nothing here breaks at `N_ADDR_LINES = 5`.
3. **Better neighbours.** Pin 27 sits next to pin 25 (GND) in its row; pin 10
   sits between pin 8 (GPIO14) and pin 12 (GPIO18), both PIO-driven. §4's
   crosstalk worry is about exactly that adjacency.
4. It is the same stacking header either way, so it costs nothing to prefer.

**What it costs is the boot-time EEPROM probe.** The firmware toggles
ID_SD/ID_SC before Linux starts, looking for a HAT. That probe is open-drain and
so cannot fight the sensor electrically — but on the beam-break mounting the
sensor holds this line LOW, which is a stuck bus as far as the probe is
concerned. Turn it off:

```
# /boot/firmware/config.txt
force_eeprom_read=0
```

[Documented](https://www.raspberrypi.com/documentation/computers/config_txt.html)
for precisely this case — it stops the firmware reading an I2C HAT EEPROM on
ID_SD/ID_SC and leaves the pins alone. Needs a reboot. Not strictly required,
but this is a kiosk that has to come up unattended, so it is cheap insurance.

The other cost is convention: the HAT spec reserves these pins. That matters if
a real HAT with an EEPROM is ever fitted, which on this cabinet means replacing
the bonnet — at which point the sensor moves anyway.

**Bare-pin soak, matrix live, 2026-09-20: GPIO0 zero edges in 45 s** (GPIO15 the
same). That is the floor, not the answer — see §4.

**Reaching it needs getting past the 2x20 socket**, which has no pass-through —
the exposed pads are power only. Adafruit's documented answer is a **2x20
stacking header** ([adafru.it/2223](http://adafru.it/2223)) — "the pins will
slide through the socket and you can plug something else on top" — or a 2x20
riser ([adafru.it/4079](http://adafru.it/4079)) if the bonnet also needs
lifting. Solved as of 2026-09-20; noted here for whoever rebuilds this.

## 3. Wiring

The buttons terminate at the encoder; the sensor terminates at the Pi header.
They are different kinds of device and the difference is the whole of this
section — one of them cannot hurt anything and the other one can.

### Buttons — trivial

An arcade button is a **dry contact**: a bare microswitch, two terminals, no
electronics and no voltage of its own. One 2-pin lead per button, pushed onto
the spades. The encoder supplies its own logic level and reads the switch
closing against ground. There is nothing to get wrong.

### Sensor — as built, and working since 2026-09-20

Three wires, all to the bonnet and the header beneath it.

| Wire | Function | Goes to |
|---|---|---|
| Brown | Vcc, ~30 mA | the bonnet's **`3`** pad (3.3 V) |
| Blue | GND | the bonnet's **`G`** pad |
| Black | OUT — open collector, sinks LOW while it sees a return | **GPIO0, physical pin 27** |

```
   bonnet `3` pad ──── E18 brown
   bonnet `G` pad ──── E18 blue
   E18 black     ──── header pin 27   (GPIO0)
```

**Running it at 3.3 V is what makes this safe, and it is not optional.** The
output cannot rise above its own supply, so the worst it can ever present to the
pin is exactly the 3.3 V the pin wants. That closes §3's level gate at its
source — no divider, no shifter, nothing to measure. Moving Vcc back to 5 V
re-opens the whole question and would put 5 V on a pin that is not 5 V tolerant.
Don't.

Range at 3.3 V turned out to be sufficient for the hoop. That was the open
question and it is now answered; re-check it if the sensor is ever remounted
further from what it watches.

**This E18 is a true open collector with no pull-up of its own.** Verified by
claiming the pin with the Pi's internal pull-down and watching it win: nothing
external holds the line up. So the Pi's internal pull-up — switched on by
`Button(0, pull_up=True)` — is the *only* pull-up in the circuit, and at ~50 kΩ
it is a weak one. See §4: that is the root of the chatter, and a 10 kΩ external
pull-up is the fix if it ever needs one.

This also revises an earlier reading. On 5 V the output measured 5 V when it saw
nothing, which was taken as evidence of an internal pull-up; it was a floating
open collector being read by a high-impedance meter. The pull-down test is the
one that settles it, and it is in `gpio_sensor_test.py` as
`externally_driven()`.

**A 1 kΩ in series with black is still worth fitting** if it is not already.
At 3.3 V it protects against nothing electrical — the supply cannot overdrive
the pin — but it is the difference between a slipped probe costing a resistor
and costing a Pi.

### Which edge is a basket — this is a mounting decision

The E18 is a **reflective** sensor, not a through-beam pair: emitter and
receiver sit in the same head and the output sinks LOW while a return comes
back. What it is pointed at therefore decides the polarity of everything
downstream, and both arrangements are legitimate:

| Arrangement | Idle (hoop clear) | Basket | `SENSOR_BEAM_BREAK` |
|---|---|---|---|
| **Beam-break** — aimed at a reflector across the rim | sees the return: output LOW, LED lit, encoder button **held** | ball interrupts it: **release** | `True` |
| **Diffuse** — aimed at open air, pot wound down | sees nothing: output HIGH, LED dark, button open | ball reflects: **press** | `False` |

**Beam-break is what is actually mounted**, confirmed 2026-09-21: the line
idles LOW at 60/60 samples and crossing the beam drives it HIGH. So
`SENSOR_BEAM_BREAK = True`, and a basket is the **rising** edge. This is also
the arrangement worth having — the thing being detected is a surface you aimed,
not dark textured rubber at an unknown angle.

**It was set to `False` for a day and that is the likeliest cause of the
"unstable" crossings.** With the constant inverted, the basket was scored on
the falling edge — when the beam came *back*, after the ball had finished
passing. Every crossing landed late, and any crossing that did not fully
restore, or restored inside the 400 ms lockout, scored nothing at all. The
sensor was not the problem; the polarity was.

The lesson is in the reporting, not the wiring: LOW-while-clear and
HIGH-while-crossed reads as "mixed" or backwards if you are expecting diffuse,
and it is perfectly consistent. `gpio_sensor_test.py --watch` now prints the
electrical level *and* what it means against the measured idle state, so the
two cannot be confused again.

**Its one cost is a diagnostic.** On beam-break the idle state is output-LOW,
and an unpowered E18 also sits output-LOW, so *working*, *aimed at nothing* and
*not powered* no longer separate cleanly from the line alone. The indicator LED
is the honest signal: lit means powered. Both test scripts check the idle state
on entry and print which of the three they think it is.

### The level-shifting gate — measured, and how to close it

**Closed by option 1 on 2026-09-20 — the sensor runs at 3.3 V.** Kept because
it is the reasoning that has to be redone if it is ever moved back to 5 V.
**Measured
2026-09-20: 5 V with nothing detected, 0 V on detection — an internal pull-up to
Vcc.** No Pi GPIO is 5 V tolerant, so black does **not** go to pin 27 as it
stands. Two ways past it, in the order worth trying:

1. **Run the sensor from 3.3 V.** ← **this is what was done.** The output then
   cannot rise above 3.3 V whatever its output stage turns out to be, which is
   exactly what the pin wants, and there is nothing to build. **The bonnet
   exposes 3.3 V and GND in two places** (§2): the `3` and `G` pads in its lower
   left corner, or a STEMMA QT cable, which is solderless. The E18 is specified
   at 5 V, so this was not free — range falls off with supply and had to be
   checked at the mounted distance. It held.
2. **A divider**, if it will not run at 3.3 V. The sensor's internal pull-up is
   in series with it and its value is unknown, so this cannot be designed on
   paper — it has to be measured:

   ```
   OUT --[R1 1k]--+-- GPIO0 (pin 27)
                  |
               [R2 15k]
                  |
                 GND
   ```

   R1 is the protection resistor below. Start R2 at 15 k, power the sensor with
   the hoop clear, and **measure the junction to GND before connecting pin 27**.
   Want 2.6–3.2 V. Under 2.6, raise R2; over 3.2, lower it.

   Nothing downstream sees this divider: GPIO0 drives no buffer and no panel
   pad, which is the whole reason it was picked over GPIO15 (§2).

**Put a series resistor in the signal line either way.** 330 Ω to 1 kΩ changes
nothing electrically but is the difference between a slipped probe costing a
resistor and costing a Pi.

### The rules that still matter

1. **Load the supply before trusting it.** The arcade rail read a clean 5 V on a
   meter and still could not run the sensor: a DMM is high impedance and proves
   nothing about a tap that is weakly driven, backfed or badly crimped. Measure
   brown to blue *with the sensor connected and drawing*. The header's 5 V is a
   real rail and ~30 mA is nothing to it, but the habit is what was missing.
2. **Common ground.** The sensor's supply ground must be tied to the ground its
   signal is read against, or the signal has no reference and readings are
   nonsense. Taking blue from a header GND pin makes this automatic, since it is
   the same header the signal returns to. It stops being automatic the moment
   the supply comes from anywhere else — which is the situation that produced
   the milestone 2 failure.
3. **Never power the panels from the Pi.** A 64x32 panel can pull ~4 A at full
   white, and the 128x64 that replaced it on 2026-09-28 has four times the LEDs
   — budget for ~16 A worst case, not 4. Panels get their own supply. The
   sensor's ~30 mA is a rounding error and is fine on the header; a panel is
   not, and that does not reverse. A panel browning out on a white frame looks
   like a driver fault, not a supply fault, so measure the rail under a full
   white frame (`hardware_test/color_test.py`) rather than at idle.

---

## 4. Detection logic

**The missed-shot problem is retired on the encoder route.** A ball falling
through breaks the beam for roughly 50 ms and the render loop runs at ~33 fps
(30 ms), so *polling a pin* once a frame would drop shots at random — but
nothing polls. The encoder latches the transition in firmware and queues it as
an evdev event, exactly as it does for a button, and `pygame.event.get()` drains
it whenever the next frame gets round to it. The device polls the switch at
125 Hz (8 ms), so a 50 ms break is ~6 polls wide and cannot fall between them.

**On the GPIO route it comes back, which is the one thing that route costs.**
Nothing latches the pulse there, so it is caught with an edge callback instead:
`gpiozero.Button(15, pull_up=True)` registers a watch with lgpio which fires on
a background thread the moment the line moves, and a `queue.SimpleQueue` carries
it across to the render loop. A break that starts and ends entirely between two
frames is still sitting in the queue on the next one. This is a real thread
boundary: read the queue in the frame loop, never the pin.
`hardware_test/gpio_sensor_test.py` and `menu.py`'s `gpio_sensor()` are the
working shape of it.

**Which edge counts is `SENSOR_BEAM_BREAK`, not a code question** — see §3. On
the default beam-break mounting the sensor's encoder button sits *held* while
the hoop is clear and the basket is the `JOYBUTTONUP`. Reading `JOYBUTTONDOWN`
instead does not fail loudly; it scores late, at the moment the ball has
finished falling and the beam recovers, which is a bug that only shows up as
timing drift against a buzzer.

**Counting one shot as several is still a real problem.** The ball, then the net,
then the ball bouncing back up can each break the beam. Keep an explicit lockout
window of ~300–500 ms in software after a scored basket. Tune on real throws —
this is the number most likely to need adjusting once physically mounted.

**Changed 2026-11-29: the window is quiet time, not time since the score.** On
the mounted hoop one shot scored two or three times, because the net was still
crossing the beam after a fixed 400 ms had run out. Every detection now
restarts the window, so the next basket needs `SENSOR_LOCKOUT` of silence
first. `SENSOR_LOCKOUT_MAX` (2 s) bounds it, so a line that never goes quiet
cannot swallow a whole round.

**The GPIO route adds the opposite risk: too many edges, not too few — and it
arrived.** There is no firmware debounce on this route, so contact chatter,
pickup on the cable and crosstalk from the panel all land as detections.

**Measured on the working sensor, 2026-09-20: 17 scored baskets against 349
swallowed detections.** About 20 edges per hand pass, arriving as a burst
roughly a millisecond wide. The lockout absorbs them correctly and the count is
right — this is the lockout doing exactly the job §4 gives it — but it is worth
understanding rather than leaving as a curiosity, because the margin is not
infinite.

**The cause is almost certainly the pull-up.** This E18 has none of its own
(§3), so the only thing holding the line up is the Pi's internal ~50 kΩ. That is
a high-impedance node: slow edges through the input's threshold, and every bit
of pickup on the cable shows up as a transition. The fix, in the order to try
it:

1. **A 10 kΩ from GPIO0 to 3.3 V.** Five times stiffer than the internal
   pull-up, which speeds the rising edge up proportionally and swamps the
   pickup. This is the one to do, and it is one resistor.
2. **An RC filter, or shielded cable**, if the run to the hoop is long.
3. **`bounce_time` on the `Button`** — last, because it works by discarding the
   very timing data the lockout is tuned from.

**Two things in the code were hardened for this rather than against it.** The
frame loop's drain is now bounded (`DRAIN_LIMIT`): an unbounded drain is fine
while the sensor behaves and becomes a livelock the moment it does not, because
a line oscillating faster than the loop can empty it would never let a frame
render — the panel would freeze on a stale count with no error anywhere. And
swallowed detections are counted rather than printed, because 349 journald
writes inside one frame is its own kind of stall. The count rides along on the
next hit: `hit 12  (+18 chatter)`.

That ratio is the number to watch. If `+chatter` per hit climbs once the sensor
is mounted at the hoop on a long cable, fit the pull-up before tuning anything
else.

**Mounting** is a physical decision that affects the code: a sensor below the rim
pointing across the hoop only sees balls that actually go through, whereas one
above the rim will also count near-misses and hands. Aim for below the rim.

**Cable length**, and this matters more than it did. Everything above assumes
the sensor sits near the Pi. Once there is a metre or more between them, a long
unshielded run into a high-impedance input is where false triggers live — and
that run now ends at the Pi's own pin rather than at a $8 board. The fix at that
point is a Pico at the hoop, with USB — differential, and designed for the
distance — making the long run instead. Do not build that now; just do not glue
anything down that assumes a short run.

---

## 5. Structure

```
arcade-hoop/
├── PLAN.md          <- this file
├── hardware_test/   logic_test.py (no hardware), sensor_test.py (encoder),
│                    gpio_sensor_test.py (pin), plus panel/button checks
├── display.py       Panel setup + text/number drawing (lift from player_display.py)
├── input.py         One event source over GPIO0 + encoder + keyboard fallback
│                    (still to do: menu.py has the pieces, not the abstraction)
├── game.py          State machine: ATTRACT -> COUNTDOWN -> PLAYING -> GAME_OVER
└── main.py          Entry point
```

`display.py` starts as the working code already in `~/player_display.py` — the
Active3 geometry, the Liberation Sans Narrow fonts, the per-character rainbow,
and the `fontmode = "1"` trick that keeps small text legible on an LED matrix
instead of dim grey mush.

`input.py` should expose one **event source** — something that yields `BASKET`,
`START`, and so on — fed by more than one thing underneath, because they arrive
by genuinely different mechanisms. Buttons come from the encoder through
`pygame.event.get()`, drained once a frame. Baskets come from GPIO0 on a
`queue.SimpleQueue` filled from gpiozero's callback thread. A **keyboard
fallback** (spacebar = basket) belongs behind the same interface, so the game
is playable before anything is mounted and still debuggable when the sensor
misbehaves. Merging those three into one stream is the whole job.

`menu.py` already has two of the three pieces in the shape they should keep:
`BasketCounter`, which owns the lockout and does no I/O, and `gpio_sensor()`,
which owns the pin and the queue.

```python
import queue
from gpiozero import Button

baskets = queue.SimpleQueue()
sensor = Button(SENSOR_PIN, pull_up=True, bounce_time=None)
# "pressed" is the line LOW, i.e. the sensor SEEING a return. On the diffuse
# mounting that is the detection, so the basket is when_pressed; on beam-break
# it is the idle state and the basket is when_released instead.
edge = "when_released" if SENSOR_BEAM_BREAK else "when_pressed"
setattr(sensor, edge, lambda: baskets.put(time.monotonic()))  # callback thread

# ...in the frame loop, alongside the pygame drain. Bounded, not `while True`:
# see §4 for why, and for what the discarded ones are.
for _ in range(DRAIN_LIMIT):
    try:
        at = baskets.get_nowait()
    except queue.Empty:
        break
    if counter.count(at):
        score += 1
```

Keep `sensor` alive for the life of the program. Letting it fall out of scope
closes the pin and the callbacks stop, silently.

Reading the encoder — `pygame` is already in the venv, so no new dependency:

```python
import os
os.environ["SDL_VIDEODRIVER"] = "dummy"   # headless: no display needed
import pygame

pygame.init()
pygame.joystick.init()
js = pygame.joystick.Joystick(0)
js.init()

for event in pygame.event.get():
    if event.type == pygame.JOYBUTTONDOWN:
        print("button", event.button)
```

The `SDL_VIDEODRIVER=dummy` line is not optional. Without it SDL tries to open a
display and fails under systemd on boot, which is where milestone 5 goes.

---

## 6. Milestones

1. ~~**Encoder smoke test**~~ — **done, 2026-09-17.** Enumerates with no
   driver; K1 and an 8-way stick both read correctly. Mapping and measurements
   are in §2; the scripts are `hardware_test/button_test.py` and
   `hardware_test/joystick_test.py`.
2. ~~**Sensor on GPIO0**~~ — **done, 2026-09-20.** E18 on the bonnet's `3` and
   `G` pads with its output on GPIO0, one printed line per detection, and the
   Test screen counting on the panel. Wiring is §3; the numbers that came out
   of it are in §4.

   ### The two tests, and what each is for

   | Script | Needs | Answers |
   |---|---|---|
   | `logic_test.py` | nothing | is the polarity and lockout logic right |
   | `gpio_sensor_test.py --watch` | the wired sensor | is the sensor there, aimed, and which way round |

   **`--watch` is the one to run with freshly wired hardware.** It does not
   assume the polarity is set correctly — it prints what the line actually does,
   times every state, and on exit says which `SENSOR_BEAM_BREAK` the hardware is
   asking for. That is the right order when the mounting is still being decided.

   It also separates the three ways a quiet line can be quiet, which is what
   this milestone actually turned on. `externally_driven()` claims the pin with
   the **internal pull-down** before anything else touches it: a powered sensor
   with a pull-up beats a ~50 kΩ pull-down easily, nothing at all does not.
   Combined with the idle level that gives three verdicts instead of one shrug —
   *detecting*, *seeing nothing*, or *not connected*. On this batch the answer
   was the middle one and it had read as the third.

   `logic_test.py` runs on a mock pin in about a second and is mutation-checked:
   swapping the GPIO edge, hardcoding the wrong pygame event, or running the
   lockout window from the last scored hit instead of the last detection all
   make it fail. Counting total hits was *not* enough to catch the first of
   those — a ball gives two edges either way round, so watching the wrong one
   still yields one hit per shot, just late. The test drains the queue after
   each edge separately. Run it whenever the polarity constants are touched.

   ### What was learned the hard way

   - **The encoder was tried for the sensor twice and dropped twice.** It stays
     for the buttons. K2 is still wired as a manual basket, which is what keeps
     the counter testable with no beam.
   - **Output-LOW is ambiguous, and so is output-HIGH.** An unpowered E18 sinks
     its output; a disconnected wire floats to whatever bias is applied. Neither
     the level alone nor the absence of edges says which. The pull-down probe is
     the disambiguator; the indicator LED is the other one, and is the only
     honest signal about power.
   - **A DMM on a floating open collector reads whatever it likes.** The 5 V
     seen early was taken as an internal pull-up and was not one. That reading
     is what sent this through a divider design it never needed.
   - **A phone's rear camera is a poor IR detector.** Most filter IR hard. Use
     the front/selfie camera.

   ### Still worth doing

   - **`force_eeprom_read=0`** in `/boot/firmware/config.txt`, then reboot. The
     firmware probes ID_SD/ID_SC for a HAT EEPROM before Linux starts, and this
     is a kiosk that has to come up unattended. See §2.
   - **`--soak 120`** with the matrix running and the full cable attached,
     expecting zero. The bare pin is clean; the cable is the antenna.
   - **The 10 kΩ pull-up of §4**, if the chatter ratio climbs once mounted.

3. ~~**Sensor + display**~~ — **done, 2026-09-21.** The Test screen counts on
   the panel from GPIO0. What is still outstanding is the *calibration*, not
   the plumbing: **20 deliberate passes, counted by hand, against the panel.**
   That is what proves the lockout neither skips nor double-counts, and it is
   the only way to know whether `SENSOR_LOCKOUT = 0.4` is right. Watch the
   `(+N chatter)` figure while doing it (§4).
4. ~~**Game loop**~~ — **done, 2026-09-21.** Countdown, timed round, score,
   game-over screen, for all three modes, plus persistent high scores.

   Everything reuses the sensor path the Test screen proved: `gpio_sensor()`
   for the pin and the queue, `BasketCounter` for the lockout,
   `drain_baskets()` for the bounded per-frame drain, `poll_buttons()` for K1
   and K2. There is deliberately **one** definition of "that was a basket" in
   this program, and the game did not get its own.

   `hardware_test/logic_test.py` covers the round end conditions by running the
   real `play_round()` against a fake panel with the durations wound down, so
   a sixty-second round tests in a third of a second. It is mutation-checked:
   inverting `21`'s scoring direction, scoring the level reached instead of
   completed, banking surplus baskets, letting a corrupt highscore file raise,
   and reverting the label that clips at level 15 all make it fail.

   **A misaimed sensor now says so on the panel.** Added 2026-09-21 after three
   games were played to a score of zero with the only clue in the journal.
   `gpio_sensor()` checks the idle state once on claim and carries the verdict
   on the `Beam`; a round that cannot score holds a flashing `NO BEAM` screen
   first. It is a warning and not a refusal, because K2 still scores and a
   manual round is still a round.

   This is the check that matters most and the one that is least obvious: an
   aimed-at-nothing sensor and a perfectly working one both sit silent, and on
   a scoreboard silence is indistinguishable from "nobody has scored yet".
   `beam_idle_ok()` is the rule, as a pure function with a test — the claim
   path itself resists testing because a gpiozero mock pin cannot be made to
   present an arbitrary level at claim time.

   **Still to tune on real throws**, none of it guessable from a desk:
   `SENSOR_LOCKOUT`, and `level_spec()`'s ramp — its targets and times are a
   guess at what is hard, made before anyone had thrown a ball at it.

5. **Attract mode** — the existing rainbow "Waiting for players" screen, entered
   on idle and exited on the first detection. Start button leaves it deliberately.
6. ~~**Autostart**~~ — **done, 2026-09-18.** `arcade-hoop.service` runs `menu.py`
   on boot as user `admin` (no root: `gpio` covers `/dev/pio0`, `input` covers
   the encoder). The unit is in this folder; the installed copy is at
   `/etc/systemd/system/`.

   ```
   sudo systemctl status arcade-hoop      # is it up
   journalctl -u arcade-hoop -f           # live log, incl. sensor hits
   sudo systemctl stop arcade-hoop        # frees the panel for a by-hand run
   ```

   Two things the unit works around. The encoder is not `systemd`-tagged in
   udev, so `dev-input-js0.device` never activates and cannot be ordered
   against; `Restart=always` with no start limit retries until USB enumeration
   catches up. And `PrivateTmp` stays off so the panel lock is one shared file
   — `menu.py` uses a fixed `/tmp` path for the same reason, not
   `$XDG_RUNTIME_DIR`, which a service has no session for.

Each milestone should be checked on the real panel, not just in a stub — the
whole failure mode of this stack is that wrong hardware config produces silence
rather than an error.

---

## 7. Decisions

Answered 2026-09-21, before milestone 4 was built.

- **Round format** — all three, one per Play entry. `60 seconds` is a timed
  round scoring baskets; `21` is a race to 21 scoring the *time taken*;
  `Levels` is progressive difficulty scoring levels completed.
- **Players** — single player. The menu has no player-select entry and adding
  one is cheap later (§2: nine encoder inputs are still free), so hot-seat was
  not built on spec.
- **High scores** — persisted, per mode, to `highscores.json` beside `menu.py`.
- **Sound** — still open. The panel is the only feedback channel today.
- **Button count** — still open. K1 (select/start/abort) and K2 (manual basket)
  are the only two the software needs. Cheaper to drill once, so decide before
  the panel is cut.

### The one that is easy to get backwards

`21` scores the **time**, so lower is better; the other two score a count,
where higher is better. That is `MODES[mode]["lower_is_better"]`, and getting
it wrong does not fail loudly — it records the *slowest* run ever played as the
record, which can then never be beaten. `logic_test.py` asserts both directions.

### Rules worth knowing before tuning

- **Surplus baskets do not bank between levels.** Clear a level by three and
  the next one still starts at zero. Banking would let one hot streak
  auto-clear several levels with no play in them.
- **A `21` run that hits the 5-minute cap records no score at all**, rather
  than recording the cap — which, being a time, would look like an unbeatable
  record.
- **Detections during the countdown and between levels are drained and
  discarded.** The sensor is claimed before the countdown starts, so without
  that a ball still rolling through from the last game lands on the new
  scoreboard.

## 8. Notes

- Anything touching the matrix needs the venv: `~/venvs/blinka_venv/bin/python`.
- The venv has `pygame` 2.6.1 (use this) and `libevdev` 0.11. It does **not**
  have `python-evdev` — the two have different APIs, so don't copy snippets
  between them. `pygame` is the path of least resistance and is already proven
  present.
- The user is already in the `input` group, so `/dev/input/event*` reads work
  unprivileged. No sudo, no udev rule needed. GPIO0 is the same story with a
  wrinkle: `/dev/gpiochip0` is `root:plugdev 0660` *and* carries a udev ACL
  granting `admin` directly. The ACL is what makes it work interactively; the
  `plugdev` membership is what keeps it working if the service ever changes
  user. `arcade-hoop.service` lists both.
- **`Button.close()` does not release a GPIO line to other processes**, and
  gpiozero says so in a source comment: *"Closing is really just resetting the
  function of the pin; we let the factory close deal with actually freeing
  stuff."* It re-claims the pin as an input instead, so the claim survives for
  the life of the process and everything else sees `GPIO busy` until it exits.
  Within the same process it is invisible — the factory hands back the cached
  pin — which is why it took a cross-process test to see it at all.

  `menu.py` now calls `lgpio.gpio_free()` after `close()`, so leaving the Test
  screen genuinely frees GPIO0 and `hardware_test/` scripts can run alongside a
  live service. Confirm with:

  ```
  sudo cat /sys/kernel/debug/gpio | grep 'gpio-0 '    # a `lg` consumer = held
  sudo lsof /dev/gpiochip0                            # which process
  ```

  The Test screen still holds the pin *while it is open*, which is correct and
  not a bug. `gpio_sensor_test.py` detects the collision and says what to do
  rather than printing an lgpio traceback.
- The panel is 128x64 (2026-09-28; was 64x32). A two-line layout has ~32 px per
  line, and "Waiting for players" now fits across 128 px in more than just
  Liberation Sans Narrow — re-measure rather than inheriting the old constraint.
  Long strings still clip silently, which is what `fit_font` and the clipping
  check in `hardware_test/logic_test.py` are for.
- `~/quote_scroller.py` (scrolling text) and `~/single_panel_test.py` (shapes)
  stay where they are as reference for working panel config.
