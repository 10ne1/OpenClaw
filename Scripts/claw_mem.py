#!/usr/bin/env python3
"""Direct memory reader for Captain Claw (1997 retail and 1.4.5.4 modded) running under Wine/Proton.

Reads internal engine state directly from the process memory via /proc/<pid>/mem:
  - Claw ObjectA pointer: 0x549d00 (original v1.20) / 0x5365d4 (modded v1.4.5.4)
  - Coordinates: X, Y
  - Kinematics & States: RunningSpeedTime, JumpHeight, JumpTime, etc.
  - Camera: CameraX, CameraY
  - Engine Timers: MsCount, FrameTime

Zero overhead, no video capture or ffmpeg slicing required.
"""

import os
import struct
import sys
import time
from typing import Dict, Optional, Tuple

# Memory mappings for 1997 retail (v1.20) vs 2015 repack (v1.4.5.4)
ENGINE_PROFILES = {
    "original": {
        "claw_ptr_addr": 0x549D00,
        "ms_count_addr": 0x54904C,
        "frame_time_addr": 0x5BD16C,
        # ObjectA offsets:
        #
        # off_image is the id of the image Claw is drawn with THIS FRAME, i.e.
        # the pose on screen. It is how the animation an engine picked can be
        # compared across builds: all three read the same CLAW.REZ, so 65 is
        # LAND.ANI's frame everywhere, 271-282 are JUMP.ANI's, 278/280/281/282
        # are FALL.ANI's and 401 is the high-fall pose. Found by dumping
        # ObjectA while Claw stood idle and looking for the field that walks
        # 11..18, which is STAND.ANI's cycle.
        "off_x": 0x4C,
        "off_y": 0x50,
        "off_v": 0x6C,
        "off_image": 0x17C,
        # ObjectV offsets:
        "off_pdata": 0x14,
        #
        # CPlayerData offsets. These are NOT guesses: CrazyHook.h, shipped with
        # the 1.4.5.4 repack, declares the whole struct, and walking its fields
        # lands FallHeight on 0x40 and RunningSpeedTime on 0x114 -- the two this
        # harness had already confirmed empirically -- so the walk is anchored
        # at both ends. The layout is identical in both builds (ObjectA's is
        # not; see off_x and off_image).
        #
        # Four of these are the jump measured from the inside, and between them
        # they remove the sampling error TODO item 18 was opened over:
        #   p_jump_height     the ascent so far, in px, live
        #   p_jump_peak_y     the apex Claw WOULD reach if the jump were cut on
        #                     this frame. Recomputed every held frame and frozen
        #                     at release, so it IS the final apex, exactly, with
        #                     no position differencing and no landing test.
        #   p_jump_time       the rise clock in engine ms, frozen at the apex
        #   p_jump_press_time the hold budget REMAINING, counting down from
        #                     ~233 ms and forced to 0 on the frame the release
        #                     is seen. It converts a scripted tap, which is
        #                     asynchronous to the game's 60 Hz frame, into the
        #                     hold the engine actually acted on.
        #
        # p_jump_time was 0xF0 until 2026-08-16, which is LiftTime -- 0 unless
        # Claw is carrying something, which is why it read 0 through every
        # flight and was written off as "not an airtime clock".
        # CPlayerData offsets:
        "p_direction": 0x00,
        "p_attack": 0x04,
        "p_throw": 0x08,
        "p_jump_height": 0x5C,
        "p_jump_start_y": 0x60,
        "p_jump_peak_y": 0x64,
        "p_pistol_ammo": 0x70,
        "p_magic_ammo": 0x74,
        "p_dynamite_ammo": 0x78,
        "p_lives": 0x7C,
        "p_jump_time": 0x10C,
        "p_jump_press_time": 0x118,
        "p_running_speed_time": 0x114,
        "p_fall_height": 0x40,
    },
    "modded": {
        "claw_ptr_addr": 0x5365D4,
        "ms_count_addr": 0x535928,
        "frame_time_addr": 0x5AAFD8,
        # ObjectA offsets:
        "off_x": 0x5C,
        "off_y": 0x60,
        "off_v": 0x7C,
        "off_image": 0x190,
        # ObjectV offsets:
        "off_pdata": 0x14,
        # CPlayerData offsets:
        "p_direction": 0x00,
        "p_attack": 0x04,
        "p_throw": 0x08,
        "p_jump_height": 0x5C,
        "p_jump_start_y": 0x60,
        "p_jump_peak_y": 0x64,
        "p_pistol_ammo": 0x70,
        "p_magic_ammo": 0x74,
        "p_dynamite_ammo": 0x78,
        "p_lives": 0x7C,
        "p_jump_time": 0x10C,
        "p_jump_press_time": 0x118,
        "p_running_speed_time": 0x114,
        "p_fall_height": 0x40,
    }
}

class ClawProcessReader:
    def __init__(self, pid: int, profile_name: str = "original"):
        self.pid = pid
        self.profile = ENGINE_PROFILES[profile_name]
        self.profile_name = profile_name
        self.mem_file = None
        self.pos_file = None
        self._open_mem()

    def _open_mem(self):
        try:
            self.mem_file = open(f"/proc/{self.pid}/mem", "rb", buffering=0)
        except PermissionError as e:
            raise PermissionError(f"Cannot open /proc/{self.pid}/mem. Ensure ptrace permissions allow reading.") from e

    def _open_pos_writer(self):
        """A SECOND handle, writable, opened lazily and used only by teleport().

        `mem_file` stays read-only on purpose. Making it writable would also
        make `enable_ghost_mode`'s opcode patching land for the first time, and
        that patching writes 0xC3 to six hardcoded addresses without checking
        what is there first -- TODO item 8, which is open precisely because
        those writes are unsafe. A position write shares none of that risk and
        should not inherit it, so it gets its own handle. Section 4.7's
        FallHeight experiments used the same arrangement.
        """
        if self.pos_file is None:
            self.pos_file = open(f"/proc/{self.pid}/mem", "r+b", buffering=0)
        return self.pos_file

    def teleport(self, x: Optional[int] = None, y: Optional[int] = None) -> bool:
        """Moves Claw to (x, y) in world pixels. Either may be None to keep it.

        Writes ObjectA's X/Y, which is the position both builds actually draw
        and collide from -- a 200 Hz dump of ObjectA through a jump shows no
        second coordinate pair tracking it, so there is nothing else to keep in
        step. The engine re-derives ground contact by itself: teleported 400 px
        right on the original, Claw fell the 64 px to the ledge below, settled,
        and jumped normally.

        Verify the destination rather than trusting it. A jump there should
        give JumpPeakY == the actual apex; if the actual apex comes in lower,
        something is still clipping it.
        """
        claw_ptr = self.read_u32(self.profile["claw_ptr_addr"])
        if not claw_ptr:
            return False
        try:
            f = self._open_pos_writer()
            if x is not None:
                f.seek(claw_ptr + self.profile["off_x"])
                f.write(struct.pack("<i", int(x)))
            if y is not None:
                f.seek(claw_ptr + self.profile["off_y"])
                f.write(struct.pack("<i", int(y)))
            return True
        except Exception:
            return False

    def close(self):
        if self.mem_file:
            self.mem_file.close()
            self.mem_file = None
        if self.pos_file:
            self.pos_file.close()
            self.pos_file = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def read_u32(self, addr: int) -> Optional[int]:
        try:
            self.mem_file.seek(addr)
            buf = self.mem_file.read(4)
            if len(buf) == 4:
                return struct.unpack("<I", buf)[0]
        except Exception:
            pass
        return None

    def read_i32(self, addr: int) -> Optional[int]:
        try:
            self.mem_file.seek(addr)
            buf = self.mem_file.read(4)
            if len(buf) == 4:
                return struct.unpack("<i", buf)[0]
        except Exception:
            pass
        return None

    def write_u32(self, addr: int, val: int) -> bool:
        try:
            self.mem_file.seek(addr)
            self.mem_file.write(struct.pack("<I", val))
            return True
        except Exception:
            pass
        return False

    def write_bytes(self, addr: int, data: bytes) -> bool:
        try:
            self.mem_file.seek(addr)
            self.mem_file.write(data)
            return True
        except Exception:
            pass
        return False

    def enable_ghost_mode(self):
        """Bypasses enemy push/blocking collision in RAM (true ghost mode)."""
        if self.profile_name == "original":
            for addr in [0x41d59c, 0x41d5b1, 0x41b2a2, 0x41b2b7]:
                self.write_u32(addr, 0)
            # Patch _BlockClaw routines with RET (0xC3) so enemy collisions never stop Claw
            for addr in [0x421340, 0x421630, 0x421a70]:
                self.write_bytes(addr, b"\xC3")
        elif self.profile_name == "modded":
            for addr in [0x41D4B8, 0x41D4CD]:
                self.write_u32(addr, 0)
            # Patch _BlockClaw routines in modded with RET (0xC3)
            for addr in [0x421450, 0x421160, 0x421890]:
                self.write_bytes(addr, b"\xC3")

    def purge_obstacles(self) -> int:
        """Removes all non-player obstacles (crates, enemies, barrels) in RAM to provide an unobstructed runway."""
        claw_ptr = self.read_u32(self.profile["claw_ptr_addr"])
        if not claw_ptr:
            return 0
        
        game_ptr = self.read_u32(claw_ptr + 12)
        if not game_ptr:
            return 0
        
        action_plane = self.read_u32(game_ptr + 0x18)
        if not action_plane:
            return 0
        
        node_ptr = self.read_u32(action_plane + 0x14)
        if not node_ptr:
            return 0
        
        purged = 0
        while node_ptr and node_ptr != 0 and purged < 500:
            next_node = self.read_u32(node_ptr)
            obj_ptr = self.read_u32(node_ptr + 8)
            
            if obj_ptr and obj_ptr != 0 and obj_ptr != claw_ptr:
                off_x = self.profile["off_x"]
                off_y = self.profile["off_y"]
                # Move off-screen
                self.write_u32(obj_ptr + off_x, 0xFFFFD8F1) # -9999 as uint32
                self.write_u32(obj_ptr + off_y, 0xFFFFD8F1) # -9999
                # Zero out collision flags
                off_bump = 0xD4 if self.profile_name == "original" else 0xE4
                off_hit = 0xD8 if self.profile_name == "original" else 0xE8
                self.write_u32(obj_ptr + off_bump, 0)
                self.write_u32(obj_ptr + off_hit, 0)
                purged += 1
            
            node_ptr = next_node
        return purged

    def read_state(self) -> Optional[Dict]:
        """Reads a complete snapshot of Claw's player state and game timers."""
        claw_ptr = self.read_u32(self.profile["claw_ptr_addr"])
        if not claw_ptr or claw_ptr == 0:
            return None

        # Read ObjectA position
        x = self.read_i32(claw_ptr + self.profile["off_x"])
        y = self.read_i32(claw_ptr + self.profile["off_y"])
        if x is None or y is None:
            return None

        # Dereference ObjectA->_v -> ObjectV->_p (CPlayerData)
        v_ptr = self.read_u32(claw_ptr + self.profile["off_v"])
        pdata_ptr = None
        if v_ptr and v_ptr != 0:
            pdata_ptr = self.read_u32(v_ptr + self.profile["off_pdata"])

        state = {
            "timestamp": time.time(),
            "x": x,
            "y": y,
            "image": self.read_i32(claw_ptr + self.profile["off_image"]),
            "fall_height": None,
            "ms_count": self.read_i32(self.profile["ms_count_addr"]),
            "frame_time": self.read_i32(self.profile["frame_time_addr"]),
            "running_speed_time": None,
            "jump_height": None,
            "jump_peak_y": None,
            "jump_time": None,
            "jump_press_time": None,
            "direction": None,
            "lives": None,
            "pistol_ammo": None,
            "magic_ammo": None,
            "dynamite_ammo": None,
        }

        if pdata_ptr and pdata_ptr != 0:
            state["fall_height"] = self.read_i32(pdata_ptr + self.profile["p_fall_height"])
            state["running_speed_time"] = self.read_i32(pdata_ptr + self.profile["p_running_speed_time"])
            state["jump_height"] = self.read_i32(pdata_ptr + self.profile["p_jump_height"])
            state["jump_peak_y"] = self.read_i32(pdata_ptr + self.profile["p_jump_peak_y"])
            state["jump_time"] = self.read_i32(pdata_ptr + self.profile["p_jump_time"])
            state["jump_press_time"] = self.read_i32(pdata_ptr + self.profile["p_jump_press_time"])
            state["direction"] = self.read_i32(pdata_ptr + self.profile["p_direction"])
            state["lives"] = self.read_i32(pdata_ptr + self.profile["p_lives"])
            state["pistol_ammo"] = self.read_i32(pdata_ptr + self.profile["p_pistol_ammo"])
            state["magic_ammo"] = self.read_i32(pdata_ptr + self.profile["p_magic_ammo"])
            state["dynamite_ammo"] = self.read_i32(pdata_ptr + self.profile["p_dynamite_ammo"])

        return state

# Install-path fragment that identifies each Windows build. Both builds map an
# executable called CLAW.EXE at 0x00400000 and both run under sway class
# "steam_app_0", so the path is the only thing that tells them apart.
TARGET_PATH_FRAGMENTS = {
    "original": "original-claw",
    "modded": "claw-1.4.5.4",
}

def find_claw_pid(preferred_target: Optional[str] = None) -> Tuple[Optional[int], Optional[str]]:
    """Finds the Wine process with CLAW.EXE mapped at 0x00400000.

    The profile is decided by the INSTALL PATH alone, never by what the caller
    asked for. A previous version fell back to trusting preferred_target when
    the path did not match, which meant that asking for 'modded' while the
    original was still running returned the original's pid labelled 'modded' --
    so a three-way run whose cleanup had not taken would measure the original
    twice and report a control that passed by construction.

    Returns (None, None) rather than the wrong process when preferred_target is
    given and not running.
    """
    import subprocess
    try:
        out = subprocess.check_output(["pgrep", "-i", "-f", "claw"], text=True)
        pids = [int(p.strip()) for p in out.strip().splitlines() if p.strip()]
    except Exception:
        pids = []

    found = []
    for pid in pids:
        maps_path = f"/proc/{pid}/maps"
        if not os.path.exists(maps_path):
            continue
        try:
            with open(maps_path, "r") as f:
                for line in f:
                    if "00400000" not in line or "claw.exe" not in line.lower():
                        continue
                    for name, fragment in TARGET_PATH_FRAGMENTS.items():
                        if fragment in line:
                            found.append((pid, name))
                    break
        except Exception:
            pass

    if preferred_target:
        for pid, name in found:
            if name == preferred_target:
                return pid, name
        return None, None

    return found[0] if found else (None, None)

if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else None
    pid, detected_target = find_claw_pid(target)
    if not pid:
        print("No running Proton CLAW.EXE process found.")
        sys.exit(1)

    print(f"Attached to PID {pid} (Profile: {detected_target})")
    reader = ClawProcessReader(pid, detected_target)
    try:
        while True:
            st = reader.read_state()
            if st:
                print(f"\rX: {st['x']:5d} | Y: {st['y']:5d} | "
                      f"SpeedTimer: {st['running_speed_time']} ms | JumpH: {st['jump_height']}", end="", flush=True)
            else:
                print("\r[Waiting for game level to load / Claw object to spawn...]", end="", flush=True)
            time.sleep(0.02)
    except KeyboardInterrupt:
        print("\nDetached.")
