#!/usr/bin/env python3
"""Unified Real-Time Parity Test Agent for OpenClaw vs Original/Modded Claw.

Features:
  - Real-time telemetry: RAM inspection (/proc/PID/mem) for Proton & stdout pipe for OpenClaw.
  - Automated scenario execution: deterministic uinput key sequences.
  - Instant kinematic metric extraction: speed tiers, jump airtime, apex height, acceleration.
  - Differential parity checks with automated PASS/FAIL assertions.
  - Live interactive dashboard mode.

No video recording, no ffmpeg slicing, sub-millisecond feedback loop.
"""

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
from typing import Dict, List, Optional, Tuple

import evdev
from evdev import UInput, ecodes as e

# Import the direct RAM reader
from claw_mem import ClawProcessReader, find_claw_pid

GAMES_DIR = os.path.expanduser("~/Games")
OPENCLAW_DIR = os.path.join(GAMES_DIR, "OpenClaw")
OPENCLAW_BIN = os.path.join(OPENCLAW_DIR, "Build_Release", "openclaw")
CLAW_RUN_SH = os.path.join(GAMES_DIR, "claw-run.sh")

# How close to the ground baseline counts as standing on it, in world pixels.
# Used to close a jump. See the landing test in analyze_telemetry for why it is
# neither zero nor the 2-3 px that used to be assumed here and there.
GROUND_EPS_PX = 1.0

# Action -> Key mappings
KEYMAPS = {
    "openclaw": {
        "left": e.KEY_LEFT, "right": e.KEY_RIGHT, "up": e.KEY_UP, "down": e.KEY_DOWN,
        "jump": e.KEY_SPACE, "attack": e.KEY_LEFTCTRL,
        "enter": e.KEY_ENTER, "esc": e.KEY_ESC, "space": e.KEY_SPACE,
    },
    "original": {
        "left": e.KEY_LEFT, "right": e.KEY_RIGHT, "up": e.KEY_UP, "down": e.KEY_DOWN,
        "jump": e.KEY_SPACE, "attack": e.KEY_LEFTCTRL,
        "enter": e.KEY_ENTER, "esc": e.KEY_ESC, "space": e.KEY_SPACE,
    },
    "modded": {
        "left": e.KEY_LEFT, "right": e.KEY_RIGHT, "up": e.KEY_UP, "down": e.KEY_DOWN,
        "jump": e.KEY_SPACE, "attack": e.KEY_LEFTCTRL,
        "enter": e.KEY_ENTER, "esc": e.KEY_ESC, "space": e.KEY_SPACE,
    },
}

# The jump-button hold durations the hop sweep walks, in milliseconds.
#
# Chosen to straddle every quantum in the chain, of which OpenClaw has two and
# they do not divide each other:
#
#   original   60 Hz, 16.7 ms. One rate: input, logic and render together.
#   openclaw   ~143 Hz, 7.0 ms (vsync on this 144 Hz panel; measured, median
#              dt over six saved telemetry runs). This is the rate of
#              SDL_PollEvent -- so of SEEING the key release -- and of
#              PhysicsComponent::VOnUpdate, which holds the early-release
#              clamp.
#              200 Hz, 5.0 ms exact. Box2D's fixed timestep, run from an
#              accumulator in ClawPhysics::VOnUpdate (2bcc5a0), so the number
#              of physics steps taken per frame alternates 1/2 depending on
#              the accumulator's carried remainder.
#
# A ladder this fine resolves whether hop height moves in quantum-sized steps
# or continuously. The top of the ladder is past the point where the jump is
# no longer "early released" at all, which gives the full-jump height as the
# ceiling on the same axis.
HOP_SWEEP_HOLDS_MS = [20, 35, 50, 65, 80, 100, 125, 150, 200, 250, 350, 500]

def build_hop_sweep(holds_ms: List[int] = None, passes: int = 1) -> List[Tuple]:
    """Steps for the hop sweep: one hop per hold duration, `passes` times over.

    Every hop happens in a single game launch. Relaunching per data point would
    cost ~15 s of Proton startup each and, worse, would confound hold duration
    with run-to-run variation -- which is the very thing being measured.
    """
    holds_ms = holds_ms or HOP_SWEEP_HOLDS_MS
    steps = [(0.5, "wait", None)]
    for _ in range(passes):
        for ms in holds_ms:
            # 1.2 s of settle after release, matching standing-jump: the full
            # jump is 0.70 s of airtime, so Claw is stationary well before the
            # next hop starts.
            steps.append((0.0, "tap", "jump", ms / 1000.0))
            steps.append((1.2, "wait", None))
    return steps

# Test scenarios tailored for Level 1 clearing area (delay_before, action, key)
# A "tap" step may carry a fourth element, the hold duration in seconds; without
# it the VirtualKeyboard default (60 ms) applies.
SCENARIOS = {
    "run": [
        (0.5, "wait", None),
        (0.0, "down", "right"),
        (2.5, "wait", None),     # sprint right across the open clearing
        (0.0, "up", "right"),
        (0.5, "wait", None),
    ],
    "standing-jump": [
        (0.5, "wait", None),
        (0.0, "down", "jump"),
        (0.5, "wait", None),     # hold jump
        (0.0, "up", "jump"),
        (1.2, "wait", None),     # land and settle completely
        (0.0, "down", "jump"),
        (0.5, "wait", None),
        (0.0, "up", "jump"),
        (1.2, "wait", None),
    ],
    # Six hops, not two, and deliberately unevenly spaced.
    #
    # The short hop is the one scenario whose airtime is decided by where the
    # scripted tap falls inside the game's frame: the release lands on one rise
    # frame or the next, and the hop comes out a whole 16.7 ms longer or
    # shorter. 16 recorded hops of this scenario span 0.319-0.352 s in two
    # clusters, against a 0.030 s tolerance, so a verdict taken from one hop is
    # a coin toss.
    #
    # Averaging only helps if the hops sample different phases, and at a fixed
    # 1.0 s cadence they need not: one measured run put all six of the
    # original's hops in the same cluster (spread 0.002 s), which looks
    # precise and is simply locked. The waits below step by ~5.5 ms, a third of
    # a 60 Hz frame, so the tap walks the phase across the run instead.
    #
    # Claw does not move horizontally here, so the hop count is limited only by
    # patience.
    "standing-jump-short": [
        (0.5, "wait", None),
        (0.0, "tap", "jump"),     # tap for short hop
        (1.000, "wait", None),
        (0.0, "tap", "jump"),
        (1.006, "wait", None),
        (0.0, "tap", "jump"),
        (1.011, "wait", None),
        (0.0, "tap", "jump"),
        (1.017, "wait", None),
        (0.0, "tap", "jump"),
        (1.022, "wait", None),
        (0.0, "tap", "jump"),
        (1.028, "wait", None),
    ],
    "sprint-jump": [
        (0.5, "wait", None),
        (0.0, "down", "right"),
        (1.8, "wait", None),     # sprint past 1.500s speed step into clearing
        (0.0, "down", "jump"),
        (0.4, "wait", None),     # jump in open clearing
        (0.0, "up", "jump"),
        (1.0, "wait", None),
        (0.0, "up", "right"),
        (0.5, "wait", None),
    ],
    "sprint-turn": [
        (0.5, "wait", None),
        (0.0, "down", "right"),
        (2.0, "wait", None),     # sprint right into clearing
        (0.0, "up", "right"),
        (0.0, "down", "left"),
        (2.0, "wait", None),     # reverse and sprint left back
        (0.0, "up", "left"),
        (0.5, "wait", None),
    ],
    "hop-sweep": build_hop_sweep(),
    # The clearing variants. Same steps as the scenarios above -- the only
    # difference is the SCENARIO_START_POS entry that puts Claw somewhere with
    # the headroom for an unclipped jump.
    "standing-jump-clearing": [
        (0.5, "wait", None),
        (0.0, "down", "jump"),
        (0.5, "wait", None),
        (0.0, "up", "jump"),
        (1.2, "wait", None),
        (0.0, "down", "jump"),
        (0.5, "wait", None),
        (0.0, "up", "jump"),
        (1.2, "wait", None),
    ],
    "hop-sweep-clearing": build_hop_sweep(),
    "sprint-pause": [
        (0.5, "wait", None),
        (0.0, "down", "right"),
        (1.8, "wait", None),
        (0.0, "up", "right"),
        (0.4, "wait", None),     # 400ms pause
        (0.0, "down", "right"),
        (1.5, "wait", None),
        (0.0, "up", "right"),
        (0.5, "wait", None),
    ],
}

# Where a scenario starts, in world pixels, when that is not Level 1's spawn.
#
# All three builds share one coordinate frame, so a single pair drives all of
# them: Level 1 spawns Claw at (689, 4730) on the original and (689, 4729.8) on
# OpenClaw, and teleporting both to (1089, 4730) settles them at 4794 and
# 4794.1 respectively. The Windows builds are moved by writing ObjectA's X/Y
# (claw_mem.teleport), OpenClaw by its --start-pos flag, which fires the
# existing EventData_Teleport_Actor.
#
# Why this exists: Level 1's start clearing has an archway that caps a full
# jump at 134 px, against the 145 the engine's own schedule reaches
# (REALTIME_HARNESS.md section 4.8). Every jump measurement so far was taken
# under it, so none of them saw an unclipped jump.
#
# VERIFY A DESTINATION BEFORE TRUSTING IT. A full jump there should give
# JumpPeakY == the actual apex == 145. If the actual apex comes in lower, that
# spot has a ceiling too -- teleporting 400 px right of spawn, for instance,
# gives 100 px, which is worse than where we started.
CLEARING_POS = (1752, 4794)

SCENARIO_START_POS = {
    "standing-jump-clearing": CLEARING_POS,
    "hop-sweep-clearing": CLEARING_POS,
}

class TelemetrySample:
    def __init__(self, t: float, x: float, y: float, vx: float = 0.0, vy: float = 0.0,
                 sprint_ms: int = 0, jumping: bool = False, falling: bool = False,
                 cmd_x: float = 0.0, cmd_y: float = 0.0,
                 img: int = -1, anim: str = "-", fall_h: float = 0.0,
                 peak_y: float = 0.0, press_ms: int = 0, rise_ms: int = 0):
        self.t = t
        self.x = x
        self.y = y
        # vx/vy are always a real velocity: the Box2D body velocity for OpenClaw,
        # a finite difference of position for the Proton targets.
        self.vx = vx
        self.vy = vy
        self.sprint_ms = sprint_ms
        self.jumping = jumping
        self.falling = falling
        # OpenClaw only: the controller's movement intent, which is not a velocity.
        # Zero for the Proton targets, which have no equivalent.
        self.cmd_x = cmd_x
        self.cmd_y = cmd_y
        # The pose on screen. `img` is the id of the image being drawn and is
        # the one field that means the same thing on all three builds, since
        # all three draw from the same CLAW.REZ. `anim` is the animation's
        # name, which only OpenClaw can report; `fall_h` is the descent the
        # engine has accumulated, which drives the high-fall and hard-landing
        # poses on both sides.
        self.img = img
        self.anim = anim
        self.fall_h = fall_h
        # Proton-only, and the jump measured from inside the engine rather than
        # inferred from this trace (REALTIME_HARNESS.md section 4.8):
        #   peak_y    JumpPeakY -- the apex Claw WOULD reach if the jump were
        #             cut on this frame, frozen at release, so its last non-zero
        #             value is the apex exactly
        #   press_ms  JumpPressTime -- hold budget remaining, ~233 ms down to 0,
        #             zeroed on the frame the release is SEEN. A jump is
        #             delimited by this going 0 -> non-zero.
        #   rise_ms   JumpTime -- the rise clock in engine ms, frozen at the apex
        # Zero for OpenClaw, which has no equivalent to any of the three. These
        # are exact where x/y are quantised to whole pixels, which is what
        # closed TODO item 18.
        self.peak_y = peak_y
        self.press_ms = press_ms
        self.rise_ms = rise_ms

    def to_dict(self):
        return {
            "t": round(self.t, 3), "x": round(self.x, 1), "y": round(self.y, 1),
            "vx": round(self.vx, 1), "vy": round(self.vy, 1),
            "cmd_x": round(self.cmd_x, 1), "cmd_y": round(self.cmd_y, 1),
            "sprint_ms": self.sprint_ms,
            "jumping": self.jumping, "falling": self.falling,
            "img": self.img, "anim": self.anim, "fall_h": round(self.fall_h, 1),
            "peak_y": round(self.peak_y, 1), "press_ms": self.press_ms,
            "rise_ms": self.rise_ms
        }

class VirtualKeyboard:
    def __init__(self):
        all_keys = [e.KEY_LEFT, e.KEY_RIGHT, e.KEY_UP, e.KEY_DOWN, e.KEY_SPACE,
                    e.KEY_LEFTCTRL, e.KEY_LEFTALT, e.KEY_LEFTSHIFT, e.KEY_ENTER, e.KEY_ESC]
        for c in range(ord('a'), ord('z') + 1):
            all_keys.append(getattr(e, "KEY_" + chr(c).upper()))
        self.ui = UInput({e.EV_KEY: all_keys}, name="claw-test-driver")
        time.sleep(0.1)

    def press(self, code: int):
        self.ui.write(e.EV_KEY, code, 1)
        self.ui.syn()

    def release(self, code: int):
        self.ui.write(e.EV_KEY, code, 0)
        self.ui.syn()

    def tap(self, code: int, hold_s: float = 0.06):
        self.press(code)
        time.sleep(hold_s)
        self.release(code)

    def release_all(self):
        # safety release common keys
        for k in [e.KEY_LEFT, e.KEY_RIGHT, e.KEY_UP, e.KEY_DOWN, e.KEY_SPACE, e.KEY_LEFTCTRL]:
            self.release(k)

    def close(self):
        self.release_all()
        self.ui.close()

def focus_game_window(target: str):
    """Focuses the game window under sway."""
    try:
        if target == "openclaw":
            subprocess.run(["swaymsg", '[class="openclaw"] focus'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            subprocess.run(["swaymsg", '[class="steam_app_0"] focus'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass

def run_openclaw_collector(proc: subprocess.Popen, samples: List[TelemetrySample], stop_flag: List[bool]):
    """Reads stdout lines from OpenClaw --telemetry."""
    for line in iter(proc.stdout.readline, ""):
        if not line:
            break
        line = line.strip()
        if line.startswith('{"telemetry":true'):
            try:
                data = json.loads(line)
                samples.append(TelemetrySample(
                    t=data["t"] / 1000.0,
                    x=data["x"],
                    y=data["y"],
                    vx=data["vx"],
                    vy=data["vy"],
                    sprint_ms=data.get("sprint_ms", 0),
                    jumping=data.get("jumping", False),
                    falling=data.get("falling", False),
                    cmd_x=data.get("cmd_x", 0.0),
                    cmd_y=data.get("cmd_y", 0.0),
                    img=data.get("img", -1),
                    anim=data.get("anim", "-"),
                    fall_h=data.get("fall_h", 0.0)
                ))
            except Exception:
                pass
        if stop_flag[0]:
            break

def run_proton_collector(reader: ClawProcessReader, samples: List[TelemetrySample], stop_flag: List[bool]):
    """Polls RAM of CLAW.EXE at high frequency (~200 Hz)."""
    last_x = None
    last_y = None
    last_change_t = None
    current_vx = 0.0
    current_vy = 0.0
    ground_y = None

    while not stop_flag[0]:
        st = reader.read_state()
        now = time.time()
        if st and st["x"] is not None:
            cur_x = float(st["x"])
            cur_y = float(st["y"])

            if last_x is None:
                last_x = cur_x
                last_y = cur_y
                last_change_t = now
                ground_y = cur_y
            elif cur_x != last_x or cur_y != last_y:
                dt = now - last_change_t
                if dt > 0.005:
                    current_vx = (cur_x - last_x) / dt
                    current_vy = (cur_y - last_y) / dt
                last_x = cur_x
                last_y = cur_y
                last_change_t = now

            if ground_y is None:
                ground_y = cur_y
            elif abs(current_vy) < 15.0 and cur_y >= ground_y - 2.0:
                ground_y = cur_y

            is_airborne = (cur_y < ground_y - 3.0)
            is_jumping = is_airborne and (current_vy <= 20.0)
            is_falling = is_airborne and (current_vy > 20.0)

            samples.append(TelemetrySample(
                t=st["timestamp"],
                x=cur_x,
                y=cur_y,
                vx=current_vx,
                vy=current_vy,
                sprint_ms=st.get("running_speed_time") or 0,
                jumping=is_jumping,
                falling=is_falling,
                img=st.get("image") if st.get("image") is not None else -1,
                fall_h=float(st.get("fall_height") or 0),
                peak_y=float(st.get("jump_peak_y") or 0),
                press_ms=st.get("jump_press_time") or 0,
                rise_ms=st.get("jump_time") or 0
            ))
        time.sleep(0.004)

def _windowed_speed_series(frames: List[TelemetrySample], win: float) -> List[Tuple[float, float]]:
    """Horizontal speed as displacement over a fixed time window.

    Returns (window_start_t, px/s). Robust where per-sample dx/dt is not: the
    Proton targets expose integer pixel coordinates read on a jittery poll, so
    a single sample pair can imply an absurd speed, while a 0.2 s displacement
    cannot.
    """
    series = []
    j = 0
    for i, f in enumerate(frames):
        target_t = f.t + win
        if j < i:
            j = i
        while j < len(frames) and frames[j].t < target_t:
            j += 1
        if j >= len(frames):
            break
        dt = frames[j].t - f.t
        if dt > 0:
            series.append((f.t, abs(frames[j].x - f.x) / dt))
    return series

def analyze_telemetry(samples: List[TelemetrySample], min_jump_height: float = 15.0) -> Dict:
    """Computes high-level kinematic metrics from sample trajectory."""
    if len(samples) < 5:
        return {"error": "Not enough samples recorded"}

    # Normalize time to start at 0
    t0 = samples[0].t
    for s in samples:
        s.t -= t0

    # Calculate filtered horizontal speed when moving across distinct frames
    speeds_tier1 = []
    speeds_tier2 = []
    tier_step_time = None
    move_start_time = None

    # Track distinct frame transitions
    distinct_frames = []
    for s in samples:
        if not distinct_frames or s.x != distinct_frames[-1].x or s.y != distinct_frames[-1].y:
            distinct_frames.append(s)

    moving = []  # (t, speed) for every frame Claw was actually moving on
    for i in range(1, len(distinct_frames)):
        f = distinct_frames[i]
        prev_f = distinct_frames[i-1]
        dt = f.t - prev_f.t
        dx = f.x - prev_f.x
        if dt > 0.005 and abs(dx) > 0:
            speed = abs(dx) / dt
            if speed > 50:  # actively moving
                if move_start_time is None:
                    move_start_time = prev_f.t
                moving.append((f.t, speed))
                # Check sprint tier: OpenClaw counts 0 -> 1500, Original counts 1500 -> 0
                is_sprint = (f.sprint_ms >= 1500) or (f.sprint_ms == 0 and prev_f.sprint_ms <= 100)
                if not is_sprint:
                    speeds_tier1.append(speed)
                else:
                    if tier_step_time is None:
                        tier_step_time = f.t
                    speeds_tier2.append(speed)

    # Sprint step delay, measured FROM THE SPEED DATA rather than from either
    # engine's sprint counter, and relative to when Claw actually started moving.
    #
    # Two separate biases make the obvious implementations wrong, and the modded
    # control cannot catch either of them because both its members are Proton and
    # so both carry the same offset:
    #
    #  1. Time from the first telemetry sample includes the input latency of the
    #     path under test. Native and Proton differ by ~0.22 s, which is 15% of
    #     the 1.500 s being measured. Hence: relative to move_start_time.
    #  2. The engines' counters do not mean the same thing. OpenClaw's runs
    #     0 -> 1500 and counts every millisecond of held direction; the
    #     original's counts 1500 -> 0 and counts only GROUNDED time -- it
    #     freezes for the whole of any jump or fall and resumes on landing
    #     (measured; see the README's "Sprint timer" section). On this level's
    #     terrain the run scenario drops Claw 64 px off a ledge, so the
    #     original's counter reaches 0 at ~1.72 s of wall clock while having
    #     counted 1.500 s. Reading the step off either counter would therefore
    #     compare two different quantities. Hence: off the measured speed, which
    #     is the player-visible step and is what the video rig measured too.
    #
    # The step is the first point where speed crosses the midpoint between the
    # two tier means. Speed here is DISPLACEMENT OVER A FIXED TIME WINDOW, not
    # per-sample dx/dt: the Proton side reads integer positions on a jittery
    # 200 Hz poll, so adjacent-sample speeds are far too noisy to threshold. An
    # earlier attempt smoothed per-sample speeds over 5 samples and put the two
    # Windows builds 0.83 s apart, which the control correctly rejected. Over a
    # 0.2 s window Claw covers ~54 px, so integer quantisation costs under 2%.
    tier_step_delay = None
    if speeds_tier1 and speeds_tier2 and move_start_time is not None:
        v1 = sum(speeds_tier1) / len(speeds_tier1)
        v2 = sum(speeds_tier2) / len(speeds_tier2)
        if v2 > v1 * 1.02:  # a step has to actually exist to be timed
            threshold = (v1 + v2) / 2.0
            win = 0.2
            series = _windowed_speed_series(distinct_frames, win)
            for t, speed in series:
                # Attribute the window's speed to its midpoint, otherwise the
                # crossing is reported a whole window early.
                if t + win / 2.0 <= move_start_time:
                    continue
                if speed >= threshold:
                    tier_step_delay = (t + win / 2.0) - move_start_time
                    break

    # Jump tracking over all recorded samples based on ground Y baseline and apex displacement
    jumps = []
    in_jump = False
    jump_start_t = 0.0
    jump_start_y = samples[0].y
    ground_y = samples[0].y
    jump_min_y = samples[0].y

    for i in range(1, len(samples)):
        s = samples[i]

        if not in_jump:
            if s.y >= ground_y - 2.0 and abs(s.vy) < 20.0:
                ground_y = s.y
            # Take off on the first sample that has actually LEFT the ground,
            # and time the jump from that sample.
            #
            # This used to detect at `ground_y - 4.0` and then anchor on the
            # sample BEFORE the detecting one. Both parts were wrong, by
            # different amounts on the two sides of the comparison:
            #
            #  - The 4.0 px threshold is larger than OpenClaw's first airborne
            #    frame. At ~143 Hz it clears 3.6 px in that frame, so detection
            #    slipped to the second one; the original covers 7 px in its
            #    first 60 Hz frame and detected immediately.
            #  - The previous-sample anchor then walked back one sample, which
            #    is a 4-5 ms poll on the Proton side but a whole ~7 ms frame on
            #    OpenClaw's.
            #
            # So on OpenClaw the two errors cancelled and on Proton they did
            # not, leaving every Proton airtime 4-5 ms long -- by luck, not by
            # design, since either error could stop compensating on a trace
            # whose first frame happens to fall the other side of 4 px.
            #
            # GROUND_EPS_PX is the same "is he on the ground" test the landing
            # uses, so both ends of the flight are now found the same way and
            # neither side carries a systematic offset: the true take-off lies
            # within one sample interval before its detection and the true
            # landing within one before its own, so on Proton the two poll
            # delays cancel in expectation, while OpenClaw's samples ARE its
            # frames and are exact.
            if s.y < ground_y - GROUND_EPS_PX or s.jumping:
                in_jump = True
                jump_start_t = s.t
                jump_start_y = ground_y
                jump_min_y = s.y
        else:
            if s.y < jump_min_y:
                jump_min_y = s.y
            # The jump ends when Claw is back ON the ground, not merely near it.
            # This used to accept `>= jump_start_y - 2.0`, and the collector's
            # own airborne flags carry a 3 px slack of their own, so whenever
            # the last frame of the fall happened to land within 2 px of the
            # ground -- y 4728 against a 4730 baseline, which the original's
            # descent does hit about one hop in eight -- the landing was called
            # a whole 16.7 ms frame early. On a 0.35 s short hop that is 4% of
            # the metric, and it is what put two of sixteen recorded hops a
            # frame below the rest.
            #
            # The tolerance cannot be zero either: the Proton targets expose an
            # integer y that returns to exactly the pixel it left, but OpenClaw
            # exposes a Box2D float that settles 0.3 px shy of it (rest 4730.1,
            # landing 4729.8), so an exact test never closes an OpenClaw jump at
            # all and merges every jump in the run into one. GROUND_EPS_PX sits
            # between the two: above OpenClaw's settle, well below the 5-8 px
            # both engines cover in the last frame of a fall.
            if s.y >= jump_start_y - GROUND_EPS_PX and (s.t - jump_start_t) > 0.05:
                airtime = s.t - jump_start_t
                height = jump_start_y - jump_min_y
                if height > min_jump_height and airtime > 0.15:
                    jumps.append({
                        "start_t": round(jump_start_t, 3),
                        "airtime": round(airtime, 3),
                        "height": round(height, 1),
                    })
                in_jump = False

    t1_mean = sum(speeds_tier1) / len(speeds_tier1) if speeds_tier1 else 0.0
    t2_mean = sum(speeds_tier2) / len(speeds_tier2) if speeds_tier2 else 0.0

    return {
        "sample_count": len(samples),
        "duration_s": round(samples[-1].t, 2),
        "tier1_speed_px": round(t1_mean, 1),
        "tier2_speed_px": round(t2_mean, 1),
        "tier_step_t": round(tier_step_time, 3) if tier_step_time else None,
        "move_start_t": round(move_start_time, 3) if move_start_time else None,
        "tier_step_delay": round(tier_step_delay, 3) if tier_step_delay else None,
        "jumps": jumps,
    }

def save_telemetry_samples(target: str, scenario: str, samples: List[TelemetrySample]) -> Tuple[str, str]:
    """Saves raw telemetry samples to JSON and CSV files on disk."""
    out_dir = os.path.join(GAMES_DIR, "claw-telemetry", scenario)
    os.makedirs(out_dir, exist_ok=True)

    json_path = os.path.join(out_dir, f"{target}.json")
    csv_path = os.path.join(out_dir, f"{target}.csv")

    data = [s.to_dict() for s in samples]

    # Save JSON
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump({"target": target, "scenario": scenario, "samples": data}, f, indent=2)

    # Save CSV
    with open(csv_path, "w", encoding="utf-8") as f:
        f.write("t,x,y,vx,vy,cmd_x,cmd_y,sprint_ms,jumping,falling,img,anim,fall_h,"
                "peak_y,press_ms,rise_ms\n")
        for s in samples:
            f.write(f"{s.t:.3f},{s.x:.1f},{s.y:.1f},{s.vx:.1f},{s.vy:.1f},"
                    f"{s.cmd_x:.1f},{s.cmd_y:.1f},{s.sprint_ms},{1 if s.jumping else 0},{1 if s.falling else 0},"
                    f"{s.img},{s.anim},{s.fall_h:.1f},"
                    f"{s.peak_y:.1f},{s.press_ms},{s.rise_ms}\n")

    return json_path, csv_path

LEVEL_CHEATS = {
    1: "mpcheesesauce",
    2: "mpexactly",
    3: "mpracerohboy",
    4: "mpbuddywhat",
    5: "mpmugger",
    6: "mpgoofcycle",
    7: "mprotarypower",
    8: "mpshibshank",
    9: "mpwhyzedf",
    10: "mpsuperhawk",
    11: "mpjobnumber",
    12: "mplistenandlearn",
    13: "mpyeahright",
    14: "mpclawteamtulez",
}

def execute_scenario(target: str, scenario_name: str, level_num: int = 2,
                     ghost: bool = False, steps: List[Tuple] = None,
                     min_jump_height: float = 15.0) -> Tuple[Dict, List[TelemetrySample]]:
    """Runs a scenario against the target game and collects live telemetry.

    ghost: opt into the Proton-side RAM patches (collision bypass + the
    obstacle purge). OFF by default. These only ever applied to the two
    Windows builds -- OpenClaw's equivalent is the --no-enemies launch flag --
    so they were an asymmetry between the two sides of every comparison, for
    no measured benefit: none of the current scenarios meets an enemy. Ghost
    mode also patches opcodes without verifying them (TODO item 8) and the
    purge has never found the object list (item 7), so leaving them on by
    default meant every run carried both risks to no purpose.

    steps: run these instead of the named scenario's own, for scenarios built
    to order (the hop sweep). scenario_name still names the output files.
    """
    if steps is None:
        if scenario_name not in SCENARIOS:
            raise ValueError(f"Unknown scenario '{scenario_name}'")
        steps = SCENARIOS[scenario_name]

    keymap = KEYMAPS[target]
    inputs: List[Dict] = []
    vk = VirtualKeyboard()
    samples: List[TelemetrySample] = []
    stop_flag = [False]

    import threading

    proc = None
    reader = None

    print(f"[{target}] Preparing execution for scenario '{scenario_name}' on Level {level_num}...")

    start_pos = SCENARIO_START_POS.get(scenario_name)

    if target == "openclaw":
        # Launch OpenClaw with --telemetry --skip-menu --no-enemies --level <level_num>
        argv = [OPENCLAW_BIN, "--telemetry", "--skip-menu", "--no-enemies", "--level", str(level_num)]
        if start_pos:
            argv.extend(["--start-pos", f"{start_pos[0]},{start_pos[1]}"])
        proc = subprocess.Popen(
            argv,
            cwd=os.path.join(OPENCLAW_DIR, "Build_Release"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1
        )
        collector_thread = threading.Thread(target=run_openclaw_collector, args=(proc, samples, stop_flag))
        collector_thread.daemon = True
        collector_thread.start()

        # Wait until telemetry samples start arriving (level loaded)
        for _ in range(50):
            if len(samples) >= 5:
                break
            time.sleep(0.1)
    else:
        pid, detected_target = find_claw_pid(target)
        if not pid:
            print(f"Target '{target}' is not running. Launching via claw-run.sh...")
            cmd = [CLAW_RUN_SH, target]
            if target == "modded":
                cmd.extend([f"RL:{level_num}", "-GOD"])
            env = dict(os.environ, CONTROLLER_MAC="")
            subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(30):
                time.sleep(0.5)
                pid, detected_target = find_claw_pid(target)
                if pid:
                    break
            if not pid:
                vk.close()
                raise RuntimeError(f"Failed to launch or attach to {target}")

        print(f"Attached to {detected_target} (PID {pid})")
        reader = ClawProcessReader(pid, detected_target)
        collector_thread = threading.Thread(target=run_proton_collector, args=(reader, samples, stop_flag))
        collector_thread.daemon = True
        collector_thread.start()

        # Wait for Claw object to spawn (dismiss main menu if needed)
        print(f"[{target}] Waiting for level load (dismissing main menu if needed)...")
        for attempt in range(25):
            st = reader.read_state()
            if st and st["x"] is not None:
                break
            focus_game_window(target)
            time.sleep(0.3)
            vk.tap(e.KEY_ENTER)
            time.sleep(1.0)

        time.sleep(0.5)

        # If on level 1 and another level requested, type warp cheat
        if level_num > 1 and level_num in LEVEL_CHEATS:
            cheat = LEVEL_CHEATS[level_num]
            print(f"[{target}] Warping to Level {level_num} via cheat '{cheat}'...")
            focus_game_window(target)
            time.sleep(0.3)
            for ch in cheat:
                k = getattr(e, "KEY_" + ch.upper(), None)
                if k:
                    vk.tap(k, hold_s=0.04)
                    time.sleep(0.04)
            time.sleep(2.0)
            samples.clear()

        if ghost:
            # RAM collision bypass. NOTE: despite what this used to print, no
            # cheat code is ever typed -- mpcasper and mpkfa appeared only in
            # the message, never in the input. This is opcode patching alone.
            print(f"[{target}] Enabling RAM collision bypass (--ghost)...")
            reader.enable_ghost_mode()
            focus_game_window(target)
            time.sleep(0.3)
            # Clear a runway. Has never actually found the object list.
            purged = reader.purge_obstacles()
            print(f"[{target}] Purged {purged} obstacle/enemy objects from active level in RAM.")

    # Place Claw, if this scenario runs somewhere other than the level spawn.
    # OpenClaw took its --start-pos at launch; the Windows builds are moved
    # here, once the level has loaded and Claw exists to be moved.
    if start_pos and target in ("original", "modded"):
        print(f"[{target}] Teleporting to {start_pos}...")
        if not reader.teleport(start_pos[0], start_pos[1]):
            raise RuntimeError(f"Could not teleport {target} to {start_pos}")

    focus_game_window(target)
    # A teleported Claw usually has a drop and a landing to get through before
    # he is standing still, so give him longer than the usual settle.
    time.sleep(2.5 if start_pos else 1.0)
    samples.clear()

    # Execute scenario steps
    print(f"[{target}] Driving scenario: {scenario_name}...")
    for step in steps:
        delay, action, key_name = step[0], step[1], step[2]
        hold_s = step[3] if len(step) > 3 else None
        if delay > 0:
            time.sleep(delay)
        if action == "wait":
            continue
        key_code = keymap.get(key_name)
        if not key_code:
            continue

        # Mark the input against the sample stream rather than against the wall
        # clock. The two sides do not share a timebase -- OpenClaw's telemetry
        # `t` is SDL ticks since its own process start, the Proton collector
        # stamps unix epoch -- so a wall-clock timestamp could not be placed on
        # either target's trace. The index of the next sample to arrive can.
        if action in ("down", "up", "tap"):
            inputs.append({"idx": len(samples), "action": action,
                           "key": key_name, "hold_s": hold_s})

        if action == "down":
            vk.press(key_code)
        elif action == "up":
            vk.release(key_code)
        elif action == "tap":
            vk.tap(key_code, hold_s) if hold_s else vk.tap(key_code)

    time.sleep(0.5)
    stop_flag[0] = True
    vk.release_all()
    vk.close()

    if proc:
        proc.terminate()
        try:
            proc.wait(timeout=1.0)
        except Exception:
            proc.kill()
    if reader:
        reader.close()
        if target in ("original", "modded"):
            subprocess.run(["pkill", "-9", "-f", "CLAW.EXE"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            subprocess.run(["pkill", "-9", "-f", "CLAW.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    collector_thread.join(timeout=1.0)

    # Resolve each input's sample index to a time on this target's own trace,
    # before analyze_telemetry rebases the samples to t=0.
    for inp in inputs:
        i = min(inp["idx"], len(samples) - 1) if samples else None
        inp["t"] = samples[i].t if i is not None else None

    # Save to disk
    json_path, csv_path = save_telemetry_samples(target, scenario_name, samples)

    t0 = samples[0].t if samples else 0.0
    analysis = analyze_telemetry(samples, min_jump_height=min_jump_height)
    for inp in inputs:
        if inp["t"] is not None:
            inp["t"] = round(inp["t"] - t0, 3)
    analysis["inputs"] = inputs
    analysis["json_path"] = json_path
    analysis["csv_path"] = csv_path
    return analysis, samples

def print_metrics_table(target: str, scenario: str, analysis: Dict):
    print("\n" + "=" * 60)
    print(f" TELEMETRY REPORT: {target.upper()} | SCENARIO: {scenario}")
    print("=" * 60)
    print(f" Total Samples Recorded: {analysis['sample_count']}")
    print(f" Duration:               {analysis['duration_s']:.2f}s")
    if analysis.get("tier1_speed_px"):
        print(f" Tier 1 Speed (Walk):    {analysis['tier1_speed_px']:.1f} px/s ({analysis['tier1_speed_px']/75.0:.2f} m/s)")
    if analysis.get("tier2_speed_px"):
        print(f" Tier 2 Speed (Sprint):  {analysis['tier2_speed_px']:.1f} px/s ({analysis['tier2_speed_px']/75.0:.2f} m/s)")
    if analysis.get("tier_step_t"):
        print(f" Sprint Tier Step Time:  {analysis['tier_step_t']:.3f}s (from first sample)")
    if analysis.get("tier_step_delay"):
        print(f" Sprint Step Delay:      {analysis['tier_step_delay']:.3f}s (from movement start)")
    if analysis.get("jumps"):
        for i, j in enumerate(analysis["jumps"]):
            print(f" Jump #{i+1}: Airtime = {j['airtime']:.3f}s | Apex Height = {j['height']:.1f} px")
    if analysis.get("json_path"):
        print("-" * 60)
        print(f" Data saved to:")
        print(f"   JSON: {analysis['json_path']}")
        print(f"   CSV:  {analysis['csv_path']}")
    print("=" * 60 + "\n")

def _jump_field(field: str):
    """Extractor for the MEAN of a field over every jump in the analysis.

    This used to return the FIRST jump, which decided the short-hop airtime
    verdict by a coin toss. The scripted tap is asynchronous to the game's
    frame, so on the original the release lands on one rise frame or the next
    and the hop comes out one 16.7 ms frame longer or shorter: 16 recorded
    hops of `standing-jump-short` span 0.319-0.352 s in two clusters, against
    a tolerance of 0.030. That is the game, not the rig -- the analysis agrees
    with the raw position trace exactly -- so no better clock can remove it and
    only repetition can. Hence the jump scenarios repeat their jump, and this
    averages every one they land.

    OpenClaw is not immune in principle, only in degree: its ~7 ms frame makes
    the same phase quantum a fifth of the size.
    """
    def get(analysis: Dict) -> Optional[float]:
        jumps = analysis.get("jumps") or []
        if not jumps:
            return None
        return sum(j[field] for j in jumps) / len(jumps)
    return get

def _analysis_field(field: str):
    """Extractor for a top-level analysis field, treating 0 as 'not measured'."""
    def get(analysis: Dict) -> Optional[float]:
        val = analysis.get(field)
        return val if val else None
    return get

# The metrics a comparison reports on. `tol` is the absolute tolerance in the
# metric's own unit; a metric is only shown when every target measured it, so a
# jump scenario prints no speed rows and vice versa.
#
# The SAME tolerance is applied to the control delta (modded - original) as to
# the parity delta (openclaw - original). That is deliberate: if two builds of
# the same 1997 engine disagree by as much as the tolerance, then the rig is
# noisier than the difference it is being asked to resolve, and the parity
# verdict on that metric carries no information.
COMPARE_METRICS = [
    {"label": "Tier 1 Speed (px/s)", "get": _analysis_field("tier1_speed_px"), "fmt": "{:.1f}", "unit": "px/s", "tol": 8.0},
    {"label": "Tier 2 Speed (px/s)", "get": _analysis_field("tier2_speed_px"), "fmt": "{:.1f}", "unit": "px/s", "tol": 10.0},
    {"label": "Sprint Step (s)",     "get": _analysis_field("tier_step_delay"), "fmt": "{:.3f}", "unit": "s",   "tol": 0.15},
    {"label": "Jump Airtime (s)",    "get": _jump_field("airtime"),            "fmt": "{:.3f}", "unit": "s",    "tol": 0.03},
    {"label": "Jump Height (px)",    "get": _jump_field("height"),             "fmt": "{:.1f}", "unit": "px",   "tol": 5.0},
]

def _format_delta(delta: float, base: float, unit: str, fmt: str) -> str:
    """Renders a delta as '+0.008 s (+1.2%)'."""
    pct = (delta / base * 100.0) if base else 0.0
    sign_fmt = "{:+" + fmt.strip("{:}") + "}"
    return f"{sign_fmt.format(delta)} {unit} ({pct:+.1f}%)"

def run_compare(scenario: str, level_num: int = 1, skip_control: bool = False,
                ghost: bool = False):
    """Three-way differential parity check.

    Runs all three builds on the same scenario and reports two independent
    deltas per metric:

      CONTROL  modded - original.  Both are the same 1997 engine (the repack
               changes no movement physics), so this should be ~0. It measures
               the rig, not the game: it is the evidence that a gap reported
               against OpenClaw is real rather than manufactured by the
               measurement chain.

      PARITY   openclaw - original.  The number the project actually cares
               about.

    A failing control invalidates the parity verdict for that metric, so the
    two are reported separately rather than being pooled into one PASS/FAIL.
    """
    targets = ["original", "modded", "openclaw"]
    if skip_control:
        targets.remove("modded")
        print("\n!!! --skip-control given: running WITHOUT the modded control. !!!")
        print("!!! The parity verdict will be uncontrolled and must not be quoted as evidence. !!!")

    print(f"\n--- RUNNING DIFFERENTIAL PARITY CHECK: {scenario} (Level {level_num}) ---")
    print(f"--- Targets: {', '.join(targets)} ---")

    analyses: Dict[str, Dict] = {}
    for i, target in enumerate(targets):
        if i > 0:
            time.sleep(1.0)
        try:
            analyses[target], _ = execute_scenario(target, scenario, level_num=level_num,
                                                   ghost=ghost)
        except Exception as ex:
            print(f"[{target}] RUN FAILED: {ex}")
            analyses[target] = {"error": str(ex)}

    orig = analyses.get("original", {})
    mod = analyses.get("modded")
    oc = analyses.get("openclaw", {})

    width = 128
    print("\n" + "=" * width)
    print(f" THREE-WAY PARITY VERDICT: {scenario.upper()} (LEVEL {level_num})")
    print("=" * width)
    print(f"{'Metric':<20} | {'Original':>9} | {'Modded':>9} | {'OpenClaw':>9} | "
          f"{'Control (mod-orig)':>22} | {'Parity (oc-orig)':>22} | {'CTRL':<5} | {'PARITY'}")
    print("-" * width)

    control_checks = []
    parity_checks = []
    rows = 0

    for spec in COMPARE_METRICS:
        o_val = spec["get"](orig)
        oc_val = spec["get"](oc)
        m_val = spec["get"](mod) if mod else None

        # Only report a metric the scenario actually exercised on both ends.
        if o_val is None or oc_val is None:
            continue
        rows += 1

        fmt = spec["fmt"]
        unit = spec["unit"]
        tol = spec["tol"]

        if m_val is not None:
            c_delta = m_val - o_val
            c_ok = abs(c_delta) <= tol
            control_checks.append(c_ok)
            c_str = _format_delta(c_delta, o_val, unit, fmt)
            c_status = "OK" if c_ok else "BAD"
            m_str = fmt.format(m_val)
        else:
            c_str, c_status, m_str = "n/a", "n/a", "n/a"

        p_delta = oc_val - o_val
        p_ok = abs(p_delta) <= tol
        parity_checks.append(p_ok)
        p_str = _format_delta(p_delta, o_val, unit, fmt)
        p_status = "PASS" if p_ok else "FAIL"

        print(f"{spec['label']:<20} | {fmt.format(o_val):>9} | {m_str:>9} | {fmt.format(oc_val):>9} | "
              f"{c_str:>22} | {p_str:>22} | {c_status:<5} | {p_status}")

    print("=" * width)

    if rows == 0:
        print(">>> RESULT: NO METRICS MEASURED - the scenario produced no comparable data <<<\n")
        return

    # The jump rows are means. Print the hops they average so a two-cluster
    # spread cannot hide inside one: on the original a short hop comes out a
    # whole frame longer or shorter depending on where the tap fell in it, and
    # a mean over too few hops that happen to agree looks deceptively firm.
    for target in targets:
        jumps = (analyses.get(target) or {}).get("jumps") or []
        if len(jumps) > 1:
            vals = " ".join(f"{j['airtime']:.3f}" for j in jumps)
            lo = min(j["airtime"] for j in jumps)
            hi = max(j["airtime"] for j in jumps)
            print(f"  {target:<9} airtime over {len(jumps)} jumps: {vals}   (spread {hi - lo:.3f} s)")
    print()

    control_valid = all(control_checks) if control_checks else None
    parity_passed = all(parity_checks)

    if control_valid is None:
        print(">>> CONTROL: ABSENT. The modded build did not produce comparable data.")
        print(">>> RESULT: UNCONTROLLED. Parity "
              f"{'checks passed' if parity_passed else 'regression detected'}, but with no control "
              "this run is not evidence. <<<\n")
    elif not control_valid:
        print(">>> CONTROL: FAILED. modded and original are the same 1997 engine and should agree,")
        print(">>>          so a gap between them means the RIG is wrong, not the game.")
        print(">>> RESULT: PARITY VERDICT INVALID - fix the measurement before believing it <<<\n")
    elif parity_passed:
        print(">>> CONTROL: PASSED (modded agrees with original, so the rig resolves this scenario)")
        print(">>> RESULT: ALL PARITY CHECKS PASSED <<<\n")
    else:
        print(">>> CONTROL: PASSED (modded agrees with original, so the rig resolves this scenario)")
        print(">>> RESULT: PARITY REGRESSION DETECTED <<<\n")

def run_hop_sweep(targets: List[str], level_num: int = 1, passes: int = 1,
                  holds_ms: List[int] = None, scenario: str = "hop-sweep"):
    """Hop height as a function of how long the jump button is held.

    Answers TODO item 6. OpenClaw's short hop varies run to run (39-43 px on a
    fixed 60 ms tap) while both Windows builds return exactly 45.0 px every
    time, so the question is not "is OpenClaw's number right" but "what shape
    is the original's curve" -- a step function that quantises every short
    release to the same height, or a continuous one that OpenClaw is merely
    sampling noisily.

    A single tap length cannot tell those apart. This walks the hold duration
    across both engines' frame times and reports the whole curve.
    """
    holds_ms = holds_ms or HOP_SWEEP_HOLDS_MS
    steps = build_hop_sweep(holds_ms, passes)

    print(f"\n--- HOP SWEEP: {len(holds_ms)} hold durations x {passes} pass(es) "
          f"(Level {level_num}) ---")
    print(f"--- Holds (ms): {', '.join(str(h) for h in holds_ms)} ---")
    print(f"--- Targets: {', '.join(targets)} ---")

    results: Dict[str, List[List[Optional[float]]]] = {}
    for i, target in enumerate(targets):
        if i > 0:
            time.sleep(1.0)
        try:
            analysis, _ = execute_scenario(target, scenario, level_num=level_num,
                                           steps=steps, min_jump_height=4.0)
        except Exception as ex:
            print(f"[{target}] RUN FAILED: {ex}")
            results[target] = [[None] * passes for _ in holds_ms]
            continue

        taps = [inp for inp in analysis.get("inputs", []) if inp["action"] == "tap"]
        jumps = analysis.get("jumps") or []
        print(f"[{target}] {len(taps)} taps driven, {len(jumps)} jumps detected")

        # Pair each tap with the first jump that starts after it. The window
        # runs to 0.6 s because native and Proton input latency differ by
        # ~0.22 s; hops are 1.4 s apart, so nothing can be paired ambiguously.
        grid = [[None] * passes for _ in holds_ms]
        for n, tap in enumerate(taps):
            if tap["t"] is None:
                continue
            row, col = n % len(holds_ms), n // len(holds_ms)
            if col >= passes:
                break
            for j in jumps:
                if -0.05 <= j["start_t"] - tap["t"] <= 0.6:
                    grid[row][col] = j["height"]
                    break
        results[target] = grid

    width = 26 + 16 * len(targets)
    print("\n" + "=" * width)
    print(f" HOP HEIGHT vs JUMP HOLD (LEVEL {level_num}, {passes} pass(es))")
    print("=" * width)
    header = f"{'Hold (ms)':>9} |"
    for t in targets:
        header += f" {t[:12]:>13} |"
    print(header)
    print("-" * width)
    for r, ms in enumerate(holds_ms):
        line = f"{ms:>9} |"
        for t in targets:
            vals = [v for v in results[t][r] if v is not None]
            if not vals:
                line += f" {'no hop':>13} |"
            elif len(vals) == 1:
                line += f" {vals[0]:>13.1f} |"
            else:
                line += f" {min(vals):>6.1f}-{max(vals):<6.1f} |"
        print(line)
    print("=" * width)

    # The scatter within one hold duration is the determinism measure: it is
    # the same engine, same binary, same scripted input, repeated.
    for t in targets:
        spreads = []
        for row in results[t]:
            vals = [v for v in row if v is not None]
            if len(vals) > 1:
                spreads.append(max(vals) - min(vals))
        if spreads:
            print(f" {t:<10} worst spread at a fixed hold: {max(spreads):.1f} px")
    print()

# Every image id Claw's asset set uses for an airborne or landing pose, and the
# ANI it belongs to. All three builds draw these from the same CLAW.REZ, which
# is what makes the sequence comparable between them.
POSE_ANIS = {
    "jump": set(range(271, 283)),        # JUMP.ANI, 27 frames, images 271-282
    "fall": {278, 280, 281, 282},        # FALL.ANI
    "highfall": {401},                   # not an ANI: image 401 held
    "land": {65},                        # LAND.ANI, 400 ms, CLAW_LAND sound
    "quickland": {280},                  # QUICKLAND.ANI, one frame, 25 ms
    "stand": set(range(11, 19)),         # STAND.ANI
    "walk": set(range(1, 11)),           # WALK.ANI
}

def run_pose_sweep(targets: List[str], level_num: int = 1, passes: int = 1,
                   holds_ms: List[int] = None):
    """Which POSE each build shows through a hop, as a function of jump hold.

    The numeric side of TODO item 16. Hop height is not the only thing that
    changes with the hold: the original switches from JUMP.ANI to FALL.ANI at
    the apex of a jump that reached its full height, and does NOT switch at all
    for a jump released early -- so a short hop shows the jump pose from launch
    to landing. That is visible on screen and nothing in the kinematic metrics
    can see it.

    The comparison is by IMAGE ID, read out of ObjectA on the Proton side
    (+0x17C original, +0x190 modded) and printed by --telemetry on OpenClaw's.
    Same REZ on all three, so the same number is the same drawing.
    """
    holds_ms = holds_ms or HOP_SWEEP_HOLDS_MS
    steps = build_hop_sweep(holds_ms, passes)

    print(f"\n--- POSE SWEEP: {len(holds_ms)} hold durations x {passes} pass(es) "
          f"(Level {level_num}) ---")
    print(f"--- Targets: {', '.join(targets)} ---")

    results: Dict[str, List[str]] = {}
    for i, target in enumerate(targets):
        if i > 0:
            time.sleep(1.0)
        try:
            analysis, samples = execute_scenario(target, "hop-sweep", level_num=level_num,
                                                 steps=steps, min_jump_height=4.0)
        except Exception as ex:
            print(f"[{target}] RUN FAILED: {ex}")
            results[target] = ["-"] * len(holds_ms)
            continue

        taps = [inp for inp in analysis.get("inputs", []) if inp["action"] == "tap"]
        print(f"[{target}] {len(taps)} taps driven, {len(samples)} samples")

        # One row per hold: the distinct image ids seen between this tap and the
        # next one, with the standing pose stripped off either end.
        rows = ["-"] * len(holds_ms)
        for n, tap in enumerate(taps):
            if tap["t"] is None or n // len(holds_ms) >= 1:
                continue  # first pass only; extra passes just confirm it
            row = n % len(holds_ms)
            t_end = taps[n + 1]["t"] if n + 1 < len(taps) and taps[n + 1]["t"] else 1e9
            seq = []
            for s in samples:
                if s.t < tap["t"] or s.t >= t_end:
                    continue
                if s.img in POSE_ANIS["stand"] or s.img in POSE_ANIS["walk"]:
                    continue
                if not seq or seq[-1] != s.img:
                    seq.append(s.img)
            rows[row] = ",".join(str(v) for v in seq) if seq else "(none)"
        results[target] = rows

    print("\n" + "=" * 100)
    print(f" AIRBORNE POSE SEQUENCE vs JUMP HOLD (LEVEL {level_num})")
    print(" image ids, with the standing and walking frames stripped. Legend:")
    for name, ids in POSE_ANIS.items():
        if name in ("stand", "walk"):
            continue
        lo, hi = min(ids), max(ids)
        span = str(lo) if lo == hi else f"{lo}-{hi}"
        print(f"   {span:<10} {name}")
    print("=" * 100)
    for r, ms in enumerate(holds_ms):
        print(f"{ms:>5} ms |")
        for t in targets:
            print(f"          {t:<9} {results[t][r]}")
    print("=" * 100 + "\n")

def main():
    parser = argparse.ArgumentParser(description="Real-Time OpenClaw Parity Testing Agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Run
    p_run = subparsers.add_parser("run", help="Run a test scenario and report metrics")
    p_run.add_argument("scenario", choices=list(SCENARIOS.keys()), help="Scenario to execute")
    p_run.add_argument("--target", choices=["original", "modded", "openclaw"], default="openclaw", help="Target game")
    p_run.add_argument("--level", type=int, default=1, help="Level number to test on (default: 1)")
    p_run.add_argument("--ghost", action="store_true",
                       help="Apply the Proton-side RAM collision bypass and obstacle purge. "
                            "Off by default: it only ever applied to the two Windows builds, "
                            "so it was an asymmetry against OpenClaw, and no current scenario "
                            "meets an enemy.")

    # Compare
    p_comp = subparsers.add_parser("compare", help="Three-way parity comparison: original, modded and openclaw")
    p_comp.add_argument("scenario", choices=list(SCENARIOS.keys()), help="Scenario to compare")
    p_comp.add_argument("--level", type=int, default=1, help="Level number to test on (default: 1)")
    p_comp.add_argument("--skip-control", action="store_true",
                        help="Skip the modded control run. Faster for a tuning loop, but the "
                             "resulting verdict is uncontrolled and is not evidence.")
    p_comp.add_argument("--ghost", action="store_true",
                        help="Apply the Proton-side RAM collision bypass and obstacle purge. "
                             "Off by default: it only ever applied to the two Windows builds, "
                             "so it was an asymmetry against OpenClaw, and no current scenario "
                             "meets an enemy.")

    # Hop sweep
    p_hop = subparsers.add_parser(
        "hop-sweep",
        help="Hop height as a function of jump-button hold time, across builds")
    p_hop.add_argument("--target", action="append", dest="targets",
                       choices=["original", "modded", "openclaw"],
                       help="Target to sweep; repeatable. Default: all three.")
    p_hop.add_argument("--level", type=int, default=1, help="Level number (default: 1)")
    p_hop.add_argument("--passes", type=int, default=1,
                       help="Repeats of the whole ladder in one launch (default: 1). "
                            "Two or more are needed to see run-to-run scatter.")
    p_hop.add_argument("--holds", type=str, default=None,
                       help="Comma-separated hold durations in ms, overriding the default ladder.")
    p_hop.add_argument("--clearing", action="store_true",
                       help="Run in the open clearing at (1752, 4794) instead of at the "
                            "level spawn, where an archway caps a full jump at 134 px "
                            "against the 145 the engine schedules. Needed for any rung "
                            "of the ladder that would reach past 134.")

    # Pose sweep
    p_pose = subparsers.add_parser(
        "pose-sweep",
        help="Which airborne POSE each build shows, as a function of jump hold")
    p_pose.add_argument("--target", action="append", dest="targets",
                        choices=["original", "modded", "openclaw"],
                        help="Target to sweep; repeatable. Default: all three.")
    p_pose.add_argument("--level", type=int, default=1, help="Level number (default: 1)")
    p_pose.add_argument("--passes", type=int, default=1,
                        help="Repeats of the whole ladder in one launch (default: 1).")
    p_pose.add_argument("--holds", type=str, default=None,
                        help="Comma-separated hold durations in ms, overriding the default ladder.")

    # List
    subparsers.add_parser("list", help="List available scenarios")

    args = parser.parse_args()

    if args.command == "list":
        print("Available test scenarios:")
        for name, steps in SCENARIOS.items():
            print(f"  - {name:<15}: {len(steps)} steps")
    elif args.command == "run":
        analysis, _ = execute_scenario(args.target, args.scenario, level_num=args.level,
                                       ghost=args.ghost)
        print_metrics_table(args.target, args.scenario, analysis)
    elif args.command == "compare":
        run_compare(args.scenario, level_num=args.level, skip_control=args.skip_control,
                    ghost=args.ghost)
    elif args.command == "hop-sweep":
        holds = [int(h) for h in args.holds.split(",")] if args.holds else None
        run_hop_sweep(args.targets or ["original", "modded", "openclaw"],
                      level_num=args.level, passes=args.passes, holds_ms=holds,
                      scenario="hop-sweep-clearing" if args.clearing else "hop-sweep")
    elif args.command == "pose-sweep":
        holds = [int(h) for h in args.holds.split(",")] if args.holds else None
        run_pose_sweep(args.targets or ["original", "modded", "openclaw"],
                       level_num=args.level, passes=args.passes, holds_ms=holds)

if __name__ == "__main__":
    main()
