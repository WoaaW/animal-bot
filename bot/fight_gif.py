"""A fight of world 2 as one animated GIF, drawn from what bot/combat.py
logged: nothing here decides anything. bot/cogs/fights.py sends it above the
round by round account.

The drawing runs in a process of its own (`python -m bot.fight_gif`, the
fight as JSON in, the GIF out), at low priority and one at a time, so the bot
keeps answering: about a second and 35 MB on the Pi. That process imports
neither discord.py nor the database: keep this module's imports light.

Creatures, lands and sparks come ready to draw from bot/data/fight_art
(scripts/make_fight_art.py). Everything is drawn with one byte a pixel, the
color's number in the GIF's palette, and each frame only stores the pixels
that changed."""

import asyncio
import importlib.util
import io
import json
import logging
import os
import re
import sys
from bisect import bisect_right
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

ART = Path(__file__).parent / "data" / "fight_art"
WIDTH, HEIGHT, SCALE = 384, 216, 2  # drawn size, then enlarged so the pixels stay square
TICK = 7  # hundredths of a second per frame
HOLD = 6000  # of the last one, should Discord play the GIF in a loop anyway
LAND_COLORS = 60
POSE_FRAMES = {"attack": 8, "death": 8, "hit": 1}  # a pose's frames kept by make_fight_art; rest keeps all
HIT = 4  # the frame of an attack that lands
MAX_BYTES = 9_000_000  # Discord refuses a bot's files past 10 MB
TIMEOUT = 30  # seconds
MAX_WAITING = 4  # fights waiting for their GIF; the next ones go without

# ---------------------------------------------------------------- in the bot


@dataclass(frozen=True)
class Movie:
    gif: bytes  # played once
    end: bytes  # its last image (PNG), to put in its place
    seconds: float  # until that last image


def available() -> bool:
    return ART.is_dir() and importlib.util.find_spec("PIL") is not None


def script(result, land: str) -> dict | None:
    """What the drawing needs of a combat.FightResult, as plain JSON. None
    when a creature has no art."""
    places = {id(f): n for n, f in enumerate(result.fighters)}
    boss = result.boss if result.boss.boss else None
    fighters = []
    for n, f in enumerate(result.fighters):
        art = (f.image or "").rpartition("/")[2].removesuffix(".gif")
        if not art or not (ART / f"{art}.png").is_file():
            log.warning("No fight art for %s", f.name)
            return None
        side = int(n >= len(result.team))
        fighters.append({
            "name": f.name, "art": art, "side": side, "row": f.row, "boss": f is boss, "clone": f.summoned,
            # The young of a boss borrow its picture.
            "small": bool(side and boss and f is not boss and f.image == boss.image),
        })
    return {
        "won": result.won, "land": land, "fighters": fighters,
        "start": [*(result.initial_team_hp or [f.max_hp for f in result.team]),
                  *(-1 if late else f.max_hp for f, late in zip(result.enemies, _late(result)))],
        "rounds": [[[e.kind, e.text, places.get(id(e.actor)), places.get(id(e.target)), list(e.hp)] for e in rnd.events]
                   for rnd in result.rounds],
    }


def _late(result) -> list[bool]:
    """Which enemies arrive during the fight."""
    first = next((e.hp for rnd in result.rounds for e in rnd.events if e.hp), ())
    return [hp < 0 for hp in first[len(result.team):]] or [False] * len(result.enemies)


_lock = asyncio.Lock()
_waiting = 0


async def make(data: dict) -> Movie | None:
    """The fight's GIF, or None (logged) when it can't be made: the fight is then told
    without it."""
    global _waiting
    if _waiting >= MAX_WAITING:
        return None
    _waiting += 1
    try:
        async with _lock:
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "bot.fight_gif", cwd=Path(__file__).parent.parent,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, errors = await asyncio.wait_for(process.communicate(json.dumps(data).encode()), TIMEOUT)
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        if process.returncode:
            log.warning("Fight GIF failed: %s", errors.decode(errors="replace").strip()[-500:])
            return None
        sizes, _, files = out.partition(b"\n")
        length, seconds = json.loads(sizes)
        if length <= MAX_BYTES:
            return Movie(files[:length], files[length:], seconds)
        log.warning("Fight GIF too heavy: %d bytes", length)
    except (OSError, TimeoutError, asyncio.TimeoutError) as error:
        log.warning("Fight GIF failed: %r", error)
    finally:
        _waiting -= 1
    return None


# ---------------------------------------------------------------- when things happen


class Actor:
    """A fighter: its place on the ground and what it goes through, in frames."""

    def __init__(self, number: int, who: dict, pose: dict):
        self.number, self.name = number, who["name"]
        self.side, self.front, self.boss = who["side"], who["row"] == 1, who["boss"]
        self.wide, self.tall = pose["wide"], pose["tall"]
        self.deaths = len(pose["death"])
        self.x = self.y = 0
        self.attacks: list[tuple[int, int | None]] = []  # (first frame, target; None: all of them)
        self.hits: list[int] = []
        self.lives: list[list] = []  # [first frame, frame it falls or None]

    def fallen(self, frame: int) -> int | None:
        """None while it stands, else how long ago it fell (or -1: not there)."""
        for start, end in reversed(self.lives):
            if frame >= start:
                return None if end is None or frame < end else frame - end
        return -1


def plain(text: str) -> str:
    """A line of the log in the font's letters: no emoji, no markdown."""
    text = re.sub(r"<a?:\w+:\d+>", "", text).replace("œ", "oe").replace("Œ", "Oe").replace("’", "'").replace("…", "...")
    text = re.sub(r"[  ]", " ", text).encode("latin-1", "ignore").decode("latin-1")
    return " ".join(re.sub(r"[^\w\s'.,:;!?+%()-]", "", text).split()).replace(" :", " :").strip()


class Timeline:
    """The fight's events laid out over the frames."""

    def __init__(self, data: dict, actors: list[Actor]):
        self.actors = actors
        self.hp = [(0, list(data["start"]))]  # from each frame on, in order
        self.labels: list[tuple[int, int, str, str]] = []  # frame, fighter, text, color
        self.captions: list[tuple[int, int, str]] = []  # frame, importance, text
        self.shots: list[tuple[int, int, int]] = []  # frame, from, to
        self.sparks: list[tuple[int, int, bool]] = []  # frame, on, critical
        self.shakes: list[int] = []
        self.marks: list[tuple[int, int]] = []  # frame, the enemy marked from then on
        self.rounds: list[int] = []  # first frames
        for actor, hp in zip(actors, data["start"]):
            if hp > 0:
                actor.lives.append([0, None])
        now = 7
        for events in data["rounds"]:
            now = self._round(events, now)
        self.end = now + 6  # the result appears
        self.length = self.end + 15
        self._choose_captions()
        # What's left of each one's hit points, over the most it has had.
        self.moments, self.shares, most = [at for at, _ in self.hp], [], [0] * len(actors)
        for _, hp in self.hp:
            most = [max(m, v) for m, v in zip(most, hp)]
            self.shares.append([max(0, v) / m if m > 0 else 0 for v, m in zip(hp, most)])

    def _round(self, events: list, now: int) -> int:
        """Lay out a round from the frame `now` on; the next one's first frame."""
        big = any(e[0] in ("ko", "fall", "sweep", "revive") for e in events)
        step = 2 if big else 1  # between two attacks: a dull round goes faster
        self.rounds.append(now)
        impact, last, enemies_act = now + HIT, None, False
        for kind, text, actor, target, hp in events:
            if kind in ("attack", "crit", "hurt", "dodge", "sweep") and actor is not None and actor != target:
                theirs = kind in ("hurt", "sweep") or bool(self.actors[actor].side)
                if enemies_act and not theirs:  # the team answers once the enemies are done
                    now = max(now, impact) + 1
                enemies_act = theirs
                if kind != "sweep" and last == actor:  # another hit of the same attack
                    impact += 1 + big
                    now = max(now, impact - HIT + step)
                else:
                    attacks = self.actors[actor].attacks
                    start = max(now, attacks[-1][0] + 6) if attacks else now
                    attacks.append((start, target))
                    impact = start + HIT
                    now = start + step + 2 * (kind == "sweep")
                last = actor
                if target is not None:
                    if not self.actors[actor].front:
                        self.shots.append((impact - 2, actor, target))
                    if kind != "dodge":
                        self.sparks.append((impact, target, kind == "crit"))
            self._tell(kind, text, actor, target, impact)
            self._hit_points(kind, target, hp, impact)
        return max(now, impact) + (2 if big else 1)

    def _tell(self, kind: str, text: str, actor: int | None, target: int | None, at: int) -> None:
        if kind == "dodge":
            self.labels.append((at, target, "Esquive", "dodge"))
        elif kind == "block" and target is not None:
            if not (self.labels and self.labels[-1][1:3] == (target, "Bloqué")):
                self.labels.append((at, target, "Bloqué", "dodge"))
        elif kind == "sweep":
            self.shakes.append(at)
        elif kind == "mark":
            self.marks.append((at, target))
        if kind == "sweep":
            self.captions.append((at - 3, 2, plain(text)))
        elif kind in ("fall", "revive"):
            self.captions.append((at, 3, plain(text)))
        elif kind == "hurt" and "✨" in text:
            abilities = [plain(part) for part in text.split("✨")[1:]]
            if None not in (actor, target) and self.actors[actor].side == self.actors[target].side:  # one of its own
                self.captions.append((at, 2, f"{abilities[0]} : {self.actors[actor].name} frappe {self.actors[target].name} !"))
            else:
                self.captions.append((at, 2, abilities[-1]))
        elif kind in ("item", "skip", "heal", "effect", "block", "mark") and text:
            self.captions.append((at, 1 if kind in ("effect", "skip") or "✨" not in text else 2, plain(text)))

    def _hit_points(self, kind: str, target: int | None, hp: list[int], at: int) -> None:
        """Every change since the event before, whatever caused it."""
        before = self.hp[-1][1]
        if not hp or hp == before:
            return
        at = max(at, self.hp[-1][0])
        for n, (old, new) in enumerate(zip(before, hp)):
            actor = self.actors[n]
            if max(old, 0) > max(new, 0):
                color = "crit" if kind == "crit" and n == target else "foe" if actor.side else "hurt"
                self.labels.append((at, n, str(old - max(new, 0)), color))
                actor.hits.append(at)
                if new <= 0 and actor.lives:
                    actor.lives[-1][1] = at + 1
            elif max(new, 0) > max(old, 0):
                if old > 0:
                    self.labels.append((at + 2, n, f"+{new - old}", "heal"))
                else:  # it arrives, or comes back: once the fall has been seen
                    fell = actor.lives[-1][1] if actor.lives else None
                    actor.lives.append([at if fell is None else max(at, fell + actor.deaths), None])
        self.hp.append((at, list(hp)))

    def _choose_captions(self) -> None:
        """One at a time, long enough to be read: the more important stays."""
        chosen = []
        for caption in sorted(self.captions, key=lambda c: c[0]):
            if not chosen or caption[0] - chosen[-1][0] >= 9:
                chosen.append(caption)
            elif caption[1] > chosen[-1][1]:
                chosen[-1] = caption
        self.captions = chosen

    def caption(self, frame: int) -> str:
        text = next((t for at, _, t in reversed(self.captions) if at <= frame < at + 16), "")
        return text if frame < self.end else ""

    def marked(self, frame: int) -> int | None:
        """The enemy marked at that frame, while it stands."""
        number = next((n for at, n in reversed(self.marks) if at <= frame), None)
        return number if number is not None and self.actors[number].fallen(frame) is None else None

    def round(self, frame: int) -> int:
        return max(1, sum(at <= frame for at in self.rounds))

    def left(self, frame: int) -> list[float]:
        return self.shares[bisect_right(self.moments, max(0, frame)) - 1]


# ---------------------------------------------------------------- drawing

INKS = {
    "dark": (18, 12, 28), "empty": (70, 50, 70), "lost": (240, 235, 225), "green": (90, 205, 90),
    "yellow": (235, 190, 60), "red": (225, 70, 60), "foe": (255, 255, 255), "crit": (255, 205, 60),
    "hurt": (255, 110, 100), "heal": (120, 235, 120), "dodge": (190, 215, 255), "name": (255, 215, 130),
    "shot": (150, 90, 220), "glow": (205, 160, 255),
}
KEEP = 255  # the palette's transparent color: the pixel stays as it was
FIRST_INK, FIRST_ART = LAND_COLORS, LAND_COLORS + len(INKS)
RUN = (.35, .8, 1, 1, 1, .9, .5, .2)  # how far an attacker is on its way, by frame of its attack
LEAP = (0, 8, 16, 22, 22, 16, 8, 0)
RISE = (0, 5, 8, 10, 11, 12, 12, 12)  # a number's, by frame


def _ghost(palette: list[int]) -> list[int]:
    """The clone's colors: pale and blue."""
    out = []
    for i in range(0, len(palette), 3):
        r, g, b = palette[i:i + 3]
        gray = (r * 3 + g * 6 + b) // 10
        out += [min(255, (r + gray) // 3 + 20), min(255, (g + 2 * gray) // 3 + 45), min(255, (b + 2 * gray) // 3 + 85)]
    return out


class Scene:
    def __init__(self, data: dict):
        from PIL import Image, ImageFont

        self.data, self.texts = data, {}
        self.font = ImageFont.load_default_imagefont()
        names = [who["art"] for who in data["fighters"]] + ["spark", "spark_crit"]
        images = {}
        for name in dict.fromkeys(names):
            image = Image.open(ART / f"{name}.png")
            images[name] = image, json.loads(image.text["poses"])
        land = Image.open(ART / f"land_{data['land']}.png")
        self.back = Image.frombytes("L", land.size, land.tobytes())
        # The palette: the land's colors, the inks, then the creatures'
        # brought down together to what's left.
        palettes = [images[name][0].getpalette()[3:] for name in names]
        palettes = [_ghost(p) if n < len(data["fighters"]) and data["fighters"][n]["clone"] else p
                    for n, p in enumerate(palettes)]
        every = bytes(v for p in palettes for v in p)
        room = KEEP - FIRST_ART
        merged = Image.frombytes("RGB", (len(every) // 3, 1), every).quantize(
            room, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        base = (land.getpalette() + [0] * 768)[:LAND_COLORS * 3] + [v for ink in INKS.values() for v in ink]
        self.palette = bytes(base + merged.getpalette()[:room * 3]).ljust(768, b"\0")
        self.ink = {name: FIRST_INK + n for n, name in enumerate(INKS)}
        numbers, at, art = merged.tobytes(), 0, []
        for n, (name, palette) in enumerate(zip(names, palettes)):
            count = len(palette) // 3
            table = [0, *(FIRST_ART + v for v in numbers[at:at + count])]
            at += count
            who = data["fighters"][n] if n < len(data["fighters"]) else {"side": 0, "small": False}
            art.append(self._poses(*images[name], table + [0] * (256 - len(table)), who["side"], who["small"]))
        *self.art, self.spark, self.spark_crit = art
        self.actors = [Actor(n, who, pose) for n, (who, pose) in enumerate(zip(data["fighters"], self.art))]
        self.boss = next((a for a in self.actors if a.boss), None)
        team = [a for a in self.actors if not a.side]
        self._place([a for a in team if a.front], (134, 150, 138), 100, 190)
        self._place([a for a in team if not a.front], (50, 66, 46), 82, 176)
        foes = [a for a in self.actors if a.side]
        front, back = [a for a in foes if a.front], [a for a in foes if not a.front]
        self._place(front, (238, 226, 236) if back else (244, 304, 246), 94, 192)
        self._place(back, (326, 312, 328), 84, 178)
        self.time = Timeline(data, self.actors)

    @staticmethod
    def _poses(image, poses: dict, table: list[int], flip: bool, small: bool) -> dict:
        """Each frame as (image in the GIF's colors, its mask, where its
        corner is from the creature's feet)."""
        from PIL import Image

        strip = Image.frombytes("L", image.size, image.tobytes())
        ready = {"wide": poses.get("wide", 0), "tall": poses.get("tall", 0)}
        for pose in ("rest", "attack", "death", "hit"):
            ready[pose] = []
            for x, left, top, w, h in poses.get(pose, ()):
                frame = strip.crop((x, 0, x + w, h))
                dx, dy = left - poses["x"], top - poses["y"]
                if flip:
                    frame, dx = frame.transpose(Image.Transpose.FLIP_LEFT_RIGHT), -dx - w
                if small:
                    frame = frame.resize((max(1, w * 3 // 5), max(1, h * 3 // 5)), Image.Resampling.NEAREST)
                    dx, dy = dx * 3 // 5, dy * 3 // 5
                ready[pose].append((frame.point(table), frame.point([0] + [255] * 255), dx, dy))
        if small:
            ready["wide"], ready["tall"] = ready["wide"] * 3 // 5, ready["tall"] * 3 // 5
        return ready

    @staticmethod
    def _place(group: list[Actor], columns: tuple[int, ...], low: int, high: int) -> None:
        for n, actor in enumerate(group):
            half = actor.wide // 2 + 2
            actor.x = max(half, min(WIDTH - half, columns[n % len(columns)]))
            actor.y = (low + high) // 2 if len(group) == 1 else round(low + n * (high - low) / (len(group) - 1))

    def _write(self, image, x: float, y: float, text: str, ink: str, size: int = 1, middle: bool = True) -> None:
        from PIL import Image, ImageDraw, ImageFilter

        if (text, size) not in self.texts:
            mask = Image.new("L", (int(self.font.getlength(text)) + 2, 13))
            ImageDraw.Draw(mask).text((1, 1), text, fill=255, font=self.font)
            mask = mask.crop(mask.getbbox() or (0, 0, 1, 1))
            mask = mask.resize((mask.width * size, mask.height * size), Image.Resampling.NEAREST)
            edge = Image.new("L", (mask.width + 2, mask.height + 2))
            edge.paste(mask, (1, 1))
            self.texts[text, size] = mask, edge.filter(ImageFilter.MaxFilter(3))
        mask, edge = self.texts[text, size]
        x = max(2, min(WIDTH - mask.width - 2, int(x - mask.width // 2 if middle else x)))
        y = max(2, min(HEIGHT - mask.height - 2, int(y)))
        image.paste(self.ink["dark"], (x - 1, y - 1), edge)
        image.paste(self.ink[ink], (x, y), mask)

    def _bar(self, image, x: int, y: int, w: int, h: int, share: float, before: float) -> None:
        image.paste(self.ink["dark"], (x - 1, y - 1, x + w + 1, y + h + 1))
        image.paste(self.ink["empty"], (x, y, x + w, y + h))
        for part, ink in ((before, "lost"), (share, "green" if share > .5 else "yellow" if share > .25 else "red")):
            if part > 0 and (ink != "lost" or before > share):
                image.paste(self.ink[ink], (x, y, x + max(1, round(w * part)), y + h))

    def _pose(self, actor: Actor, frame: int):
        """(the actor's frame, moved by, all white)."""
        art, fallen = self.art[actor.number], actor.fallen(frame)
        if fallen is not None:
            return (art["death"][fallen], 0, 0, False) if 0 <= fallen < len(art["death"]) else None
        forward = -1 if actor.side else 1
        white = frame in actor.hits and not any(frame - 3 <= h < frame for h in actor.hits)
        for start, target in reversed(actor.attacks):
            n = frame - start
            if not 0 <= n < len(art["attack"]):
                continue
            n = min(n, len(RUN) - 1)
            dx, dy = forward * LEAP[n], 0
            if target is not None and actor.front:  # it runs to its target and back
                goal = self.actors[target]
                near = goal.x - forward * (goal.wide // 2 + actor.wide // 3)
                dx, dy = (near - actor.x) * RUN[n], (goal.y + 1 - actor.y) * RUN[n]
            elif target is not None:
                dx = forward * LEAP[n] // 3
            return art["attack"][n], dx, dy, white
        if any(h <= frame < h + 2 for h in actor.hits):
            return art["hit"][0], -3 * forward, 0, white
        rest = art["rest"]
        return rest[(frame // 2 + actor.number * 3) % len(rest)], 0, 0, False

    def frame(self, n: int):
        from PIL import ImageChops, ImageDraw

        image, time = self.back.copy(), self.time
        share, before, heads = time.left(n), time.left(n - 3), {}
        for actor in sorted(self.actors, key=lambda a: a.y):
            if (pose := self._pose(actor, n)) is None:
                continue
            (art, mask, left, top), dx, dy, white = pose
            x, y = round(actor.x + dx), round(actor.y + dy)
            image.paste(self.ink["foe"] if white else art, (x + left, y + top), mask)
            if actor.fallen(n) is None:
                heads[actor.number] = x, y - actor.tall
        draw = ImageDraw.Draw(image)
        for at, source, target in time.shots:
            if at <= n < at + 2:
                (x0, y0), (x1, y1) = ((a.x, a.y - a.tall // 2) for a in (self.actors[source], self.actors[target]))
                for late, ink in ((.10, "shot"), (.05, "glow"), (0, "foe")):
                    way = (n - at + 1) / 3 - late
                    x, y = x0 + (x1 - x0) * way, y0 + (y1 - y0) * way
                    draw.ellipse((x - 3, y - 2, x + 3, y + 2), fill=self.ink[ink])
        for at, target, critical in time.sparks:
            frames = (self.spark_crit if critical else self.spark)["rest"]
            if at <= n < at + len(frames):
                art, mask, left, top = frames[n - at]
                actor = self.actors[target]
                image.paste(art, (actor.x + left, actor.y - actor.tall // 2 + top), mask)
        for number, (x, y) in heads.items():
            if self.actors[number] is not self.boss:
                self._bar(image, max(2, min(WIDTH - 32, x - 15)), max(20, y - 6), 30, 3, share[number], before[number])
        if (marked := time.marked(n)) in heads:
            x, y = heads[marked]
            y = max(34, y - (5 if self.actors[marked] is self.boss else 10)) - (n // 3) % 2
            draw.polygon([(x - 7, y - 10), (x + 7, y - 10), (x, y)], fill=self.ink["dark"])
            draw.polygon([(x - 4, y - 8), (x + 4, y - 8), (x, y - 3)], fill=self.ink["red"])
        if (shake := next((n - at for at in time.shakes if 0 <= n - at < 3), None)) is not None:
            image = ImageChops.offset(image, (3, -3, 2)[shake], 0)
        seen: dict[int, int] = {}
        for at, number, text, ink in time.labels:
            if at <= n < at + len(RISE):
                actor, k = self.actors[number], seen.get(number, 0)
                seen[number] = k + 1
                up = actor.tall // 2 + 8 + RISE[n - at] + 3 * (k // 2) + 14 * (ink == "dodge")
                self._write(image, actor.x + (0, 20, -20, 12)[k % 4], max(22, actor.y - up), text, ink,
                            2 if ink == "crit" else 1)
        if self.boss and (fallen := self.boss.fallen(n)) is None or self.boss and 0 <= fallen < 6:
            number = self.boss.number
            self._bar(image, WIDTH // 2 - 90, 14, 180, 5, share[number], before[number])
            self._write(image, WIDTH // 2, 3, plain(self.boss.name), "name")
        self._write(image, 5, 4, f"Tour {time.round(n)}", "foe", middle=False)
        if text := time.caption(n):
            most = (WIDTH - 8) // 6
            self._write(image, WIDTH // 2, HEIGHT - 16, text if len(text) <= most else text[:most - 3] + "...", "foe")
        if n >= time.end:
            won = self.data["won"]
            self._write(image, WIDTH // 2, 74, "VICTOIRE !" if won else "DÉFAITE", "crit" if won else "red", 3)
        return image


def render(data: dict) -> Movie:
    """The whole fight, in this process."""
    from PIL import Image, ImageChops
    from PIL.GifImagePlugin import getdata

    def little(number: int) -> bytes:
        return number.to_bytes(2, "little")

    scene = Scene(data)
    # Without the extension that makes a GIF start over.
    out = bytearray(b"GIF89a" + little(WIDTH * SCALE) + little(HEIGHT * SCALE) + b"\xf7\0\0" + scene.palette)
    unchanged, before = [KEEP] + [0] * 255, None
    for n in range(scene.time.length):
        now = part = scene.frame(n)
        left = top = 0
        if before is not None:
            changes = ImageChops.difference(now, before)
            box = changes.getbbox() or (0, 0, 1, 1)
            part = now.crop(box)
            part.paste(KEEP, (0, 0), changes.crop(box).point(unchanged))
            left, top = box[:2]
        before = now
        part = part.resize((part.width * SCALE, part.height * SCALE), Image.Resampling.NEAREST)
        image = Image.frombytes("P", part.size, part.tobytes())
        image.putpalette(scene.palette)
        delay = HOLD if n == scene.time.length - 1 else TICK
        out += b"\x21\xf9\x04\x05" + little(delay) + bytes((KEEP, 0))
        out += b"".join(getdata(image, (left * SCALE, top * SCALE)))
    last = now.resize((WIDTH * SCALE, HEIGHT * SCALE), Image.Resampling.NEAREST)
    last = Image.frombytes("P", last.size, last.tobytes())
    last.putpalette(scene.palette)
    last.save(end := io.BytesIO(), "PNG")
    return Movie(bytes(out + b";"), end.getvalue(), (scene.time.length - 1) * TICK / 100)


if __name__ == "__main__":
    if hasattr(os, "nice"):
        os.nice(15)  # the bot first
    movie = render(json.load(sys.stdin))
    sys.stdout.buffer.write(json.dumps([len(movie.gif), movie.seconds]).encode() + b"\n" + movie.gif + movie.end)
