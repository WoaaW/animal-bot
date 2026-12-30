"""Checks that every animal's taxa sort it as the game expects.

Taxa come from Wikidata, which anyone can edit (world 2's are written by hand,
in data/bestiary.json), and groups are matched by name: an animal whose taxa are missing, cut short or contradictory raises no
error, it just counts for no milestone, or the wrong one. The seed runs these
checks (`animal_problems` before adding an animal, `pool_problems` at the
end); `python -m bot.taxonomy` runs them on the database as it is, without
changing or fetching anything."""

import asyncio
import re

from sqlalchemy import select

from . import bestiary
from .dinosaurs import DINO_TIER, LAST_ONES, world_dinos
from .milestones import milestones_of
from .models import Animal
from .species_collections import COLLECTION_TARGET, collections_of, progress
from .stats import PROFILE
from .worlds import WORLDS

TAXA_FORMAT = re.compile(r"\|(?:[^|\s][^|]*\|)+")
# No animal belongs to two of these. Wikidata nests some of them in one
# another's ancestors (birds in Reptilia, mammals in Synapsida), so only
# groups that never overlap there are listed.
EXCLUSIVE = (
    "Mammalia", "Aves", "Pterosauria", "Crocodylomorpha", "Squamata", "Testudines", "Ichthyopterygia",
    "Sauropterygia", "Temnospondyli", "Chondrichthyes", "Actinopterygii", "Placodermi", "Arthropoda",
    "Mollusca", "Echinodermata",
)


def creature_problems(animal: Animal) -> list[str]:
    """animal_problems' part for world 2 (bot/bestiary.py), whose taxa are a
    zone, a family and a combat profile, one of each."""
    problems = []
    tags = bestiary.tags(animal)
    for kind, known in (("zone", bestiary.ZONES), ("family", bestiary.FAMILIES), ("combat profile", PROFILE)):
        if len(found := [t for t in tags if t in known]) != 1:
            problems.append(f"must have one {kind}, has {', '.join(found) or 'none'}")
    if unknown := [t for t in tags if t not in (*bestiary.ZONES, *bestiary.FAMILIES, *PROFILE)]:
        problems.append(f"unknown taxa {', '.join(unknown)} (bot/bestiary.py)")
    if bestiary.ability_of(animal) is None:
        problems.append("no ability (data/bestiary.json)")
    return problems


def animal_problems(animal: Animal) -> list[str]:
    """What's wrong with one animal's taxa, given its world, rarity and boss
    flag; empty if nothing is."""
    if not animal.taxa:
        return ["no taxa"]
    if not TAXA_FORMAT.fullmatch(animal.taxa):
        return [f"malformed taxa {animal.taxa[:60]!r} (expected \"|Name|Name|\")"]
    taxa = set(animal.taxa.strip("|").split("|"))
    problems = []
    if animal.world == bestiary.WORLD:
        problems += creature_problems(animal)
    if len(clash := [t for t in EXCLUSIVE if t in taxa]) > 1:
        problems.append(f"contradictory taxa: {' and '.join(clash)}")
    if animal.rarity == DINO_TIER:
        # The tier stands apart from the groups, and goes by scientific name.
        if animal.scientific_name not in (*world_dinos(animal.world), LAST_ONES.get(animal.world)):
            problems.append("in the dinosaur tier but not one of its world's dinosaurs (bot/dinosaurs.py)")
    elif not animal.boss:  # bosses are in no group either
        groups = [m.label for m in milestones_of(animal.world) if m.includes(animal)]
        if len(groups) != 1:
            problems.append(f"must be in exactly one milestone, is in {', '.join(groups) or 'none'}")
    return problems


def pool_problems(animals: list[Animal]) -> list[str]:
    """What's wrong with the groups themselves, over the whole pool: one that
    can't be completed, or a dinosaur the code names and the pool lacks."""
    problems = []
    for world in (w.number for w in WORLDS):
        pool = [a for a in animals if a.world == world]
        for milestone in milestones_of(world):
            if not any(milestone.includes(a) for a in pool):
                problems.append(f"world {world}: no animal in the milestone {milestone.label}")
        for collection in collections_of(world):
            if (count := progress(pool, collection)) < COLLECTION_TARGET:
                problems.append(
                    f"world {world}: {count} species in the collection {collection.label}, {COLLECTION_TARGET} needed"
                )
        dinos = {a.scientific_name for a in pool if a.rarity == DINO_TIER and not a.boss}
        for name in (*world_dinos(world), LAST_ONES[world]):
            if name not in dinos:
                problems.append(f"world {world}: the dinosaur {name} is missing")
    return problems


def all_problems(animals: list[Animal]) -> list[str]:
    return [f"{a.name}: {p}" for a in animals for p in animal_problems(a)] + pool_problems(animals)


async def main() -> None:
    from .db import SessionLocal  # no init_db: this only reads

    async with SessionLocal() as session:
        animals = list((await session.execute(select(Animal))).scalars())
    problems = all_problems(animals)
    for problem in problems:
        print(f"  error: {problem}")
    if problems:
        raise SystemExit(f"Taxonomy: {len(problems)} problems.")
    print(f"Taxonomy: {len(animals)} animals, all good.")


if __name__ == "__main__":
    asyncio.run(main())
