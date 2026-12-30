"""`python -m scripts.prepare_pictures "<folder of the pack>"`: the pictures of
world 2's creatures, from the Ækashics Librarium pack to bot/data/pictures.

The bot sends them as attachments (bot/pictures.py). They stay out of git: the
pack's terms allow using and editing its pictures in a game, not giving them
away, and the repository is public. Copy the folder to the Pi by hand.

Each creature is centered on a canvas of the same size, over its zone's
colors: the pack's pictures are transparent, some of them too dark for
Discord's background, and from 84 to 1,267 pixels wide. Small ones are
enlarged, MAX_ENLARGED times at most, so they stay smaller than the giants.
Needs ImageMagick (`brew install imagemagick`), on the Mac only."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bot.bestiary import DATA, ZONES, picture_name
from bot.pictures import FOLDER

SIZE = (640, 480)
MARGIN = 28
MAX_ENLARGED = 2.4


def command(source: Path, target: Path, colors: tuple[str, str]) -> list[str]:
    """Center color → edge color, and the creature with a soft shadow."""
    width, height = SIZE
    box = f"{width - 2 * MARGIN}x{height - 2 * MARGIN}"
    return [
        "magick", "-size", f"{width}x{height}", f"radial-gradient:{colors[0]}-{colors[1]}",
        "(", str(source), "-trim", "+repage", "-filter", "Lanczos",
        "-resize", f"{MAX_ENLARGED * 100:g}%", "-resize", f"{box}>", "+repage", ")",
        "(", "-clone", "1", "-background", "#000000", "-shadow", "45x9+0+8", ")",
        "(", "-clone", "0", "-clone", "2", "-gravity", "center", "-geometry", "+0+8", "-composite", ")",
        "-delete", "0,2", "+swap", "-gravity", "center", "-geometry", "+0+0", "-composite",
        "-strip", "-interlace", "Plane", "-quality", "90", str(target),
    ]


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    pack = Path(sys.argv[1]).expanduser()
    sources = {p.name: p for p in sorted(pack.rglob("*.png"), reverse=True)}  # Frontview wins over Sideview
    entries = json.loads(DATA.read_text())
    if missing := [e["picture"] for e in entries if e["picture"] not in sources]:
        raise SystemExit(f"Not in {pack}: {', '.join(missing)}")
    FOLDER.mkdir(exist_ok=True)

    def prepare(entry: dict) -> str | None:
        done = subprocess.run(
            command(sources[entry["picture"]], FOLDER / picture_name(entry["name"]), ZONES[entry["zone"]].colors),
            capture_output=True, text=True,
        )
        return f"{entry['name']}: {done.stderr.strip()}" if done.returncode else None

    with ThreadPoolExecutor(8) as workers:
        failed = [f for f in workers.map(prepare, entries) if f]
    wanted = {picture_name(e["name"]) for e in entries}
    for extra in [p for p in FOLDER.glob("*.jpg") if p.name not in wanted]:
        extra.unlink()  # a creature renamed or gone
    for line in failed:
        print(f"  error: {line}")
    size = sum(p.stat().st_size for p in FOLDER.glob("*.jpg"))
    print(f"{len(entries) - len(failed)} pictures in {FOLDER} ({size / 1e6:.1f} MB)")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
