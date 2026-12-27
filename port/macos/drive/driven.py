#!/usr/bin/env python3
"""port/macos/drive/driven.py: a level of the campaign, played on the Mac by port/play's driver.

port/play/drive.py plays the campaign on Linux from inside port/link.py's sampler. The game is the same here; only the
reading differs. This file starts the Mac's loader hidden and muted, reads the same values through look.c, and gives each
reading to the driver as port/winplay/driven.py does for the Windows program. The driver's presses go into the gamepad
script that the game follows. Nothing is written into the game's memory.

    python3 port/macos/drive/driven.py --level 305 --saves FOLDER --data FOLDER --seconds 900 --out FOLDER

Run link_game.py and build_host.py first. --saves: the saves (a folder that holds u) with one profile, which is copied;
the copy's level list is opened up to the last level. The run's folder gets drive.log, game.log, followed.txt, frames/
and result.txt. Status 1: the game ended before its time, or stopped with a fault."""
import argparse
import hashlib
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PORT = HERE.parent.parent
ROOT = PORT.parent
BUILD = ROOT / "build/port/macos"
LLVM = "/opt/homebrew/opt/llvm@22/bin"
sys.dont_write_bytecode = True
sys.path[:0] = [str(PORT), str(PORT / "play")]
os.environ["PATH"] = LLVM + os.pathsep + os.environ["PATH"]
os.environ.setdefault("PORT_NM", LLVM + "/llvm-nm")

from linker.scripts import read_scripts, script_globals  # noqa: E402
from linker.watches import WatchList, watched_row  # noqa: E402
import drive  # noqa: E402
from driver import levels as level_ways  # noqa: E402
from driver.levels import later  # noqa: E402

# the campaign's levels by their map ids, in the game's order
LEVELS = (1, 101, 105, 301, 305, 401, 405, 501, 505, 601, 605, 701, 705, 801, 805)
SAMPLE = 0.12
# title, profile, main menu, the campaign's levels, the level the list opens on, easy
MENUS = """screen:0x9 tap start-button
screen:0xa focus 2
screen:0xa:2 tap a-button
maybe:0x14 tap a-button
screen:0x6 focus 1
screen:0x6:1 tap a-button
screen:0xda focus 1
screen:0xda:1 tap a-button
screen:0xb tap a-button
screen:0xc focus 1
screen:0xc:1 tap a-button
"""
FAULT_RE = re.compile(r"^STOP|the image lacks|crashed|crash:|SIGSEGV|SIGBUS|SIGILL|SIGABRT")
SIGNATURE = b"port save signature\0\0"          # port/runtime/save_signatures.c
PROFILE_LEVEL, PROFILE_FURTHEST = 0x5c, 0xec    # the level the list opens on; the furthest at each difficulty


def first_goal(level):
    """The driver's first goal in a level, or None for the first two, which have none."""
    number = LEVELS.index(level) + 1
    if number < 3:
        return None
    lists = [part.GOALS for part in level_ways.WITH_WAYS] + [part["goals"] for part in later.LEVELS.values()]
    return lists[number - 3][0]


def open_levels(root, level):
    """The profile's list of levels opened to the last one, with the focus on level."""
    path = next(Path(root, "u").glob("*/profile"))
    data = bytearray(path.read_bytes()[:-20])
    struct.pack_into("<i", data, PROFILE_LEVEL, level)
    struct.pack_into("<4i", data, PROFILE_FURTHEST, *[LEVELS[-1]] * 4)
    path.write_bytes(bytes(data) + hashlib.sha1(SIGNATURE + data).digest())


class Reader:
    """look.c's answers."""

    def __init__(self, path):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.settimeout(20)      # (an answer takes less than a millisecond)
        self.socket.connect(path)

    def exactly(self, size):
        parts = bytearray()
        while len(parts) < size:
            part = self.socket.recv(size - len(parts))
            if not part:
                raise OSError("the game has gone")
            parts += part
        return bytes(parts)

    def read(self, address, size):
        if not address or address < 0 or size <= 0:
            return None
        self.socket.sendall(struct.pack("<2I", address & 0xffffffff, size))
        got = struct.unpack("<I", self.exactly(4))[0]
        return self.exactly(got) if got else None


class Sampler(WatchList):
    """The driver's readings of the running game."""
    chains = "none"

    def __init__(self, image, specs):
        self.every = SAMPLE
        self.script_addrs = script_globals(image)
        self.start_watches(image, None, specs)


class View:
    """What the driver gets with each reading: the names it uses of link.py's SampleView."""

    def __init__(self, sampler, words):
        self.sampler, self.words = sampler, words
        self.pid, self.seconds, self.scripts, self.reads, self.errors = None, 0.0, None, {}, []

    def watch(self, *specs):
        return self.sampler.add_watches(specs, self.seconds)

    def take(self, read, seconds, errors):
        self.seconds, self.errors = seconds, errors
        self.scripts = read_scripts(read, self.sampler.script_addrs)
        watches = self.sampler.watches
        self.reads = dict(zip((w[0] for w in watches), watched_row(read, watches) or ()))


def build_library(name):
    """NAME.c as a library, made again when it has changed."""
    source, made = HERE / (name + ".c"), BUILD / (name + ".dylib")
    if not made.exists() or made.stat().st_mtime < source.stat().st_mtime:
        part = "%s.%d" % (made, os.getpid())
        subprocess.run(["/usr/bin/clang", "-O2", "-Wall", "-dynamiclib", str(source), "-o", part], check=True)
        os.replace(part, made)
    return made


def environment(args, out, look_at):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HALO2_PORT_")}
    env.update(HALO2_PORT_WINDOW="0", HALO2_PORT_SOUND_OUTPUT="none", HALO2_PORT_GRAPHICS="vulkan", HALO2_PORT_GAMEPADS="0",
               HALO2_PORT_WINDOW_PLAYER="first", HALO2_PORT_ROOT=str(out / "root"), HALO2_PORT_DRIVE_D=args.data,
               HALO2_PORT_XBE=args.data + "/default.xbe", HALO2_PORT_FRAME_FILE=str(out / "frame.bmp"),
               HALO2_PORT_FRAME_FILE_SECONDS="2", HALO2_PORT_SLOW_FRAMES="100",
               HALO2_PORT_GAMEPAD_SCRIPT=str(out / "followed.txt"), HALO2_PORT_GAMEPAD_SCRIPT_FOLLOW="1",
               HALO2_PORT_MACOS_LOOK=look_at, DYLD_INSERT_LIBRARIES=str(build_library("look")))
    if args.record:
        env.update(HALO2_PORT_GRAPHICS_TIMES=str(out / "times.tsv"), HALO2_PORT_MACOS_RECORD=str(out / "record.bin"),
                   DYLD_INSERT_LIBRARIES="%s:%s" % (build_library("look"), build_library("record")))
    env.update(e.partition("=")[::2] for e in args.env)
    return env


def play(args, out):
    """The level played until the time is up or the game ends: (seconds, why it ended, the driver's view)."""
    os.environ["HALO2_PORT_DRIVE_D"] = args.data        # the driver plans its ways over the player's own maps
    look_at = "/tmp/halo2-look-%d" % os.getpid()        # a socket's path has 103 letters at most
    words = ["--script", str(out / "followed.txt"), "--log", str(out / "drive.log")]
    goal = first_goal(args.level)
    for option in args.opt + ([] if goal is None or args.opt and any(o.startswith("resume=") for o in args.opt)
                              else ["resume=%s" % goal]):
        words += ["--opt", option]
    view = View(Sampler(BUILD / "game.elf", list(drive.WATCHES)), words)
    began, begun, reader, seen, pictured = time.time(), False, None, 0, 0.0
    with open(out / "game.log", "wb") as log:
        game = subprocess.Popen([args.program, str(BUILD / "game.elf")], cwd=ROOT, stdin=subprocess.DEVNULL,
                                env=environment(args, out, look_at), stdout=log, stderr=subprocess.STDOUT)
        view.pid = game.pid
        why = "the time was up"
        try:
            while time.time() - began < args.seconds:
                time.sleep(0.02)
                now = time.time() - began
                if game.poll() is not None:
                    why = "the game ended by itself, status %d" % game.returncode
                    break
                if now - pictured >= args.every:
                    pictured = now
                    subprocess.run(["/usr/bin/sips", "-Z", "320", "-s", "format", "png", str(out / "frame.bmp"), "--out",
                                    str(out / "frames" / ("%05d.png" % now))], capture_output=True)
                if reader is None:
                    # (until then the loader may begin itself anew, host/window.c)
                    if b"constructors done" not in (out / "game.log").read_bytes():
                        continue
                    try:
                        reader = Reader(look_at)
                    except OSError:
                        time.sleep(0.2)
                        continue
                    # drive.py's memory(), which reads /proc on Linux
                    memory = reader.read
                    load = drive.Beside.load

                    def loaded(beside):
                        made = load(beside)
                        made.memory = memory
                        return made
                    drive.Beside.load = loaded
                if not begun:
                    drive.begin(view)
                    begun = True
                if now - view.seconds < SAMPLE:
                    continue
                lines = (out / "game.log").read_text(errors="replace").split("\n")[:-1]
                view.take(reader.read, now, lines[seen:])
                seen = len(lines)
                drive.sample(view)
        except OSError as e:
            time.sleep(1)
            why = "%s, status %s" % (e, game.poll())
        except KeyboardInterrupt:
            why = "stopped by hand"
        finally:
            if game.poll() is None:
                game.kill()
            game.wait()
            if begun:
                drive.end(view)
            if os.path.exists(look_at):
                os.unlink(look_at)
    return time.time() - began, why, view


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--level", type=int, required=True, choices=LEVELS)
    ap.add_argument("--saves", required=True, help="a folder of saves with one profile; it is copied")
    ap.add_argument("--data", required=True, help="the folder with maps and default.xbe")
    ap.add_argument("--out", required=True, help="the run's folder, made anew")
    ap.add_argument("--seconds", type=float, default=900)
    ap.add_argument("--every", type=float, default=15, help="seconds between two pictures")
    ap.add_argument("--opt", action="append", default=[], metavar="NAME=VALUE", help="an option of the driver")
    ap.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="a setting for the game")
    ap.add_argument("--record", action="store_true", help="record what the game's thread does (frames.py)")
    ap.add_argument("--program", default=str(BUILD / "loader"), help="another copy of the loader")
    args = ap.parse_args()
    out = Path(args.out).resolve()
    if out.exists() and any(out.iterdir()) and not (out / "followed.txt").exists():
        ap.error("--out: not a folder of an earlier run")
    shutil.rmtree(out, ignore_errors=True)
    (out / "frames").mkdir(parents=True)
    shutil.copytree(Path(args.saves) / "u", out / "root/u")
    open_levels(out / "root", args.level)
    (out / "followed.txt").write_text(MENUS)
    seconds, why, view = play(args, out)
    shutil.rmtree(out / "root", ignore_errors=True)     # it holds copies of the game's data
    game = (out / "game.log").read_text(errors="replace").split("\n")
    faults = [line for line in game if FAULT_RE.search(line)]
    told = (out / "drive.log").read_text().split("\n") if (out / "drive.log").exists() else []
    failed = sum("the driver failed" in line for line in told)
    result = ["level %d: %.0f s, %s" % (args.level, seconds, why),
              "game tick %s; %d driver failures; %d faults" % ((view.scripts or ("-",))[0], failed, len(faults))]
    result += faults[:5]
    (out / "result.txt").write_text("\n".join(result) + "\n")
    print("\n".join(result))
    return 1 if faults or why.startswith(("the game", "[")) else 0


if __name__ == "__main__":
    sys.exit(main())
