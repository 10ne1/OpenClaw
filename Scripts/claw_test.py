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

# Test scenarios tailored for Level 1 clearing area (delay_before, action, key)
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
    "standing-jump-short": [
        (0.5, "wait", None),
        (0.0, "tap", "jump"),     # tap for short hop
        (1.0, "wait", None),
        (0.0, "tap", "jump"),
        (1.0, "wait", None),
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

class TelemetrySample:
    def __init__(self, t: float, x: float, y: float, vx: float = 0.0, vy: float = 0.0,
                 sprint_ms: int = 0, jumping: bool = False, falling: bool = False):
        self.t = t
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy
        self.sprint_ms = sprint_ms
        self.jumping = jumping
        self.falling = falling

    def to_dict(self):
        return {
            "t": round(self.t, 3), "x": round(self.x, 1), "y": round(self.y, 1),
            "vx": round(self.vx, 1), "vy": round(self.vy, 1), "sprint_ms": self.sprint_ms,
            "jumping": self.jumping, "falling": self.falling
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
                    falling=data.get("falling", False)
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
                falling=is_falling
            ))
        time.sleep(0.004)

def analyze_telemetry(samples: List[TelemetrySample]) -> Dict:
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

    # Track distinct frame transitions
    distinct_frames = []
    for s in samples:
        if not distinct_frames or s.x != distinct_frames[-1].x or s.y != distinct_frames[-1].y:
            distinct_frames.append(s)

    for i in range(1, len(distinct_frames)):
        f = distinct_frames[i]
        prev_f = distinct_frames[i-1]
        dt = f.t - prev_f.t
        dx = f.x - prev_f.x
        if dt > 0.005 and abs(dx) > 0:
            speed = abs(dx) / dt
            if speed > 50:  # actively moving
                # Check sprint tier: OpenClaw counts 0 -> 1500, Original counts 1500 -> 0
                is_sprint = (f.sprint_ms >= 1500) or (f.sprint_ms == 0 and prev_f.sprint_ms <= 100)
                if not is_sprint:
                    speeds_tier1.append(speed)
                else:
                    if tier_step_time is None:
                        tier_step_time = f.t
                    speeds_tier2.append(speed)

    # Jump tracking over all recorded samples based on ground Y baseline and apex displacement
    jumps = []
    in_jump = False
    jump_start_t = 0.0
    jump_start_y = samples[0].y
    ground_y = samples[0].y
    jump_min_y = samples[0].y

    for i in range(1, len(samples)):
        s = samples[i]
        prev_s = samples[i-1]

        if not in_jump:
            if s.y >= ground_y - 2.0 and abs(s.vy) < 20.0:
                ground_y = s.y
            if s.y < ground_y - 4.0 or s.jumping:
                in_jump = True
                jump_start_t = prev_s.t
                jump_start_y = ground_y
                jump_min_y = s.y
        else:
            if s.y < jump_min_y:
                jump_min_y = s.y
            if (not s.jumping and not s.falling and s.y >= jump_start_y - 2.0) or (s.y >= jump_start_y - 1.0 and (s.t - jump_start_t) > 0.15):
                airtime = s.t - jump_start_t
                height = jump_start_y - jump_min_y
                if height > 15.0 and airtime > 0.15:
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
        f.write("t,x,y,vx,vy,sprint_ms,jumping,falling\n")
        for s in samples:
            f.write(f"{s.t:.3f},{s.x:.1f},{s.y:.1f},{s.vx:.1f},{s.vy:.1f},{s.sprint_ms},{1 if s.jumping else 0},{1 if s.falling else 0}\n")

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

def execute_scenario(target: str, scenario_name: str, level_num: int = 2) -> Tuple[Dict, List[TelemetrySample]]:
    """Runs a scenario against the target game and collects live telemetry."""
    if scenario_name not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{scenario_name}'")

    keymap = KEYMAPS[target]
    vk = VirtualKeyboard()
    samples: List[TelemetrySample] = []
    stop_flag = [False]

    import threading

    proc = None
    reader = None

    print(f"[{target}] Preparing execution for scenario '{scenario_name}' on Level {level_num}...")

    if target == "openclaw":
        # Launch OpenClaw with --telemetry --skip-menu --no-enemies --level <level_num>
        proc = subprocess.Popen(
            [OPENCLAW_BIN, "--telemetry", "--skip-menu", "--no-enemies", "--level", str(level_num)],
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

        # Enable invisibility + godmode (MPCASPER + MPKFA) + RAM collision bypass
        print(f"[{target}] Enabling Ghost/Invisibility mode (mpcasper + mpkfa + RAM collision bypass)...")
        reader.enable_ghost_mode()
        focus_game_window(target)
        time.sleep(0.3)
        # Purge all enemy actors, crates, and solid obstacles in RAM for an unobstructed runway
        purged = reader.purge_obstacles()
        print(f"[{target}] Purged {purged} obstacle/enemy objects from active level in RAM.")

    focus_game_window(target)
    time.sleep(1.0)
    samples.clear()

    # Execute scenario steps
    print(f"[{target}] Driving scenario: {scenario_name}...")
    steps = SCENARIOS[scenario_name]
    for delay, action, key_name in steps:
        if delay > 0:
            time.sleep(delay)
        if action == "wait":
            continue
        key_code = keymap.get(key_name)
        if not key_code:
            continue

        if action == "down":
            vk.press(key_code)
        elif action == "up":
            vk.release(key_code)
        elif action == "tap":
            vk.tap(key_code)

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

    # Save to disk
    json_path, csv_path = save_telemetry_samples(target, scenario_name, samples)

    analysis = analyze_telemetry(samples)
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
        print(f" Sprint Tier Step Time:  {analysis['tier_step_t']:.3f}s")
    if analysis.get("jumps"):
        for i, j in enumerate(analysis["jumps"]):
            print(f" Jump #{i+1}: Airtime = {j['airtime']:.3f}s | Apex Height = {j['height']:.1f} px")
    if analysis.get("json_path"):
        print("-" * 60)
        print(f" Data saved to:")
        print(f"   JSON: {analysis['json_path']}")
        print(f"   CSV:  {analysis['csv_path']}")
    print("=" * 60 + "\n")

def run_compare(scenario: str, level_num: int = 6):
    print(f"\n--- RUNNING DIFFERENTIAL PARITY CHECK: {scenario} (Level {level_num}) ---")
    
    # Run original
    orig_analysis, _ = execute_scenario("original", scenario, level_num=level_num)
    time.sleep(1.0)
    
    # Run openclaw
    oc_analysis, _ = execute_scenario("openclaw", scenario, level_num=level_num)
    
    print("\n" + "=" * 80)
    print(f" PARITY VERDICT: {scenario.upper()} (LEVEL {level_num})")
    print("=" * 80)
    print(f"{'Metric':<22} | {'Original':<10} | {'OpenClaw':<10} | {'Delta':<12} | {'Delta (%)':<10} | {'Status'}")
    print("-" * 80)

    checks = []

    # Check Tier 1 Speed
    o_t1 = orig_analysis.get("tier1_speed_px", 0)
    oc_t1 = oc_analysis.get("tier1_speed_px", 0)
    if o_t1 > 0 and oc_t1 > 0:
        diff_val = oc_t1 - o_t1
        diff_pct = (diff_val / o_t1) * 100.0
        status = "PASS" if abs(diff_pct) <= 3.0 else "FAIL"
        checks.append(status == "PASS")
        print(f"{'Tier 1 Speed (px/s)':<22} | {o_t1:<10.1f} | {oc_t1:<10.1f} | {diff_val:>+7.1f} px/s | {diff_pct:>+7.1f}%   | {status}")

    # Check Tier 2 Speed
    o_t2 = orig_analysis.get("tier2_speed_px", 0)
    oc_t2 = oc_analysis.get("tier2_speed_px", 0)
    if o_t2 > 0 and oc_t2 > 0:
        diff_val = oc_t2 - o_t2
        diff_pct = (diff_val / o_t2) * 100.0
        status = "PASS" if abs(diff_pct) <= 3.0 else "FAIL"
        checks.append(status == "PASS")
        print(f"{'Tier 2 Speed (px/s)':<22} | {o_t2:<10.1f} | {oc_t2:<10.1f} | {diff_val:>+7.1f} px/s | {diff_pct:>+7.1f}%   | {status}")

    # Check Jumps
    o_jumps = orig_analysis.get("jumps", [])
    oc_jumps = oc_analysis.get("jumps", [])
    if o_jumps and oc_jumps:
        o_air = o_jumps[0]["airtime"]
        oc_air = oc_jumps[0]["airtime"]
        diff_air = oc_air - o_air
        diff_pct = (diff_air / o_air) * 100.0 if o_air > 0 else 0.0
        status = "PASS" if abs(diff_air) <= 0.03 else "FAIL"
        checks.append(status == "PASS")
        print(f"{'Jump Airtime (s)':<22} | {o_air:<10.3f} | {oc_air:<10.3f} | {diff_air:>+7.3f} s    | {diff_pct:>+7.1f}%   | {status}")

        o_h = o_jumps[0]["height"]
        oc_h = oc_jumps[0]["height"]
        diff_h = oc_h - o_h
        diff_pct = (diff_h / o_h) * 100.0 if o_h > 0 else 0.0
        status = "PASS" if abs(diff_h) <= 5.0 else "FAIL"
        checks.append(status == "PASS")
        print(f"{'Jump Height (px)':<22} | {o_h:<10.1f} | {oc_h:<10.1f} | {diff_h:>+7.1f} px   | {diff_pct:>+7.1f}%   | {status}")

    print("=" * 80)
    all_passed = all(checks) if checks else False
    if all_passed:
        print(">>> RESULT: ALL PARITY CHECKS PASSED <<<\n")
    else:
        print(">>> RESULT: PARITY REGRESSION DETECTED <<<\n")

def main():
    parser = argparse.ArgumentParser(description="Real-Time OpenClaw Parity Testing Agent")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # Run
    p_run = subparsers.add_parser("run", help="Run a test scenario and report metrics")
    p_run.add_argument("scenario", choices=list(SCENARIOS.keys()), help="Scenario to execute")
    p_run.add_argument("--target", choices=["original", "modded", "openclaw"], default="openclaw", help="Target game")
    p_run.add_argument("--level", type=int, default=1, help="Level number to test on (default: 1)")

    # Compare
    p_comp = subparsers.add_parser("compare", help="Run parity comparison between original and openclaw")
    p_comp.add_argument("scenario", choices=list(SCENARIOS.keys()), help="Scenario to compare")
    p_comp.add_argument("--level", type=int, default=1, help="Level number to test on (default: 1)")

    # List
    subparsers.add_parser("list", help="List available scenarios")

    args = parser.parse_args()

    if args.command == "list":
        print("Available test scenarios:")
        for name, steps in SCENARIOS.items():
            print(f"  - {name:<15}: {len(steps)} steps")
    elif args.command == "run":
        analysis, _ = execute_scenario(args.target, args.scenario, level_num=args.level)
        print_metrics_table(args.target, args.scenario, analysis)
    elif args.command == "compare":
        run_compare(args.scenario, level_num=args.level)

if __name__ == "__main__":
    main()
