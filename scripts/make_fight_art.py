"""`python -m scripts.make_fight_art "<clone of Open Duelyst>" [names…]`: what
bot/fight_gif.py draws the fights with, in bot/data/fight_art.

Like the cards (make_cards.py), everything comes from Duelyst, whose sources
and art were released under CC0. Made once, on the Mac, so that the Pi has
nearly nothing left to do:

- a creature's poses, trimmed, in a row, in one indexed image (color 0 is
  transparent); where each one is stands in the image's own "poses" text;
- a land's backdrop, brought down to the GIF's size and LAND_COLORS;
- the sparks of the hits.

Needs ImageMagick (`brew install imagemagick`) for the recolors. The sparse
clone must hold app/resources/units, fx and maps."""
import json
import plistlib
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from bot.bestiary import ENTRIES, picture_name
from bot.fight_gif import ART, HEIGHT, LAND_COLORS, POSE_FRAMES, WIDTH

from .make_cards import SIGNS, magick

COLORS = 48  # a creature's
SPARK_COLORS = 10
# Each land's backdrop: its layers (app/resources/maps) and what's kept of its red, green and blue.
LANDS = {
    "foret": (("shimzar/background.jpg", "shimzar/midground.png"), (.95, .95, .95)),
    "montagne": (("battlemap7_background.png", "battlemap7_middleground.png"), (.95, .95, .95)),
    "mer": (("battlemap6_middleground.png",), (.95, .95, .95)),
    "desert": (("battlemap2_background.png", "battlemap2_middleground.png"), (.72, .72, .72)),
    "glace": (("vanar/background.jpg", "vanar/midground.png"), (.72, .72, .72)),
    "volcan": (("redrock/background.jpg", "redrock/midground.png"), (.85, .48, .38)),
    "abime": (("abyssian/background.jpg", "abyssian/midground_river.png", "abyssian/midground.png"), (.78, .78, .78)),
}
SPARKS = {"spark": "fx_collisionsparkpurple", "spark_crit": "fx_collisionsparkred"}
# A few sprites name their poses otherwise.
NAMES = {"rest": ("breathing", "breathe", "idle"), "attack": ("attack",), "death": ("death", "death2"), "hit": ("hit", "hurt", "damage")}


def sharp(image: Image.Image, limit: int = 110) -> Image.Image:
    """No half-transparent pixel: a GIF has none."""
    image = image.convert("RGBA")
    image.putalpha(image.getchannel("A").point(lambda a: 255 if a > limit else 0))
    return image


def poses_of(sheet: Path, plist: Path, limit: int = 110) -> dict[str, list[Image.Image]]:
    image, poses = sharp(Image.open(sheet), limit), {}
    for key, frame in sorted(plistlib.loads(plist.read_bytes())["frames"].items()):
        name = re.fullmatch(r"(.+?)_?\d+\.png", key)[1].rsplit("_", 1)[-1].lower()
        x, y, w, h = map(int, re.findall(r"-?\d+", frame["frame"]))
        poses.setdefault(name, []).append(image.crop((x, y, x + w, y + h)))
    return poses


def fewer(frames: list, count: int | None) -> list:
    if count is None or len(frames) <= count:
        return frames
    if count == 1:
        return frames[:1]
    return [frames[round(i * (len(frames) - 1) / (count - 1))] for i in range(count)]


def unit(units: Path, sprite: str, recolor: str, flip: bool = False) -> dict[str, list[Image.Image]]:
    sheet = units / f"{sprite}.png"
    with TemporaryDirectory() as folder:
        if recolor:
            magick(sheet, *recolor.split(), Path(folder) / "sheet.png")
            sheet = Path(folder) / "sheet.png"
        found = poses_of(sheet, units / f"{sprite}.plist")
    poses = {}
    for pose, names in NAMES.items():
        frames = next((found[n] for n in names if n in found), None) or poses["rest"]
        poses[pose] = fewer(frames, POSE_FRAMES.get(pose))
    if flip:
        poses = {k: [f.transpose(Image.Transpose.FLIP_LEFT_RIGHT) for f in v] for k, v in poses.items()}
    return poses


def feet(frames: list[Image.Image]) -> tuple[int, int, int, int]:
    """What a creature fills at rest: left, top, right, bottom."""
    boxes = [f.getbbox() for f in frames]
    return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)


def side_by_side(one: dict, two: dict, gap: int) -> dict:
    """Two sprites as one creature (Gemini, Pisces, Ophiuchus), `two` standing
    `gap` pixels to the right of `one` (to its left when negative)."""
    a, b = feet(one["rest"]), feet(two["rest"])
    shift = (a[0] + a[2]) // 2 + gap - (b[0] + b[2]) // 2, a[3] - b[3]
    w, h = one["rest"][0].size
    margin = max(0, -shift[0]), max(0, -shift[1])
    size = max(w, two["rest"][0].width + shift[0]) + margin[0], max(h, two["rest"][0].height + shift[1]) + margin[1]
    both = {}
    for pose, frames in one.items():
        both[pose] = []
        for n in range(max(len(frames), len(two[pose]))):
            canvas = Image.new("RGBA", size)
            for image, x, y in ((two[pose][n % len(two[pose])], *shift), (frames[n % len(frames)], 0, 0)):
                canvas.paste(image, (x + margin[0], y + margin[1]), image)
            both[pose].append(canvas)
    return both


def save(path: Path, poses: dict[str, list[Image.Image]], colors: int, **extra) -> None:
    """The trimmed frames in a row, indexed from 1."""
    frames = [f for group in poses.values() for f in group]
    solid = Image.new("RGB", (sum(f.width for f in frames), max(f.height for f in frames)))
    x = 0
    for f in frames:
        solid.paste(f.convert("RGB"), (x, 0), f.getchannel("A"))
        x += f.width
    palette = solid.quantize(colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    places, cut, x = {}, [], 0
    for pose, group in poses.items():
        places[pose] = []
        for f in group:
            box = f.getbbox() or (0, 0, 1, 1)
            indexed = f.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE)
            image = Image.frombytes("L", f.size, indexed.tobytes()).point(lambda v: v + 1)
            image.paste(0, (0, 0), f.getchannel("A").point(lambda a: 255 - a))
            image = image.crop(box)
            places[pose].append((x, box[0], box[1], image.width, image.height))
            cut.append(image)
            x += image.width
    strip = Image.new("L", (x, max(i.height for i in cut)))
    for image, (x, *_) in zip(cut, (p for group in places.values() for p in group)):
        strip.paste(image, (x, 0))
    out = Image.frombytes("P", strip.size, strip.tobytes())
    out.putpalette([0, 0, 0, *palette.getpalette()[:colors * 3]])
    info = PngInfo()
    info.add_text("poses", json.dumps({**places, **extra}, separators=(",", ":")))
    out.save(path, pnginfo=info, optimize=True)


def make_creature(units: Path, entry: dict) -> None:
    poses = unit(units, entry["sprite"], entry.get("recolor", ""))
    sign = SIGNS.get(entry["name"])
    if sign and sign.other:
        name, x, flip, recolor = sign.other
        poses = side_by_side(poses, unit(units, name, recolor, flip), x - sign.x)
    left, top, right, bottom = feet(poses["rest"])
    save(ART / picture_name(entry["name"]).replace(".gif", ".png"), poses, COLORS,
         x=(left + right) // 2, y=bottom, tall=bottom - top, wide=right - left)


def make_land(maps: Path, key: str) -> None:
    layers, kept = LANDS[key]
    scene = None
    for name in layers:
        layer = Image.open(maps / name).convert("RGBA")
        if scene is None:
            scene = layer
        else:  # the layers share their middle
            scene.alpha_composite(layer.crop((
                left := (layer.width - scene.width) // 2, top := (layer.height - scene.height) // 2,
                left + scene.width, top + scene.height)))
    ratio = WIDTH / HEIGHT
    w, h = min(scene.width, round(scene.height * ratio)), min(scene.height, round(scene.width / ratio))
    left, top = (scene.width - w) // 2, (scene.height - h) // 2
    small = scene.convert("RGB").crop((left, top, left + w, top + h)).resize((WIDTH, HEIGHT), Image.Resampling.BOX)
    small.point([int(v * k) for k in kept for v in range(256)]).quantize(LAND_COLORS, dither=Image.Dither.NONE).save(
        ART / f"land_{key}.png", optimize=True)


def main() -> None:
    resources, wanted = Path(sys.argv[1]) / "app" / "resources", sys.argv[2:]
    ART.mkdir(exist_ok=True)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda e: make_creature(resources / "units", e),
                      [e for e in ENTRIES if not wanted or e["name"] in wanted]))
    if not wanted:
        for key in LANDS:
            make_land(resources / "maps", key)
        for name, effect in SPARKS.items():
            found = poses_of(resources / "fx" / f"{effect}.png", resources / "fx" / f"{effect}.plist", 90)
            frames = fewer([f for group in found.values() for f in group], 5)
            save(ART / f"{name}.png", {"rest": frames}, SPARK_COLORS, x=frames[0].width // 2, y=frames[0].height // 2)
    files = list(ART.glob("*.png"))
    print(f"{len(files)} images, {sum(f.stat().st_size for f in files) / 1e6:.1f} MB in {ART}")


if __name__ == "__main__":
    main()
