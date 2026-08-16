# Real-Time Telemetry & Parity Testing Harness

This document describes the real-time instrumentation, physics architecture decisions, and automated differential parity testing harness for Captain Claw, comparing **OpenClaw** (native C++ reimplementation) directly against the **1997 Original Retail (`CLAW.EXE v1.20`)** and **2015 Modded Repack (`CLAW.exe v1.4.5.4` / CrazyHook)**.

---

## 1. Overview & Architecture

The **Real-Time Testing Agent** operates with **zero video recording**:
- **Proton Targets (`original` & `modded`)**: Reads internal engine state directly from Linux process memory (`/proc/<PID>/mem`) at 200 Hz via `claw_mem.py`.
- **OpenClaw (Native Target)**: Streams structured JSON telemetry per frame over stdout via `--telemetry`.
- **Feedback Loop**: **2–4 seconds per scenario**, with exact sub-millisecond timestamps, velocities, and coordinates.
- **Lifecycle Management**: Automatically focuses windows under Sway, drives virtual keystrokes via `/dev/uinput`, and **cleanly terminates all game processes and windows upon test completion**.

### Where the harness lives

There is **one master copy of each harness file, in this repository**, so that a
change to the engine's telemetry format and the change to the parser that reads
it land in the same commit:

| Master (in git) | Symlinked from |
|---|---|
| `OpenClaw/Scripts/claw_test.py` | `~/Games/claw-test.py`, `openclaw-project/claw_test.py` |
| `OpenClaw/Scripts/claw_mem.py` | `openclaw-project/claw_mem.py` |
| `OpenClaw/REALTIME_HARNESS.md` | `openclaw-project/REALTIME_HARNESS.md` |

These were three byte-identical duplicated pairs until 2026-08-15. **Do not
re-create the copies**: `claw_test.py` does `from claw_mem import ...`, which
resolves relative to the *resolved* symlink target, so both files must stay in
the same real directory.

---

## 2. Reverse Engineering & Memory Map Layout (`claw_mem.py`)

`CLAW.EXE` is a 32-bit x86 Windows binary mapped into memory without ASLR. With Linux `yama.ptrace_scope = 0`, `/proc/<PID>/mem` is accessed directly.

### Global Pointers & Engine Offsets

| Variable / Pointer | 1997 Retail (v1.20) | 2015 Modded (v1.4.5.4) | Type | Description |
|---|---|---|---|---|
| `Claw` | `0x00549D00` | `0x005365D4` | `ObjectA**` | Static pointer to active player object |
| `MsCount` | `0x0054904C` | `0x00535928` | `int32*` | Engine millisecond clock |
| `FrameTime` | `0x005BD16C` | `0x005AAFD8` | `int32*` | Current subframe delta time |

#### There is no static camera pointer

This table used to carry `CameraX`/`CameraY` rows, and `claw_mem.py` used a
*different* pair of addresses for the modded build than the ones documented
here. Checked against both running processes on 2026-08-15, **all four
addresses are wrong**, and none of them was exercised by any test:

| Claimed | Address | What is actually there |
|---|---|---|
| doc, modded | `0x529AEC` / `0x529AF0` | constant `1229018180` / `1414750028` — ASCII string data (`0x54534F4C` is `"LOST"`) |
| `claw_mem.py`, modded | `0x52A314` / `0x52A318` | constant `-1` |
| `claw_mem.py`, original | `0x53D214` / `0x53D218` | constant `-1` |

Each was sampled while Claw ran several hundred pixels; every one had a span
of exactly 0. (`read_i32` returns `None` on a failed read, not `-1`, so those
are real values, not read errors.)

`CrazyHook.h`, shipped with the 1.4.5.4 repack, explains why no static address
can be right: the viewport is a **member of the plane**, not a global.
`CPlane` holds two `Rect`s, `ScreenA` at `+0x40` and `Screen` at `+0x50`, and
is reached through the game object rather than from a fixed address. The
offsets check out — the header's own `_f_9C`, `_f_A4`, `_f_A8`, `_f_AC` and
`_f_B0` field names land exactly on that arithmetic, and `Name[64]` at `+0xB4`
puts the following `_f_F4` at `+0xF4`.

Reading the camera therefore needs a correct route to the action plane, which
the harness does not currently have: the same `game_ptr + 0x18` →
`action_plane + 0x14` walk that `purge_obstacles` uses is the one that finds
nothing (see the TODO's item 7). Note that per `CPlane`, `+0x14` is
`RelativeY`, a float, not an object list. The camera fields have been removed
from `claw_mem.py` rather than left in place returning `-1`; restore them
alongside the fix for that walk.

### Struct Member Layouts

#### `ObjectA` (Game Actor Structure)
| Field | 1997 Retail (v1.20) | 2015 Modded (v1.4.5.4) | Type | Meaning |
|---|---|---|---|---|
| `X` | `+0x4C` (76) | `+0x5C` (92) | `int32` | Visual rendered X position |
| `Y` | `+0x50` (80) | `+0x60` (96) | `int32` | Visual rendered Y position |
| `_v` | `+0x6C` (108) | `+0x7C` (124) | `ObjectV*` | Virtual method / logic table |
| `AX` | `+0xAC` (172) | `+0xBC` (188) | `int32` | Physics simulation X coordinate |
| `AY` | `+0xB0` (176) | `+0xC0` (192) | `int32` | Physics simulation Y coordinate |
| `BumpFlags` | `+0xD4` (212) | `+0xE4` (228) | `uint32` | Collision bounding mask (`0x10000` = Enemy/Solid) |
| `HitFlags` | `+0xD8` (216) | `+0xE8` (232) | `uint32` | Damage hitbox mask |
| `_Game_` | `+0x0C` (12) | `+0x0C` (12) | `CGame*` | Parent game engine reference |
| `I` | `+0x17C` (380) | `+0x190` (400) | `int32` | **Id of the image Claw is drawn with this frame** — the pose on screen |

`I` is what makes an ANIMATION comparable across the three builds. The Proton
side has no animation names to read, but all three draw from the same
`CLAW.REZ`, so the same image id is the same drawing everywhere: `11-18` is
`STAND.ANI`, `1-10` `WALK.ANI`, `271-282` `JUMP.ANI`, `278/280/281/282`
`FALL.ANI`, `65` `LAND.ANI` and `401` the high-fall pose. OpenClaw prints its
own as `img` in `--telemetry`. Found by dumping `ObjectA` while Claw stood idle
and looking for the field that walks `11..18`, which is `STAND.ANI`'s cycle; the
neighbouring `+0x1A8` and `+0x1AC` hold the frame index and the frame's
remaining time, which is how the field was confirmed rather than guessed.

#### `ObjectV` & `CPlayerData` (Claw Internal State)

**The whole struct is declared in `CrazyHook.h`**, shipped with the 1.4.5.4
repack, and the offsets below are that declaration walked field by field rather
than guessed. The walk is anchored at both ends: it puts `FallHeight` on `0x40`
and `RunningSpeedTime` on `0x114`, which are the two this harness had already
confirmed empirically. It is **identical in both Windows builds** — unlike
`ObjectA`, whose fields shift between them.

| Field | Offset | Type | Meaning |
|---|---|---|---|
| `_p` | `ObjectV + 0x14` (20) | `CPlayerData*` | Player data union |
| `Direction` | `PData + 0x00` (0) | `int32` | 0 = Right, 1 = Left |
| `FallHeight` | `PData + 0x40` (64) | `int32` | Pixels descended in the current fall; drives both landing thresholds |
| `JumpHeight` | `PData + 0x5C` (92) | `int32` | **The ascent so far, live** (0 → apex), not a constant limit |
| `JumpStartY` | `PData + 0x60` (96) | `int32` | `y` the jump left the ground from |
| `JumpPeakY` | `PData + 0x64` (100) | `int32` | **The apex Claw WOULD reach if the jump were cut this frame.** See 4.8 |
| `LiftTime` | `PData + 0xF0` (240) | `int32` | Carry timer — `0` unless Claw is holding something |
| `JumpTime` | `PData + 0x10C` (268) | `int32` | **Rise clock in engine ms**, frozen at the apex |
| `RunningSpeedTime`| `PData + 0x114` (276) | `int32` | Sprint timer: counts down $1500 \to 0\text{ ms}$ |
| `JumpPressTime` | `PData + 0x118` (280) | `int32` | **Hold budget remaining**, counts down from ~233 ms, forced to `0` on release |

##### `JumpTime` was being read at the wrong offset

This table used to put `JumpTime` at `PData + 0xF0` and then, having sampled
that address at 200 Hz through complete flights and found it `0` on every
sample, concluded the field "is not the airtime" and that the Proton side's
airtime could not be made exact. Both halves were wrong. `0xF0` is
**`LiftTime`**, which is `0` unless Claw is carrying something — so the
measurement was right about the address and wrong about which field it was.

`JumpTime` is at **`0x10C`**, and it is exactly what the name says: it counts
the rise in engine milliseconds and freezes on the apex frame. A full standing
jump reads `17, 33, 49, … , 317, 333` and then holds `333` for the entire
descent. Correcting the offset also brought `JumpPressTime` at `0x118` into
view, which is the field TODO item 18 needed.

The other fields on this struct usable as flight markers, all confirmed on the
same traces:

- **`FallHeight`** resets to `0` on the exact frame of the apex, then counts
  the descent in pixels and freezes at its final value on landing. It marks the
  apex to the frame, which no position-derived measure does.
- **`ms_count`** (the global at `MS_COUNT_ADDR`) is the engine's own clock and
  ticks 16-17 ms per frame straight through a jump.

A full standing jump on the original, every sample on which anything changed.
`jump_time` is shown at the corrected `0x10C`; at the old `0xF0` this column
read `0` all the way down, which is what the superseded note above was based on:

```
      t      x      y  jump_time  fall_h   img   ms_count
  2.126    689   4730          0       0    14       1168
  2.210    689   4723         17       0   271       1251   <- leaves ground
  2.512    689   4596        317       0   275       1552
  2.528    689   4596        333       0   278       1568   <- apex, jump_time freezes
  2.545    689   4597        333       1   278       1585
  2.843    689   4729        333     133   280       1885
  2.860    689   4730        333     134    11       1901   <- lands
```

---

## 3. In-RAM Collision Bypass (`--ghost`, OFF by default)

**This is opt-in and off by default.** Pass `--ghost` to `run` or `compare` to
enable it. It is not used by any current measurement.

### Why it is off

It only ever applied to the two Windows builds. OpenClaw's equivalent is the
`--no-enemies` launch flag, which the harness always passes. So the two sides
of every comparison were being treated differently — enemies deleted at load
on one side, enemies present but non-blocking on the other — which is the kind
of asymmetry the README's methodology section warns about.

It also bought nothing measurable. None of the current scenarios meets an
enemy. Measured both ways on `compare run`, three-way, control passing in both:

| Tier 2 (px/s) | Original | Modded | OpenClaw | Control | Parity |
|---|---|---|---|---|---|
| `--ghost` off | 326.0 | 325.4 | 329.6 | -0.6 | +3.6 |
| `--ghost` on | 333.1 | 333.1 | 330.0 | +0.0 | -3.1 |

Both PASS, and the difference between them is inside the run-to-run scatter.
`compare standing-jump` with it off gives control `+0.0 px` on jump height.

Meanwhile it carries two real risks for that nil benefit: it patches opcodes
without verifying them first (so a binary that ever differs would be silently
corrupted, TODO item 8), and it runs `purge_obstacles`, which has never found
the object list and reports `Purged 0` on every run (item 7).

### Correction: no cheat code is ever typed

The harness used to print `Enabling Ghost/Invisibility mode (mpcasper + mpkfa
+ RAM collision bypass)`. It never typed either code — `mpcasper` and `mpkfa`
appeared only in that message and in a comment, never in the input stream.
God Mode and Invisibility were never enabled by the harness at all. What
actually happens is the opcode patching below, and nothing else.

### The collision restriction

Claw is stopped by solid bounding boxes (enemies, crates, barrels) because
`CObjectA::Bump` and `_BlockClaw` restrict forward movement.

### In-memory opcode patching

Writing `0xC3` (`RET`) to the `_BlockClaw` routine entry points in
`/proc/<PID>/mem` lets Claw move through any obstacle:
- **1997 Original `v1.20`**: entry points at `0x421340`, `0x421630`, `0x421a70`.
- **2015 Modded `1.4.5.4`**: entry points at `0x421160`, `0x421450`, `0x421890`.

### None of those writes has ever taken effect (found 2026-08-16)

`ClawProcessReader._open_mem` opens `/proc/<pid>/mem` **`"rb"`**, so every
`write_u32` and `write_bytes` in the class raises inside its own `try` and
returns `False`, which no caller checks. Ghost mode has therefore been a no-op
for its entire existence, as has `purge_obstacles`' half of item 7 — verified
by writing Claw's `Y` through the reader (no effect, `write_u32` returned
`False`) and then through a second handle opened `"r+b"` (Claw teleported and
fell, exactly as intended).

Left as it is deliberately. Opening the file writable would make item 8's
unverified opcode patching *live* for the first time, and item 8 is open
precisely because those patches are unsafe. The measurements in section 4.7
that needed writes used their own `"r+b"` handle.

---

## 4. Physics Architecture & Parity Decisions

### 1. Two-Tier Horizontal Movement
- **Walk Speed (Tier 1)**: `3.57 m/s` = **$268.0\text{ px/s}$**.
- **Sprint Speed (Tier 2)**: `4.41 m/s` = **$331.0\text{ px/s}$**. (Was set to
  `4.60` = $345.0$ px/s citing original telemetry; the telemetry does not
  support it, and the original measures 323-332 px/s. Reverted.)
- **Step Delay**: Exactly **$1.500\text{ s}$** of continuous directional movement required to engage sprint tier. Stopping or turning around resets the timer.
  **Airborne time does not count**: in the original the timer freezes for the
  whole of a jump or a fall and resumes on landing, so the wall-clock delay is
  $1.500\text{ s}$ plus any airtime. OpenClaw currently counts airborne time
  (`PhysicsComponent.cpp`), which is a parity gap in its own right — see
  section 4.6.

### 1b. The Jump Rise Accelerates (measured 2026-08-16)

The original's rise is **not** constant-velocity. Its per-frame ascent over a
full jump, read off the 200 Hz position trace at the engine's 60 Hz:

```
6, 6, 5, 6, 6, 7, 7, 7, 8, 8, 8, 7, 9, 8, 8, 8, 6, 6, 1   (px)
```

$\approx 355\text{ px/s}$ building to $\approx 490$, averaging $423$ over
$134\text{ px}$ in $0.317\text{ s}$. The average is what earlier video work
measured ($419.8\text{ px/s}$), so that figure was never wrong — the profile
was. OpenClaw now ramps to match (`<JumpStartSpeed>`,
`<JumpHoldAcceleration>`, with `MaxJumpSpeed` as the cap).

**Why the profile matters even though the average matched**: at a 150 ms hold
both engines are at the same *height*, 65 px, but the original is travelling
~50 px/s faster. An early release converts that surplus speed into apex, so a
mid-length tap lands higher. This is invisible to any full-jump metric.

The release is proportional too — the original keeps $\approx 0.70$ of Claw's
**current** velocity (measured 0.65/0.70/0.75/0.68 at holds of
100/150/200/250 ms), not a fixed speed. A fixed clamp and a fixed fraction are
indistinguishable while the rise is flat, which is why the old
`<EarlyJumpReleaseSpeed>` looked correct.

**Not a sprite-anchor artefact**: the same trace's fall is clean ballistic,
0 to $765\text{ px/s}$ at $\approx 2300\text{ px/s}^2$.

**Still open** — the original's jump decomposes as **rise 0.317 / hang 0.029 /
fall 0.299 s** and OpenClaw's as **0.30 / ~0 / 0.33**. Its fall is too slow and
it does not hang at the apex, and those two errors used to cancel. TODO 15b.

**The rise figure is now known exactly, and it is 0.333 s, not 0.317**
(section 4.8). `JumpTime` at `PData + 0x10C` is the engine's own rise clock and
freezes on the apex frame; a full standing jump reads **333 ms on both Windows
builds**, with the apex `y` then held for a further 2-3 frames. The 0.317 above
came from locating the apex on the position trace, which places it one 60 Hz
frame early — exactly the uncertainty item 15b flagged when it said "the apex
itself is *still* the uncertain part" and told the brake to be tuned to the
120→130 px segment speed instead. It no longer is uncertain. The rise/fall split
should be re-derived against the engine clock before the brake is tuned further;
the numbers in this paragraph and in section 6 are the older convention and have
not been re-taken.

### 2. Vertical Jump Kinematics
- **Rise Velocity**: `5.60 m/s` = **$420.0\text{ px/s}$** (`MaxJumpSpeed` in `config.xml`).
- **Fall Gravity Scale**: `3.3` = **$2425.5\text{ px/s}^2$** (`<ClawGravityScale>` in `config.xml`), tracking the 1997 engine's measured $2509\text{ px/s}^2$.
- **Max Unconstrained Jump Height**: **$145.0\text{ px}$** (`maxJumpHeight = 145`).

### 3. Head Sensor & Overhead Ceiling Collisions
- **Problem**: When jumping under Level 1 stone doorway/archway tiles ($Y=4596$), OpenClaw was overriding vertical velocity and phasing through the ceiling to $145.0\text{ px}$, whereas the 1997 retail engine bumped Claw's head at $134.0\text{ px}$ and dropped him after $0.656\text{ s}$.
- **Solution**:
  1. Added `FixtureType_HeadSensor` to `Interfaces.h` and created a dedicated top sensor fixture on Claw's dynamic Box2D body in `ClawPhysics.cpp`.
  2. Implemented `PhysicsContactListener` callback for `FixtureType_HeadSensor` hitting `FixtureType_Solid` geometry, invoking `PhysicsComponent::OnCeilingHitSolid()`.
  3. `OnCeilingHitSolid()` immediately sets `m_IgnoreJump = true`, zeros upward speed, and drops vertical velocity to `0`, allowing gravity to take over instantly.
  4. Corrected Claw's bounding box height from `90 px` to `101 px` (now `<ClawBodyHeight>` in `config.xml`) matching the 1997 retail collision geometry.
  5. Fixed `rect2.y` coordinate calculation for case-5 double-attribute tiles in `Util.cpp`.

### 4. Fixed 200 Hz Box2D Timestep Accumulator
- **Problem**: Variable delta-time physics coupled to display refresh rates caused frame-dependent jump trajectories and sub-step truncation errors ($1.2\text{ px}$ overshoot at 60Hz).
- **Solution**: Implemented a fixed $200\text{ Hz}$ ($\Delta t = 5.0\text{ ms}$ exact) timestep accumulator in `ClawPhysics::VOnUpdate`.
- **Benefits**: Exact decimal millisecond alignment with zero floating-point accumulation drift, frame-rate independence, and sub-millimeter parity across all displays (60Hz, 144Hz, 240Hz).

### 5. Short Tap Hop & Early Release Cutoff
- **Design**: When the jump button is released early (tap hop), upward velocity is clamped to **`-3.90`** ($-292.5\text{ px/s}$) in `PhysicsComponent.cpp`, read from `<EarlyJumpReleaseSpeed>`.
- **Superseded as a parity claim (2026-08-16).** This used to say the clamp
  "balances height ($43.2$ px vs $45.0$ px) and airtime within strict platformer
  tolerance". A hold sweep (`hop-sweep`, section 7.3) shows that single point is
  not a like-for-like comparison: **the original has a 45 px minimum jump
  height**, flat for every hold from 20 to 65 ms, while OpenClaw's hop rose
  linearly from zero with no floor at all. The 60 ms tap sits on the original's
  flat floor and on the steepest part of OpenClaw's ramp, so agreeing there was
  a coincidence of the chosen tap length.

### 5b. Minimum Jump Height (`<MinJumpHeight>`, added 2026-08-16)
- **Design**: below a floor of $45\text{ px}$ the jump is driven at
  `maxJumpSpeed` as though the button were still held, and the early-release
  clamp only takes over at a gate one clamp-coast below the floor. The gate is
  derived from `earlyJumpReleaseSpeed` and Claw's gravity, so retuning either
  keeps the apex on the floor.
- **The clamp could not have done this job.** It can only slow Claw, and only
  while he is still rising faster than `earlyJumpReleaseSpeed` — after a
  release, about 19 px of rise. Past that gravity has already brought him under
  it and the branch is a no-op: a 20 ms tap decays $-420 \to 0\text{ px/s}$ at
  $2442\text{ px/s}^2$ with the clamp never firing, apex $41.3\text{ px}$.
- **`m_HeightInAir` cannot measure the ascent** — `ClawPhysics` accumulates it
  inside `if (CanJump() && !GetIgnoreJump())`, and the release sets
  `m_IgnoreJump`, so it freezes exactly when this mechanic starts caring.
  `m_JumpStartY` is anchored on the foot sensor instead, and only while Claw is
  **not already rising**: the sensor still reports ground for the first frames
  of a jump, which read the ascent 8 px short and put the floor at 53.3 px.
- **Parity Result**: flat $45.2\text{ px}$ for every hold from 20 to 65 ms
  against the original's $45.0$, control passing. `compare standing-jump-short`
  height parity $-1.9 \to +0.2\text{ px}$. Full jump unchanged at
  $0.660\text{ s} / 135.5\text{ px}$.
- **Restated since the rise was made to accelerate** (section 1b): the floor is
  now expressed as the apex Claw *would* reach if the jump were cut on this
  frame, and withheld while that falls short of `<MinJumpHeight>`. The earlier
  form precomputed a gate height from a constant rise speed, a derivation the
  ramp would have invalidated.
- **The original does the same thing, and keeps that number in a field**
  (section 4.8). `JumpPeakY` is precisely "the apex Claw would reach if the jump
  were cut on this frame", and its first four frames read `45, 45, 45, 45` —
  so the floor measured here by sweeping holds is visible directly as the flat
  head of the engine's own schedule. The reformulation above turns out to match
  the original's structure rather than merely its output.

### 6. The sprint timer counts GROUNDED time only (measured 2026-08-15)

Read directly out of the original's `RunningSpeedTime` at 200 Hz. The counter
decrements by the frame's milliseconds while Claw runs on the ground, and
**freezes for the whole of any airborne stretch**, resuming on landing. It does
not reset: the tier progress is preserved across a jump.

`run` scenario, Claw walking right off the 64 px ledge at $x \approx 820$
(`t` relative to the first sample, one line per changed value):

```text
      t       x       y    rst
  0.937     812    4730   1050
  0.954     816    4730   1033
  0.971     821    4730   1033   <- steps off, counter freezes
  1.004     830    4734   1033
  1.071     848    4748   1033
  1.155     870    4779   1033
  1.188     875    4794   1033   <- lands
  1.204     879    4794   1016   <- counter resumes
```

The freeze is exactly as long as the airtime, and the game's own millisecond
clock keeps ticking through it (16-17 ms per frame, verified against
`ms_count`), so this is the engine's rule and not a stall or a dropped frame.
The same thing happens over a jump: in `sprint-jump` the counter holds at 482
for the entire $0.63\text{ s}$ arc, $y$ $4754 \to 4609 \to 4694$.

Consequences:

- **Wall-clock delay = $1.500\text{ s}$ + airtime.** On flat ground the original
  steps at $1.482$-$1.499\text{ s}$ (measured on the leftward leg of
  `sprint-turn`, $y$ constant throughout), matching the documented 1500 ms
  `SetRunningSpeedTime` default and the README's video measurement. On the `run`
  scenario's terrain it steps at $1.71$-$1.73\text{ s}$, the difference being the
  $\approx 0.23\text{ s}$ drop off the ledge.
- **OpenClaw used to count airborne time**, so it stepped at its configured
  $1.483\text{ s}$ on the same terrain — the whole of the `run` scenario's
  Sprint Step failure. `runningSpeedTime` itself is correct at 1500 and was not
  retuned to close it. Since `PhysicsComponent.cpp` gained the same freeze
  (gated on the foot sensor, `IsOnGround()`), the metric passes: $1.614\text{ s}$
  against the original's $1.731\text{ s}$, and $1.621$ against $1.699$ on
  `sprint-jump`, both with a passing control.
- **The residual was Claw's foot sensor, not the timer.** It was as wide as his
  body and reached 22 px below his feet, so walking off a ledge it went on
  overlapping the *side* of the block he had left until he had cleared it
  sideways (~18 px, $\approx 0.07\text{ s}$ at walk speed) while he was already
  falling, and on landing it reported ground ~9 px early. Narrowed to
  $\pm 6\text{ px}$ and 12 px tall, centred on the actual contact point (the
  lower body circle reaches 10 px past the nominal body bottom, which is where
  the ground really is). Frozen counter over the same drop went
  $0.146 \to 0.195\text{ s}$ against the original's $0.233$, and Sprint Step
  parity to $-0.047\text{ s}$, inside the control's own $-0.034$.

### 7. Fall and landing poses (measured 2026-08-16)

Which animation Claw is drawn with through a fall is decided by three separate
rules in the original, all of them readable from RAM (`FallHeight` at
`PData+0x40`, the image id at `ObjectA+0x17C`) and all three confirmed against
the disassembly of `CLAW.EXE`:

| Rule | Original | Where |
|---|---|---|
| Fall pose replaces the jump pose | only if the jump reached its full height; a jump released early keeps `JUMP.ANI` for the whole arc | measured, see below |
| High-fall pose (image 401 held) | while falling, once `FallHeight` **> 600** | `0x41a2ad: cmp [FallHeight],0x258 / jle`, then image `0x191` is set |
| Hard landing (`LAND.ANI`) | on landing with `FallHeight` **>= 1000** | `0x41a006: cmp [FallHeight],0x3e8 / jge` |

Measured with `claw-test.py pose-sweep`, which walks the jump-button hold and
prints the image ids each build passes through. Original and modded agree rung
for rung, so the rig resolves it:

```text
   50 ms   271,272,273,274,275                     JUMP.ANI only
  225 ms   271,...,280                             JUMP.ANI only
  250 ms   271,272,273,274,275,278,280,281,282,280 switches to FALL.ANI at the apex
```

- **Both heights are far outside jump range.** A full jump falls 134 px, so
  neither the high-fall pose nor the landing animation can be reached by
  jumping — in the original either. Level 1's start area has only ~510 px of
  headroom, so they were exercised by writing `FallHeight` mid-descent through
  a second, writable `/proc/<pid>/mem` handle: forcing 700 put image 401 on
  screen, forcing 1100 played image 65 on landing, forcing 900 played neither.
- **The hard landing freezes Claw for the animation's 400 ms.** Holding a
  direction across a forced 1100 px landing, `x` does not move from the frame
  image 65 appears until 0.42 s later. OpenClaw's `CanMove()` already refuses
  to move during `land`, so that part needed no change.
- **`QUICKLAND.ANI` was never seen**, in any path measured: short hop, full
  jump, 500 px drop, forced 700, forced 1100, and landings with a direction
  held. It is one frame of image 280 for 25 ms — the same image `FALL.ANI`
  uses — and OpenClaw not playing it appears to be correct rather than a gap.
- **`FALL.ANI` loops back to its SECOND frame**, and that is a per-frame
  command in the ANI data. See below.

### 7b. The ANI frame command field (measured 2026-08-16)

`AniAnimationFrame::unk1` in libwap is a command. The original's fall cycle is
`278, 280,281,282, 280,281,282, ...`: the first frame plays once and never
comes round again, and `282` is on screen for a single 16.7 ms tick despite the
80 ms the file gives it. Both come from the `7` on `FALL.ANI`'s last frame.

Measured by patching the value in the **engine's own frame records** in the
running original — it expands each 20-byte file frame into an 80-byte object
(command at `+0x0C`, image id at `+0x14`, duration at `+0x18`), reached through
its 4-pointer frame table — and watching which image it drew on a 500 px drop:

| Patch | Result |
|---|---|
| baseline, frame 3 = `7` | `278, 280,281,282, 280,281,282, 280` |
| frame 3 → `0` | `278, 280,281,282, 278,280,281,282, 278` — a plain wrap |
| frame 3 → `9` | `278, 280,281,282` and holds 282 for the rest of the fall |
| frame 2 → `7`, frame 3 → `0` | `278, 280,281, 280,281, 280` — the jump moves with the flag |
| frame 1 → `7` | `278, 280` and sticks there — it jumps to itself |

So: **`0` plain, `7` play for one tick then jump to frame 1, `9` hold the last
frame.** Over the whole game's 1143 ANI files the field is `0` on 4455 frames,
`9` on 826 (the last frame of one-shot animations) and `7` on exactly **one** —
Claw's `FALL.ANI`. The remaining handful (`2`, `3`, `5`) are all on frames with
no image at all, in menu transitions and crate breaks, and were not chased.

Two dead ends worth not repeating: the repack does **not** read the loose
`Assets/` tree (its `CLAW.REZ` is a 168-byte stub and the real archive is
`CLAW.FEC`), so editing `Assets/CLAW/ANIS/FALL.ANI` changes nothing; and
patching the ANI file image inside the original's loaded *file buffer* does
nothing either, because the engine has already converted the frames into the
records above.

### 8. The jump-cut schedule, read out of the engine (measured 2026-08-16)

**This closes TODO item 18, and not the way that item expected.** It was opened
because everything left of the jump was smaller than one integer pixel of the
original's `x`/`y` readout, so the next constant tuned would be fitted to
quantisation noise. It proposed two ways underneath that: hunt for a sub-pixel
position field, or recover the sub-pixel statistically. Neither was needed.
**There is no sub-pixel position** — a full dump of `ObjectA` (`0x000`-`0x200`)
and `CPlayerData` (`0x000`-`0x140`) at 200 Hz through a jump ladder shows no
field with finer resolution than `y` itself — but there did not need to be,
because the engine already publishes the number the tuning actually wants.

`JumpPeakY` (`PData + 0x64`) is **the apex Claw would reach if the jump were cut
on this frame**. It is recomputed every frame the button is held and frozen the
frame the release is seen, so its final value *is* the apex, exactly, with no
position differencing, no landing test and no sampling error. `JumpPressTime`
(`PData + 0x118`) is the hold budget remaining: it starts at ~233 ms, decrements
by the frame's milliseconds, and is forced to `0` on release — which converts a
scripted tap, asynchronous to the game's 60 Hz frame, into the hold the engine
actually acted on.

Together they turn the hop ladder from an inference into a readout. The
schedule, in px above the take-off ground, one entry per held frame:

```text
frame     1    2    3    4    5    6    7    8    9   10   11   12   13   14   15
apex     45   45   45   45   49   58   68   78   87   97  107  116  126  136  145
step      -    0    0    0    4    9   10   10    9   10   10    9   10   10    9
```

- **The 45 px minimum-height floor is the first four frames of this schedule**,
  not a separate mechanic bolted on. Section 5b derived it from a hold sweep;
  here it is the literal contents of the field.
- **145 is the ceiling**, matching CrazyHook's documented `MaxJumpHeight`
  exactly. A full jump in Level 1's start clearing reaches only 134 because
  Claw bumps the archway (section 3), so `JumpPeakY` reads 145 while `y` bottoms
  out at 134 — the two disagreeing is the ceiling hit, not an error.
- **After the floor the apex grows ~9.6 px per held frame**, i.e. ~576 px/s of
  hold, in an alternating 9/10/10 pattern that is an integer field advancing on
  a fractional rate.

**The control passes at zero.** Both Windows builds produce the identical
schedule rung for rung, and agree on every hold they share:

| Engine hold (ms) | 83 | 100 | 150 | ~200 | ~233 | 249 |
|---|---|---|---|---|---|---|
| original, apex px | — | 58 | 87 | 116 | 136 | 145 |
| modded, apex px | 49 | 58 | 87 | 116 | 136 | — |

The position-derived measurement never managed a control this clean, because it
was measuring through the quantiser that item 18 was about.

#### What this says about `<EarlyJumpReleaseFactor>`

**The original does not retain a fraction of Claw's velocity.** It looks up an
apex and brakes into it. Item 15 measured "fractions" of 0.83 / 0.86 / 0.75 at
holds of 100/150/200 ms and could not tell the drift from the noise; the drift
was neither — it is what fitting a proportional model to a step schedule
produces. `0.83` was chosen as the value minimising mean absolute error across
the ladder and was explicitly not a claim about a mechanic. It still is not one.

This does **not** mean OpenClaw must copy the schedule literally. It means the
target is now exact, so any model can be scored against it rung by rung instead
of against ±1 px readings on a 6-8 px step.

#### Reading it

`claw_mem.py`'s `read_state` now returns `jump_peak_y`, `jump_press_time` and a
corrected `jump_time`. A jump is delimited by `jump_press_time` going `0` →
non-zero; the apex is `jump_peak_y` on the last frame where it is non-zero.

One caveat from the raw traces: the 200 Hz reader occasionally catches
`JumpPeakY` mid-update and reads one rung 1 px off (`59` for `58` on one jump in
five). Take the schedule from the frame-collapsed trace (`ms_count` changes),
not from raw samples.

### 9. The clearing scenarios, and why every earlier jump number is the ceiling

**Level 1's spawn has an archway over it.** A full jump there tops out at
134 px while the engine's own schedule (section 4.8) reaches 145, so every jump
measurement in this document taken at the spawn is measuring the archway, not
the jump. `standing-jump-clearing` and `hop-sweep-clearing` are the same
scenarios run from **(1752, 4794)**, which has the headroom.

```bash
~/Games/claw-test.py compare standing-jump-clearing
~/Games/claw-test.py hop-sweep --clearing
```

Claw is placed there before the scenario's inputs start: the Windows builds by
writing `ObjectA`'s X/Y (`claw_mem.teleport`), OpenClaw by its `--start-pos X,Y`
flag, which fires the existing `EventData_Teleport_Actor` so the Box2D
transform, the `PositionComponent` and the camera all move together. **One
coordinate serves all three** -- their world pixel frames coincide, verified at
two independent points: Level 1 spawns Claw at (689, 4730) on the original and
(689, 4729.8) on OpenClaw, and teleporting both to (1089, 4730) settles them at
4794 and 4794.1.

`claw_mem.teleport` uses its **own** `"r+b"` handle and leaves `mem_file`
read-only. Making the reader writable would also make `enable_ghost_mode`'s
unverified opcode patching land for the first time (section 3, TODO item 8); a
position write shares none of that risk and should not inherit it.

**Verify a destination, do not assume it.** A full jump there should give
`JumpPeakY` == the actual apex == 145. Teleporting 400 px right of spawn, for
instance, gives 100 px -- worse than where we started.

#### What the clearing changed

| | at spawn | in the clearing |
|---|---|---|
| Original apex | 134.0 px | **145.0 px** |
| Original airtime | 0.652 s | **0.700 s** |
| Original rise (`JumpTime`) | 333 ms | **367 ms** |

**This reconciles the README's video measurement.** That put the original's
airtime at 0.70 s (+-0.017) and this harness kept reporting 0.652, a gap never
explained. The video clip was not taken under the archway; the harness scenario
was. Both were right.

Three-way in the clearing, control passing:

```text
Metric               |  Original |    Modded |  OpenClaw |     Control (mod-orig) |       Parity (oc-orig) | CTRL  | PARITY
Jump Airtime (s)     |     0.700 |     0.698 |     0.698 |       -0.001 s (-0.1%) |       -0.002 s (-0.2%) | OK    | PASS
Jump Height (px)     |     145.0 |     145.0 |     143.2 |        +0.0 px (+0.0%) |        -1.8 px (-1.2%) | OK    | PASS
```

And the unclipped ladder, which is the schedule of section 4.8 rung for rung on
both Windows builds:

```text
Hold (ms) |      original |        modded |      openclaw |
       20 |          45.0 |          45.0 |          44.2 |
       65 |          45.0 |          45.0 |          44.2 |
       80 |          49.0 |          49.0 |          52.7 |
      100 |          58.0 |          58.0 |          64.4 |
      125 |          68.0 |          78.0 |          74.5 |
      150 |          87.0 |          87.0 |          87.8 |
      200 |         116.0 |         116.0 |         113.7 |
      250 |         145.0 |         145.0 |         136.5 |
      350 |         145.0 |         145.0 |         167.1 |
      500 |         145.0 |         145.0 |         136.0 |
```

**The original saturates at 145 and OpenClaw does not saturate at all** --
136.5 / 167.1 / 136.0 across three holds that are all full jumps, a 31 px
spread, with 167 sitting above its own `MaxJumpHeight` of 145. The archway was
clamping all three builds to 134 and hiding it. That is TODO item 21; the mean
still passes, so it is a variance defect that any averaging metric will keep
calling PASS.

---

## 5. The Control, and Why Every Comparison Runs Three Builds

`compare` runs **all three builds** and reports two independent deltas per metric:

| Delta | Meaning |
|---|---|
| **CONTROL** = `modded - original` | Both are the same 1997 engine and the repack changes no movement physics, so this should be ~0. It measures the **rig**, not the game. |
| **PARITY** = `openclaw - original` | The number the project actually cares about. |

A failing control invalidates the parity verdict for that metric, so the two are
reported separately rather than pooled into one PASS/FAIL. The same tolerance is
applied to both: if two builds of the same engine disagree by as much as the
tolerance, the rig is noisier than the difference it is being asked to resolve.

This is the discipline the video harness already had (see the README's
"Methodology validation") and which the first version of this real-time harness
dropped. It has already paid for itself twice:

- An attempt to detect the sprint step by smoothing per-sample `dx/dt` over 5
  samples put the two Windows builds **0.83 s apart**. The parity number it
  produced looked entirely plausible. The control rejected the run.
- The control **cannot** catch a bias shared by both of its members, because
  both are Proton. Two such biases were found and fixed by hand in
  `analyze_telemetry`, both in the sprint-step metric: input latency relative to
  the first sample (~0.22 s native-vs-Proton) and the two engines' sprint
  counters not meaning the same thing (the original's counts grounded time only,
  section 4.6). Anything comparing the native path against the Proton path needs
  checking by argument, not by the control.

### `--skip-control`

Skips the modded run for a faster tuning loop. The verdict is then explicitly
labelled **UNCONTROLLED** and must not be quoted as evidence.

---

## 6. Verified Three-Way Parity Results

Measured 2026-08-15, all on Level 1. Every row below is real harness output.

**The jump results in this section are all taken at Level 1's spawn, which has
an archway over it** (section 4.9). They are correct as recorded, but they
measure a jump capped at 134 px, not the 145 px jump the engine schedules. The
unclipped equivalents are in 4.9; use those for tuning and treat these as the
regression baseline they now are.

### Full Standing Jump under Level 1 Ceiling (`standing-jump`)

Repeatable across runs, and the tightest result of the three.

```text
Metric               |  Original |    Modded |  OpenClaw |     Control (mod-orig) |       Parity (oc-orig) | CTRL  | PARITY
Jump Airtime (s)     |     0.652 |     0.654 |     0.660 |       +0.002 s (+0.3%) |       +0.008 s (+1.2%) | OK    | PASS
Jump Height (px)     |     134.0 |     134.0 |     135.5 |        +0.0 px (+0.0%) |        +1.5 px (+1.1%) | OK    | PASS
>>> CONTROL: PASSED   >>> RESULT: ALL PARITY CHECKS PASSED <<<
```

### Short Tap Hop (`standing-jump-short`)

**Passes, and the pass means nothing.** Two runs of the identical scenario gave
OpenClaw heights of **39.1 px** (FAIL) and **43.1 px** (PASS), while both Windows
builds returned exactly **45.0 px** with a control of `+0.0 px`.

This was read as OpenClaw being timing-sensitive where the original is not.
**The hold sweep of 2026-08-16 says otherwise on both counts.** OpenClaw's
worst spread at a fixed hold is 4 px against the original's 10 px, and each is
exactly one frame of rise (OpenClaw $7.0\text{ ms} \times 0.41\text{ px/ms}$,
the original $16.7\text{ ms} \times 0.58\text{ px/ms}$) — OpenClaw is the
*steadier* of the two. The original looks perfectly repeatable at 60 ms only
because 60 ms lands on its **45 px minimum-height floor**, where a frame of
jitter costs nothing.

So this scenario measures one arbitrary point on two differently-shaped curves.
Use `hop-sweep` (section 7.3) instead; it measures the shape.

**Since `<MinJumpHeight>` was added (section 4.5b), height parity here is
+0.2 px** — 45.2 against 45.0, control `+0.0`.

#### The airtime row: unreadable until 2026-08-16, and it was hiding a failure

It used to return whatever the first hop of the run happened to be, and the
same change came out PASS or FAIL depending on which run you did — three
consecutive runs of the identical scenario gave +0.073 FAIL, +0.022 PASS and
+0.020 PASS, with a control that itself failed on one of them. Two faults and
one property of the game, all measured (TODO item 17):

- **A landing could be called a frame early.** The end test accepted `y` within
  2 px of the ground and the collector's airborne flags carry 3 px of their own,
  so a fall whose last frame landed on 4728 against a 4730 baseline — about one
  hop in eight — closed 16.7 ms early. Now `GROUND_EPS_PX` (1.0 px), which is
  above OpenClaw's 0.3 px float settle and well under the 5-8 px either engine
  covers in the last frame of a fall.
- **The two sides were timed differently.** Take-off was detected at
  `ground_y - 4.0` and then timed from the sample *before* that. The original
  covers 7 px in its first 60 Hz frame and detected at once; OpenClaw covers
  3.6 px in its first ~143 Hz frame and detected on the second. The
  previous-sample anchor then walked back 4-5 ms on Proton but a whole ~7 ms
  frame on OpenClaw. The two errors cancelled on OpenClaw and did not on
  Proton, leaving every Proton airtime 4-5 ms long. Both ends now use the same
  ground test and time from the detecting sample.
- **The rest is the game.** The scripted tap is asynchronous to the game's
  frame, so the release lands on one rise frame or the next and the hop comes
  out a whole frame longer or shorter. Sixteen recorded hops span
  0.319-0.352 s in clusters one frame apart, against a 0.030 s tolerance, and
  the analysis matches the raw position trace exactly on every one. No clock
  fixes that: the scenario now does **six hops**, spaced unevenly by ~5.5 ms
  steps so the tap walks the phase rather than locking to it, and the metric is
  their mean. The individual hops print under the table so a locked run cannot
  masquerade as a precise one.

The row now says the same thing every time, and what it says is FAIL. Six
consecutive comparisons, control passing on all six:

```text
|   | Original | Modded | OpenClaw | Control | Parity | verdict |
| 1 |    0.339 |  0.341 |    0.381 |  +0.002 | +0.042 | FAIL    |
| 2 |    0.349 |  0.340 |    0.379 |  -0.009 | +0.030 | FAIL    |
| 3 |    0.337 |  0.339 |    0.383 |  +0.002 | +0.046 | FAIL    |
| 4 |    0.338 |  0.333 |    0.379 |  -0.005 | +0.041 | FAIL    |
| 5 |    0.325 |  0.339 |    0.381 |  +0.015 | +0.056 | FAIL    |
| 6 |    0.333 |  0.340 |    0.380 |  +0.007 | +0.047 | FAIL    |
```

That ~+0.04 s is the short-hop end of the rise/hang/fall split (TODO item 15b):
OpenClaw does not hang at the apex and its fall is too slow, and on a hop this
short the two errors do not cancel the way they do on a full jump.

### Horizontal Movement (`run`)

**Both metrics failed here until 2026-08-15, and both now pass** — the run below
is after the three fixes described under the table.

```text
Metric               |  Original |    Modded |  OpenClaw |     Control (mod-orig) |       Parity (oc-orig) | CTRL  | PARITY
Tier 1 Speed (px/s)  |     269.4 |     267.3 |     268.7 |      -2.1 px/s (-0.8%) |      -0.7 px/s (-0.3%) | OK    | PASS
Tier 2 Speed (px/s)  |     330.6 |     326.1 |     330.4 |      -4.5 px/s (-1.4%) |      -0.2 px/s (-0.1%) | OK    | PASS
Sprint Step (s)      |     1.717 |     1.683 |     1.670 |       -0.034 s (-2.0%) |       -0.047 s (-2.7%) | OK    | PASS
>>> CONTROL: PASSED   >>> RESULT: ALL PARITY CHECKS PASSED <<<
```

**Tier 2 was set wrong.** It read **345.2 px/s** against the original's
330.7–331.8 (control agreeing to 0.1–1.1%, and corroborating the README's
independent video measurement of 330–332 px/s exactly). `RunningSpeed` had been
set to **4.60** by commit `2806f82` on the stated basis of "original 1997 engine
telemetry"; the telemetry did not support it. Reverted to **4.41 (331 px/s)**,
which matches both measurement methods.

**The sprint step was early, and `runningSpeedTime` was not the reason.**
OpenClaw stepped at 1.483 s (its configured `runningSpeedTime` of 1500 ms), both
Windows builds at ~1.72 s, confirmed by two independent detection methods
agreeing to 0.02 s (the engine sprint counter and displacement-over-a-time-window
crossing the tier midpoint). This looked like a contradiction of the README's
"1.500 s to the millisecond" video finding; it is not. **The original's timer
counts grounded time only** (section 4.6), and this scenario drops Claw 64 px
off a ledge partway through, which costs it ~0.23 s of frozen counter. On flat
ground the original steps at 1.482-1.499 s. Both numbers were right all along;
the missing mechanic was the airborne freeze, not a different step target.
OpenClaw got the freeze (1.483 → 1.614 s), and then a tighter foot sensor so it
leaves a ledge when the original does (1.614 → 1.670 s).

---

## 7. Using the Testing Agent (`claw-test.py`)

### 1. Run a Single Test Scenario
```bash
# Test OpenClaw
~/Games/claw-test.py run standing-jump --target openclaw

# Test 1997 Original Retail
~/Games/claw-test.py run standing-jump --target original

# Test 2015 Modded Repack
~/Games/claw-test.py run standing-jump --target modded
```

### 2. Three-Way Differential Parity Check
```bash
# Runs original, modded and openclaw, and reports the control alongside parity:
~/Games/claw-test.py compare standing-jump
~/Games/claw-test.py compare standing-jump-clearing   # unclipped, see 4.9
~/Games/claw-test.py compare standing-jump-short
~/Games/claw-test.py compare run
~/Games/claw-test.py compare sprint-turn
~/Games/claw-test.py compare sprint-jump

# Faster loop while tuning, at the cost of the control (see section 5):
~/Games/claw-test.py compare run --skip-control
```

Each build takes roughly 25-40 s (Proton launch, level load, scenario, cleanup),
so a full three-way comparison is about 2 minutes.

### 3. Hop Height vs Jump Hold (`hop-sweep`)

Sweeps the jump-button hold duration and reports the resulting apex height, so
the *shape* of a build's jump-cut curve is measured rather than one point on it.
Added 2026-08-16 for TODO item 6, where a single 60 ms tap had been mistaken for
a like-for-like comparison.

```bash
# All three builds, default 12-rung ladder from 20 ms to 500 ms:
~/Games/claw-test.py hop-sweep

# One build, two passes of the ladder, to separate curve shape from scatter:
~/Games/claw-test.py hop-sweep --target openclaw --passes 2

# Custom ladder, e.g. to bracket a suspected floor:
~/Games/claw-test.py hop-sweep --target original --holds 20,40,60,80,100

# In the open clearing, so rungs past 134 px are not capped by the archway:
~/Games/claw-test.py hop-sweep --clearing
```

**Use `--clearing` for any ladder whose top rungs reach past 134 px.** At the
level spawn every hold from 250 ms up returns the same 134, because that is the
archway rather than the jump; in the clearing the original resolves them as a
flat 145, which is the top of its schedule. See section 4.9.

Every hop in a sweep happens **in one launch**. Relaunching per data point would
cost a Proton startup each and would confound hold duration with run-to-run
variation, which is the thing being measured. Each tap is tagged with the index
of the next telemetry sample to arrive, not a wall-clock time: the two sides do
not share a timebase (OpenClaw stamps SDL ticks since its own process start, the
Proton collector stamps unix epoch), so a sample index is the only mark that can
be placed on both traces. Jumps are then paired to taps within a 0.6 s window,
generous enough for the ~0.22 s native-vs-Proton input latency and far inside
the 1.4 s between hops.

The `--passes 2` spread column is the determinism measure: same binary, same
scripted input, repeated. Expect roughly one frame of rise (section 4.5).

**On the Proton side the pairing and the apex are now both avoidable.** The
tap-to-jump window and the apex-from-position readings above are inferences that
section 4.8 makes unnecessary: `press_ms` delimits the jump and reports the hold
the engine actually acted on, and `peak_y` gives the apex exactly. The sweep
still drives the ladder the same way — the scripted tap is still asynchronous to
the game's 60 Hz frame, and that is a property of the input path, not of the
measurement — but the *x*-axis of the resulting curve should be the engine-side
hold rather than the requested one, since those differ by up to a frame. The
sweep's own reporting has not been reworked to use them yet.

### 4. Airborne Pose vs Jump Hold (`pose-sweep`)

The same ladder as `hop-sweep`, reporting the **image ids** each build passes
through instead of the apex it reached. Added 2026-08-16 for TODO item 16.

```bash
~/Games/claw-test.py pose-sweep
~/Games/claw-test.py pose-sweep --holds 50,150,225,250,350,500
```

This is what makes an animation difference measurable without video. The image
id is read from `ObjectA` on the Proton side and printed by `--telemetry` on
OpenClaw's, and all three builds draw from the same `CLAW.REZ`, so the numbers
compare directly (section 2). Standing and walking frames are stripped from each
row, leaving the airborne sequence. See section 4.7 for what it found.

### 5. Telemetry Artifacts
Telemetry data is automatically recorded to disk per run:
- **JSON Time-Series**: `~/Games/claw-telemetry/<scenario>/<target>.json`
- **CSV Time-Series**: `~/Games/claw-telemetry/<scenario>/<target>.csv` (columns: `t,x,y,vx,vy,cmd_x,cmd_y,sprint_ms,jumping,falling,img,anim,fall_h,peak_y,press_ms,rise_ms`)

`img` is the image id being drawn and is comparable across all three builds;
`anim` is the animation's name and is OpenClaw-only (`-` on the Proton side,
which has no name to read); `fall_h` is the engine's own accumulated descent,
`FallHeight` on the Proton side and `GetFallHeight()` on OpenClaw's.

`vx`/`vy` are a real velocity on both sides: the Box2D body velocity for
OpenClaw, a finite difference of position for the Proton targets. They are
therefore comparable between builds.

`peak_y`/`press_ms`/`rise_ms` are **Proton-only** and are the jump read from
inside the engine rather than inferred from the trace: `JumpPeakY`,
`JumpPressTime` and `JumpTime` (section 4.8). They are `0` for OpenClaw, which
has no equivalent to any of the three. Where `x`/`y` are quantised to whole
pixels and an airtime has to be bracketed by a take-off and a landing test,
these are exact — which is what closed TODO item 18. A jump is delimited by
`press_ms` going `0` → non-zero, and its apex is the last non-zero `peak_y`.

`cmd_x`/`cmd_y` are OpenClaw-only and are **not** a velocity: they are
`PhysicsComponent::m_CurrentSpeed`, the controller's movement intent, whose `x`
the engine only ever reads for its sign (`PhysicsComponent.cpp` picks
`±runSpeed` from it). Zero for the Proton targets, which have no equivalent.
Before this split, `vx`/`vy` carried that intent, so the two sides of the CSV
were measuring different things.
