"""`python -m scripts.make_cards "<clone of Open Duelyst>" [names…]`: the
animated cards of world 2's creatures, in bot/data/cards.

Their sprites come from Duelyst, whose sources and art were released under
CC0 (github.com/open-duelyst/duelyst): free to use, change and publish. Each
entry of bestiary.json names its `sprite` (app/resources/units), sometimes with
a `recolor` (ImageMagick options).

A card is the sprite's resting animation over its zone's colors, enlarged by
a whole number so the pixels stay square. The zodiac's signs stand under a
night sky in their element's colors, with their constellation (SIGNS).
Needs ImageMagick (`brew install imagemagick`), on the Mac only."""
import plistlib
import random
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from bot.bestiary import ENTRIES, ZONES, picture_name
from bot.pictures import FOLDER

WIDTH, HEIGHT = 640, 480
DELAY = 9  # hundredths of a second per frame
MAX_SCALE = 10
BANDS = 9  # steps of the background's gradient

# A sign's sky: top, horizon, ground.
SKIES = {
    "feu": ("#1d1030", "#a8433a", "#3a1420"),
    "terre": ("#15182c", "#8a7442", "#2b2418"),
    "air": ("#161c42", "#7f93d6", "#2a3366"),
    "eau": ("#0b1538", "#2f7fb0", "#102a55"),
    "ophi": ("#150a28", "#8b4bb5", "#25103d"),
}


@dataclass(frozen=True)
class Sign:
    scale: int
    stars: tuple[tuple[float, float], ...]  # its constellation, in a unit square
    links: tuple[tuple[int, int], ...]
    x: int = 0  # the creature's distance from the middle, in the sprite's pixels
    other: tuple[str, int, bool, str] | None = None  # a second sprite: name, x, mirrored, recolor


SIGNS = {
    "Aries": Sign(7, ((.05, .62), (.55, .25), (.82, .38), (.92, .62)), ((0, 1), (1, 2), (2, 3))),
    "Taurus": Sign(7, ((.05, .05), (0, .42), (.42, .52), (.40, .66), (.52, .68), (.72, .74), (.98, .95)),
                   ((0, 2), (1, 3), (2, 4), (3, 4), (4, 5), (5, 6))),
    "Gemini": Sign(5, ((.28, .05), (.62, 0), (.25, .38), (.68, .34), (.12, .85), (.38, .92), (.62, .9), (.88, .8)),
                   ((0, 1), (0, 2), (1, 3), (2, 3), (2, 4), (2, 5), (3, 6), (3, 7)),
                   x=-27, other=("boss_dissonance", 27, True, "")),
    "Cancer": Sign(8, ((.5, 0), (.5, .42), (.48, .6), (.08, 1), (.95, .92)), ((0, 1), (1, 2), (2, 3), (2, 4))),
    "Leo": Sign(7, ((.95, .16), (.82, 0), (.66, .1), (.64, .34), (.76, .48), (.78, .78), (.22, .52), (0, .82), (.2, .86)),
                ((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (3, 6), (6, 7), (7, 8), (8, 5), (6, 8))),
    "Virgo": Sign(6, ((1, .1), (.74, .3), (.52, .38), (.4, .12), (.38, .62), (.3, .98), (.1, .5), (0, .72), (.62, .72)),
                  ((0, 1), (1, 2), (2, 3), (2, 4), (4, 5), (4, 6), (6, 7), (4, 8))),
    "Libra": Sign(7, ((.5, 0), (.12, .32), (.86, .3), (0, .9), (.94, .84)), ((0, 1), (0, 2), (1, 2), (1, 3), (2, 4))),
    "Scorpio": Sign(8, ((.98, 0), (1, .2), (.94, .38), (.76, .28), (.66, .38), (.56, .66), (.5, .9), (.3, 1), (.1, .92),
                        (.06, .72), (.16, .66)),
                    ((0, 3), (1, 3), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, 9), (9, 10))),
    "Sagittarius": Sign(5, ((.5, 0), (.36, .3), (.68, .28), (.16, .4), (.1, .66), (.36, .8), (.76, .76), (.96, .56)),
                        ((0, 1), (0, 2), (1, 2), (1, 3), (3, 4), (4, 5), (1, 5), (5, 6), (2, 6), (6, 7), (2, 7))),
    "Capricorn": Sign(8, ((1, .05), (.94, .24), (.62, .9), (.5, 1), (.1, .5), (0, .34), (.46, .36)),
                      ((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 1))),
    "Aquarius": Sign(6, ((1, .3), (.74, .1), (.52, .2), (.42, .06), (.34, .22), (.3, .56), (.12, .66), (.06, .94), (.6, .66)),
                     ((0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7), (1, 8))),
    "Pisces": Sign(6, ((.2, 0), (.06, .12), (.14, .28), (.28, .2), (.1, .98), (.5, .74), (.8, .62), (.92, .7), (1, .58), (.9, .48)),
                   ((0, 1), (1, 2), (2, 3), (3, 0), (2, 4), (4, 5), (5, 6), (6, 7), (7, 8), (8, 9), (9, 6)),
                   x=-20, other=("neutral_koi", 20, True, "-modulate 100,120,194")),
    "Ophiuchus": Sign(6, ((.5, 0), (.22, .24), (.8, .26), (.26, .7), (.76, .72), (0, .56), (.04, .86), (1, .4), (.9, .98)),
                      ((0, 1), (0, 2), (1, 3), (2, 4), (3, 4), (1, 5), (3, 6), (2, 7), (4, 8)),
                      x=17, other=("f4_gloomchaser", -31, False, "-modulate 150,120,110")),
}


def magick(*args) -> str:
    done = subprocess.run(["magick", *map(str, args)], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[:400])
    return done.stdout


class Sprite:
    """A unit's resting animation: where its frames are in its sheet."""

    def __init__(self, units: Path, name: str, flip: bool = False, recolor: str = ""):
        self.sheet = units / f"{name}.png"
        frames = plistlib.loads((units / f"{name}.plist").read_bytes())["frames"]
        poses: dict[str, list] = {}
        for key, frame in sorted(frames.items()):
            pose = re.fullmatch(r".+_([a-z]+)_\d+\.png", key, re.IGNORECASE)
            if pose:
                poses.setdefault(pose[1].lower(), []).append(tuple(map(int, re.findall(r"-?\d+", frame["frame"]))))
        self.frames = poses.get("breathing") or poses["idle"]
        self.edits = [*recolor.split(), *(["-flop"] if flip else [])]
        # What it fills over the whole animation, in a frame.
        box = magick(*(a for n in range(len(self.frames)) for a in self.frame(n)),
                     "-background", "none", "-flatten", "-format", "%@", "info:")
        self.width, self.height, self.left, self.top = map(int, re.findall(r"\d+", box))

    def frame(self, number: int) -> list:
        x, y, w, h = self.frames[number % len(self.frames)]
        return ["(", self.sheet, "-crop", f"{w}x{h}+{x}+{y}", "+repage", *self.edits, ")"]

    def placed(self, number: int, middle: int, bottom: int) -> list:
        return [*self.frame(number), "-geometry",
                f"{middle - self.width // 2 - self.left:+d}{bottom - self.height - self.top:+d}", "-composite"]


def points(spots) -> list:
    return [a for x, y in spots for a in ("-draw", f"point {x},{y}")]


def line(start: tuple[int, int], end: tuple[int, int]) -> set[tuple[int, int]]:
    steps = max(abs(end[0] - start[0]), abs(end[1] - start[1]), 1)
    return {tuple(round(a + (b - a) * n / steps) for a, b in zip(start, end)) for n in range(steps + 1)}


def plain_scene(units: Path, entry: dict):
    """A creature in the middle of its zone's colors."""
    sprite = Sprite(units, entry["sprite"], recolor=entry.get("recolor", ""))
    scale = max(3, min(MAX_SCALE, 560 // sprite.width, 420 // sprite.height))
    width, height = -(-WIDTH // scale), -(-HEIGHT // scale)
    center, edge = ZONES[entry["zone"]].colors
    background = ["-size", f"{width}x{height}", "radial-gradient:white-black", "+dither", "-posterize", BANDS,
                  "+level-colors", f"{edge},{center}"]
    frames = [sprite.placed(n, width // 2, (height + sprite.height) // 2) for n in range(len(sprite.frames))]
    return scale, background, frames


def sign_scene(units: Path, entry: dict):
    """A sign under its constellation, whose stars twinkle."""
    sign = SIGNS[entry["name"]]
    width, height = -(-WIDTH // sign.scale), -(-HEIGHT // sign.scale)
    floor = height - max(8, height // 8)
    top, horizon, ground = SKIES[entry["zone"]]
    cast = [(Sprite(units, entry["sprite"], recolor=entry.get("recolor", "")), sign.x)]
    if sign.other:
        name, x, flip, recolor = sign.other
        cast.append((Sprite(units, name, flip, recolor), x))
    stars = [(round(width * (.1 + .8 * x)), round(height * (.07 + .5 * y))) for x, y in sign.stars]
    links = sorted(set().union(*(line(stars[a], stars[b]) for a, b in sign.links)))
    background = [
        "-size", f"{width}x{height}", f"xc:{ground}",
        "(", "-size", "1x11", f"gradient:{top}-{horizon}", "-filter", "point", "-resize", f"{width}x{floor - 5}!", ")",
        "-gravity", "north", "-composite", "-gravity", "northwest", "-fill", "#e8c06a88", *points(links),
    ]
    count = max(len(s.frames) for s, _ in cast)
    rng = random.Random(entry["name"])  # the same sky each time
    far = [(rng.randrange(width), rng.randrange(int(height * .75)), rng.randrange(count)) for _ in range(34)]
    frames = []
    for n in range(count):
        faint = [(x, y) for x, y, t in far if 3 <= (n - t) % count < count - 3]
        bright = [(x, y) for x, y, t in far if not 3 <= (n - t) % count < count - 3]
        shining = [(x, y) for i, (x, y) in enumerate(stars) if (n + 3 * i) % count < count // 3]
        frames.append([
            "-fill", "#ffffff55", *points(faint), "-fill", "#ffffffdd", *points(bright),
            "-fill", "#ffe9a8", *points(stars),
            *points((x + a, y + b) for x, y in shining for a, b in ((-1, 0), (1, 0), (0, -1), (0, 1))),
            "-fill", "#ffffff", *points(shining),
            *(a for sprite, x in cast for a in sprite.placed(n, width // 2 + x, floor)),
        ])
    return sign.scale, background, frames


def make(units: Path, entry: dict) -> str | None:
    """Writes a creature's card; what went wrong, if anything."""
    try:
        scale, background, frames = (sign_scene if entry["name"] in SIGNS else plain_scene)(units, entry)
        with TemporaryDirectory() as folder:
            still, strip, colors = (Path(folder) / f"{n}.png" for n in ("still", "strip", "colors"))
            magick(*background, "-depth", 8, f"png24:{still}")
            magick(*(a for f in frames for a in ("(", still, *f, ")")), "-append", "+repage", "-depth", 8, f"png24:{strip}")
            if int(magick(strip, "-unique-colors", "-format", "%w", "-write", f"png24:{colors}", "info:")) > 255:
                magick(colors, "+dither", "-colors", 255, f"png24:{colors}")
            size = magick("identify", "-format", "%w %h", still).split()
            # Exact colors: -layers optimize would reduce them again, hence its two halves.
            magick(strip, "-crop", f"{size[0]}x{size[1]}", "+repage", "+dither", "-treedepth", 8, "-remap", colors,
                   "-sample", f"{scale * 100}%", "-crop", f"{WIDTH}x{HEIGHT}+0+0", "+repage",
                   "-set", "delay", DELAY, "-loop", 0,
                   "-layers", "optimize-frame", "-layers", "optimize-transparency", FOLDER / picture_name(entry["name"]))
    except (OSError, KeyError, RuntimeError) as error:
        return f"{entry['name']}: {error!r}"


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    units = Path(sys.argv[1]).expanduser() / "app" / "resources" / "units"
    entries = [e for e in ENTRIES if not sys.argv[2:] or e["name"] in sys.argv[2:]]
    FOLDER.mkdir(exist_ok=True)
    with ThreadPoolExecutor(6) as workers:
        failed = [f for f in workers.map(lambda e: make(units, e), entries) if f]
    wanted = {picture_name(e["name"]) for e in ENTRIES}
    for extra in [p for p in FOLDER.glob("*.gif") if p.name not in wanted]:
        extra.unlink()  # a creature renamed or gone
    for problem in failed:
        print(f"  error: {problem}")
    size = sum(p.stat().st_size for p in FOLDER.glob("*.gif"))
    print(f"{len(entries) - len(failed)} cards made, {size / 1e6:.1f} MB in {FOLDER}")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
