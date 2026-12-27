#!/usr/bin/env python3
"""port/macos/drive/frames.py: plays levels with the driver and says which pictures came late, and what took the time.

    python3 port/macos/drive/frames.py --levels 301 505 --saves FOLDER --data FOLDER --out FOLDER

Status 0: from the main menu on, and but for the loading of levels, no picture took longer than --most milliseconds (36: 30 a second, and room for the
display's own clock). Status 1: one did, or the game stopped. For each such picture a line has how long it took, how long
the game's thread worked, the parts port/graphics/docs/measuring.md explains, and the functions the time went by in.

--cold empties what macOS keeps of the shaders, as on a first start: the only way to see pictures that wait for a shader.
--at-once plays several levels at a time. They share the card, so use 1 for numbers and more to look for causes.
The saves are copied. The runs are hidden and muted. The display and the sound are not measured here."""
import argparse
import bisect
import collections
import csv
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent.parent
BUILD = ROOT / "build/port/macos"
NM = os.environ.get("PORT_NM", "/opt/homebrew/opt/llvm@22/bin/llvm-nm")
GUEST = 1 << 40                             # port/macos/pass/guest_bias.h
DEEP = 28                                   # record.c
ROW = 16 + 8 * DEEP
LOADING = re.compile(r"a slow frame, .*?: (\d+) ms, .*a level's shaders were made before its first picture")
PARTS = ("game", "push", "vertex", "draw", "record", "compared", "texture", "pipeline", "memory", "wait", "raster", "clear",
         "present", "check", "file", "pace", "second")


def functions(path, moved):
    """The program's functions, (addresses, names), in order."""
    out = []
    text = subprocess.run([NM, "-n", str(path)], capture_output=True, text=True, errors="replace").stdout
    for line in text.split("\n"):
        words = line.split(" ", 2)
        if len(words) == 3 and words[0] and words[1] in "tTwW":
            out.append((int(words[0], 16) + moved, words[2]))
    out.sort()
    return [a for a, _ in out], [n for _, n in out]


class Record:
    """record.c's rows, with the names of the places in them."""

    def __init__(self, path):
        self.bytes = path.read_bytes()
        self.count = len(self.bytes) // ROW
        heads = [struct.unpack_from("<2Q", self.bytes, i * ROW) for i in range(self.count)]
        self.wall = [h[0] / 1000 for h in heads]        # microseconds from here on
        self.worked = [h[1] / 1000 for h in heads]
        self.libraries, self.own = [], ([], [])
        for line in Path(str(path) + ".map").read_text().split("\n")[:-1]:
            start, moved, name = line.split(" ", 2)
            self.libraries.append((int(start, 16), name.rsplit("/", 1)[1]))
            if name.endswith("/loader"):
                self.own = functions(BUILD / "loader", int(moved, 16))
        self.libraries.sort()
        self.starts = [s for s, _ in self.libraries]
        self.game = functions(BUILD / "game.elf", GUEST)
        self.names = {}
        told = Path(str(path) + ".names")
        for line in told.read_text(errors="replace").split("\n")[:-1] if told.exists() else []:
            at, _, name = line.partition(" ")
            self.names[int(at, 16)] = name.lstrip("_")

    def name(self, at):
        if at not in self.names:
            table = self.game if GUEST <= at < GUEST + (1 << 32) else None
            library = bisect.bisect(self.starts, at) - 1
            name = self.libraries[library][1] if library >= 0 else "?"
            if table is None and name == "loader":
                table = self.own
            if table and table[0]:
                name = table[1][max(bisect.bisect(table[0], at) - 1, 0)]
            self.names[at] = name.split("@@")[0].lstrip("?_")
        return self.names[at]

    def between(self, start, end):
        """From START to END: (ms worked, ms by the place it was at, ms by the functions it was within)."""
        at, within, worked = collections.Counter(), collections.Counter(), 0.0
        first = max(bisect.bisect_right(self.wall, start), 1)
        for i in range(first, bisect.bisect_right(self.wall, end)):
            took = (self.wall[i] - self.wall[i - 1]) / 1000
            worked += min(took, (self.worked[i] - self.worked[i - 1]) / 1000)
            names = [self.name(a) for a in struct.unpack_from("<%dQ" % DEEP, self.bytes, i * ROW + 16) if a]
            at[names[0] if names else "?"] += took
            within.update(dict.fromkeys(names, took))
        return worked, at, within


def pictures(path):
    """The rows of HALO2_PORT_GRAPHICS_TIMES that are whole, each with the end of its picture ("end", microseconds) and the
    thread's processor time then ("worked")."""
    rows, end, worked = [], 0, 0
    with open(path, newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if not row.get("cpu"):
                break
            row = {k: int(v) for k, v in row.items()}
            end, worked = end + row["us"], worked + row["cpu"]
            row.update(end=end, worked=worked)
            rows.append(row)
    return rows


def clocks_apart(record, rows):
    """What the record's clock is ahead of the rows'. Both count the thread's processor time from its start, so where a
    picture did some work its end is found in the record."""
    apart = []
    for row in rows:
        i = bisect.bisect_left(record.worked, row["worked"])
        if i < record.count and row["cpu"] > 1500:
            apart.append(record.wall[i] - row["end"])
    return sorted(apart)[len(apart) // 2] if apart else 0


def told(level, out, most):
    """A run's report, and whether it is a good one."""
    result = (out / "result.txt").read_text().strip().split("\n") if (out / "result.txt").exists() else ["no result"]
    rows = pictures(out / "times.tsv")
    # the pictures that waited behind a loading screen, by the log's word for them: the menus' and each level's first
    waits = [int(ms) for ms in LOADING.findall((out / "game.log").read_text(errors="replace"))]
    loads = []
    for i, row in enumerate(rows):
        if waits and abs(row["us"] / 1000 - waits[0]) <= 2:
            loads.append(i)
            waits.pop(0)
    played = [row for i, row in enumerate(rows) if loads and i > loads[0] and i not in loads]
    if len(loads) < 2:
        return "level %d: %s; the level was not reached" % (level, "; ".join(result)), False
    times = sorted(r["us"] / 1000 for r in played)
    late = sorted((r for r in played if r["us"] > most * 1000), key=lambda r: -r["us"])
    lines = ["level %d: %d pictures, %d longer than %g ms; the middle one %.1f, 99 of 100 under %.1f, the longest %.1f. "
             "Loading: %s s. %s" % (level, len(played), len(late), most, times[len(times) // 2], times[int(len(times) * .99)],
                                    times[-1], " + ".join("%.1f" % (rows[i]["us"] / 1e6) for i in loads), result[-1])]
    if late:
        record = Record(out / "record.bin")
        apart = clocks_apart(record, rows)
        for row in late[:12]:
            worked, at, within = record.between(row["end"] - row["us"] + apart, row["end"] + apart)
            parts = ", ".join("%s %d" % (p, row[p] // 1000) for p in PARTS if row.get(p, 0) >= 2000)
            lines += ["  %6.1f s: %.1f ms, %.1f of them worked; %d draws; %s" % (row["end"] / 1e6, row["us"] / 1000, worked,
                                                                          row["draws"], parts),
                      "    at " + ", ".join("%s %.0f" % (n[:48], t) for n, t in at.most_common(5)),
                      "    within " + ", ".join("%s %.0f" % (n[:48], t) for n, t in within.most_common(24)[6:])]
    return "\n".join(lines), not late and "0 faults" in result[-1]


def cold_program(out):
    """The application's copy under a name of its own, for which macOS has kept no shader: its loader."""
    app, name = out / "Cold.app", "local.halo2-port-cold-%d-%s" % (os.getpid(), out.name)
    subprocess.run(["cp", "-Rc", str(BUILD / "Halo 2 Port.app"), str(app)], check=True)
    shutil.copy2(BUILD / "loader", app / "Contents/MacOS/loader")
    about = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    about["CFBundleIdentifier"] = name
    (app / "Contents/Info.plist").write_bytes(plistlib.dumps(about))
    for part in (app / "Contents/MacOS/loader", app):
        subprocess.run(["codesign", "--force", "--sign", "-", str(part)], check=True, capture_output=True)
    return app, name


def play(level, args):
    out = Path(args.out).resolve() / str(level)
    out.parent.mkdir(parents=True, exist_ok=True)
    words = [sys.executable, str(HERE / "driven.py"), "--level", str(level), "--saves", args.saves, "--data", args.data,
             "--seconds", str(args.seconds), "--out", str(out), "--record"]
    for setting in args.env:
        words += ["--env", setting]
    app = name = None
    if args.cold:
        holder = Path(args.out).resolve() / ("cold-%d" % level)
        shutil.rmtree(holder, ignore_errors=True)
        holder.mkdir(parents=True)
        app, name = cold_program(holder)
        words += ["--program", str(app / "Contents/MacOS/loader")]
    subprocess.run(words, stdout=subprocess.DEVNULL)
    if args.cold:
        kept = subprocess.run(["getconf", "DARWIN_USER_CACHE_DIR"], capture_output=True, text=True).stdout.strip()
        if kept:
            shutil.rmtree(Path(kept) / name, ignore_errors=True)
        shutil.rmtree(app.parent, ignore_errors=True)
    report, good = told(level, out, args.most)
    if not args.keep:
        (out / "record.bin").unlink(missing_ok=True)    # some 230 KB a second
    (out / "frames.txt").write_text(report + "\n")
    print(report, flush=True)
    return good


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--levels", type=int, nargs="+", required=True)
    ap.add_argument("--saves", required=True, help="a folder of saves with one profile")
    ap.add_argument("--data", required=True, help="the folder with maps and default.xbe")
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=300)
    ap.add_argument("--most", type=float, default=36, metavar="MS")
    ap.add_argument("--at-once", type=int, default=1)
    ap.add_argument("--cold", action="store_true")
    ap.add_argument("--keep", action="store_true", help="keep the records")
    ap.add_argument("--env", action="append", default=[], metavar="NAME=VALUE", help="a setting for the game")
    args = ap.parse_args()
    with ThreadPoolExecutor(args.at_once) as pool:
        good = list(pool.map(lambda level: play(level, args), args.levels))
    print("%d of %d levels without a late picture" % (sum(good), len(good)))
    return 0 if all(good) else 1


if __name__ == "__main__":
    sys.exit(main())
