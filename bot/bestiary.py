"""World 2's creatures: seven zones to explore, the zodiac's thirteen signs
and the bosses, 150 in all, drawn by Ækashics (akashics.moe).

They are written in data/bestiary.json, every field by hand: unlike world 1's
animals, nothing comes from Wikipedia. The seed turns each into an `Animal`
(`seed_entry`), whose taxa are its zone, its family and its combat profile, so
milestones (zones) and profiles (bot/stats.py) match them like anything else;
the family is only shown on the cards. A creature's `scientific_name` is its name.

Its ability isn't in the database: `ability_of` reads it by name in
bot/abilities.py, or here for the raids' bosses, whose fights don't exist yet."""

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .abilities import GROWTH, POWERS

DATA = Path(__file__).parent / "data" / "bestiary.json"
WORLD = 2
# The artist's terms ask for a credit and a link to their website: every
# card's title is that link, and its footer CREDIT.
ARTIST_URL = "http://www.akashics.moe/"
CREDIT = "Illustration : Ækashics"


@dataclass(frozen=True)
class Place:
    """Where a creature comes from: a zone, a season of the zodiac, or
    nowhere in particular (the raids' bosses)."""
    label: str
    emoji: str
    colors: tuple[str, str]  # its pictures' background, center then edge


# The key is the creature's `zone`, also in its taxa.
ZONES = {
    "foret": Place("Forêt Murmurante", "🌿", ("#9cc79a", "#2f5d3f")),
    "montagne": Place("Pics Brisés", "⛰️", ("#c9c3b4", "#5b5a66")),
    "mer": Place("Mer sans Fond", "🌊", ("#9fd0e2", "#1f4f7d")),
    "desert": Place("Dunes des Rois", "🏜️", ("#f0d79a", "#a8703a")),
    "glace": Place("Toundra de Verre", "❄️", ("#e6f4fb", "#6f9fc6")),
    "volcan": Place("Forge du Volcan", "🌋", ("#f0a878", "#6b2323")),
    "abime": Place("L'Abîme", "🌑", ("#a89cc8", "#2c2445")),
    "feu": Place("Signes de feu", "🔥", ("#f3b58a", "#7a2a3a")),
    "terre": Place("Signes de terre", "🪨", ("#c8bd8e", "#5a4a34")),
    "air": Place("Signes d'air", "💨", ("#d9e6f2", "#6d7fae")),
    "eau": Place("Signes d'eau", "💧", ("#9bcfe0", "#263f7a")),
    "ophi": Place("Treizième signe", "⛎", ("#d9b8ec", "#3a2560")),
    "raid": Place("Boss de raid", "👑", ("#c9c9d2", "#3c3c4c")),
}
HABITATS = ("foret", "montagne", "mer", "desert", "glace", "volcan", "abime")  # those to explore, in order

# The key is the creature's `family`, also in its taxa.
FAMILIES = {
    "croc": "Crocs",
    "duvet": "Petites bêtes",
    "aile": "Ailes",
    "insecte": "Insectes et araignées",
    "reptile": "Reptiles et dragons",
    "marin": "Aquatiques",
    "plante": "Plantes",
    "esprit": "Esprits et slimes",
    "mort": "Fantômes et morts",
    "golem": "Golems",
    "corne": "Cornus",
}


@dataclass(frozen=True)
class Ability:
    """What makes a creature unlike any other: no two share one."""
    label: str
    effect: str
    playable: bool = True  # in the fights
    grown: tuple[str, ...] = ()  # the effect at each growth step (abilities.GROWTH)


ENTRIES: list[dict] = json.loads(DATA.read_text())
ABILITIES = {
    e["name"]: Ability(
        POWERS[e["name"]].label, POWERS[e["name"]].effect(),
        grown=tuple(POWERS[e["name"]].effect(step) for step in range(1, len(GROWTH))),
    ) if e["name"] in POWERS
    else Ability(e["ability"], e["effect"], playable=False)
    for e in ENTRIES
}
# What a Coffret de Mimic may give: the abilities of the common and uncommon creatures.
ENGRAVABLE = tuple(e["name"] for e in ENTRIES if e["rarity"] in ("common", "uncommon") and not e.get("boss"))


def ability_of(animal) -> Ability | None:
    """A creature's ability; None for the other worlds' animals."""
    return ABILITIES.get(animal.scientific_name) if animal.world == WORLD else None


def ability_text(ability: Ability, level: int = 0) -> str:
    """"✨ **Rubis vivant** : Renvoie sur les ennemis…", as it is at a growth
    step (stats.ability_level)."""
    text = f"✨ **{ability.label}** : {(ability.effect, *ability.grown)[level]}"
    return text if ability.playable else f"{text} *(pour les futurs raids)*"


def tags(animal) -> list[str]:
    return (animal.taxa or "").strip("|").split("|")


def origin(animal) -> str:
    """"Forêt Murmurante · Crocs": shown where world 1's animals have their
    scientific name."""
    found = tags(animal)
    place = next((ZONES[t] for t in found if t in ZONES), None)
    family = next((FAMILIES[t] for t in found if t in FAMILIES), None)
    return " · ".join(filter(None, (place and place.label, family)))


def picture_name(name: str) -> str:
    """"Lick O'Wisp" → "lick_o_wisp.jpg", the file in data/pictures (Discord
    only keeps plain letters in an attachment's name)."""
    plain = unicodedata.normalize("NFD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "_", plain).strip("_") + ".jpg"


def seed_entry(entry: dict) -> dict:
    """A creature as the seed reads animals.json's entries."""
    return {
        "name": entry["name"],
        "scientific_name": entry["name"],
        "world": WORLD,
        "rarity": entry["rarity"],
        "boss": entry.get("boss", False),
        "taxa": f"|{entry['zone']}|{entry['family']}|{entry['profile']}|",
        "description": entry["description"],
        "image_url": f"attachment://{picture_name(entry['name'])}",
        "wiki_url": ARTIST_URL,
    }
