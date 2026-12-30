"""The taxonomy checks (bot/taxonomy.py) and how the seed applies them. No
network: Wikipedia and Wikidata's answers are given."""
import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from support import DatabaseFileTests  # first: it sets the environment

from sqlalchemy import select

from bot import seed, taxonomy
from bot.models import Animal

FELID = "|Carnivora|Felidae|Mammalia|"
CREATURE = "|foret|croc|agile|"


def animal(taxa, world=1, rarity="common", boss=False, name="Test"):
    return Animal(name=name, scientific_name=name, taxa=taxa, world=world, rarity=rarity, boss=boss)


class AnimalTests(unittest.TestCase):
    def assertProblem(self, text, *args, **kwargs):
        problems = taxonomy.animal_problems(animal(*args, **kwargs))
        self.assertTrue(any(text in p for p in problems), problems)

    def test_valid_animals(self):
        for valid in (
            animal(FELID),
            animal(CREATURE, 2, "mythic", name="Kitsune"),
            animal("|raid|croc|predator|", 2, "mythic", boss=True, name="Garm"),
            animal("|Dinosauria|", 1, "dinosaur", name="Tyrannosaurus rex"),
            animal("|feu|croc|predator|", 2, "dinosaur", name="Leo"),
            animal("|ophi|reptile|colossus|", 2, "dinosaur", name="Ophiuchus"),
        ):
            self.assertEqual(taxonomy.animal_problems(valid), [])

    def test_missing_or_malformed(self):
        for missing in (None, ""):
            self.assertProblem("no taxa", missing)
        for malformed in ("Felidae", "Felidae|Mammalia", "||", "|Felidae||Mammalia|", "| Mammalia|"):
            self.assertProblem("malformed", malformed)

    def test_no_group(self):
        self.assertProblem("is in none", "|Panthera|")

    def test_two_groups(self):
        self.assertProblem("Amphibiens, Mammifères", "|Amphibia|Mammalia|")

    def test_creatures_have_a_zone_a_family_and_a_profile(self):
        for taxa, problem in (
            ("|croc|agile|", "one zone, has none"),
            ("|foret|mer|croc|agile|", "one zone, has foret, mer"),
            ("|foret|agile|", "one family"),
            ("|foret|croc|", "one combat profile"),
            ("|foret|croc|agile|Felidae|", "unknown taxa Felidae"),
        ):
            self.assertProblem(problem, taxa, 2, name="Kitsune")
        self.assertProblem("no ability", CREATURE, 2, name="Nobody")

    def test_contradiction_hidden_by_the_groups(self):
        # One milestone only, but not a real animal.
        self.assertProblem("Mammalia and Mollusca", "|Mammalia|Mollusca|")

    def test_bosses_are_checked_too(self):
        self.assertProblem("no taxa", None, 2, "mythic", True)

    def test_unknown_dinosaurs(self):
        self.assertProblem("not one of its world's", "|Dinosauria|", 1, "dinosaur")
        # A dinosaur of the other world.
        self.assertProblem("not one of its world's", "|Dinosauria|", 1, "dinosaur", name="Leo")
        self.assertProblem("not one of its world's", "|feu|croc|predator|", 2, "dinosaur", name="Tyrannosaurus rex")


class PoolTests(unittest.TestCase):
    def test_reports_what_cannot_be_completed(self):
        problems = taxonomy.pool_problems([animal(FELID, name=f"Cat {n}") for n in range(4)])
        self.assertIn("world 1: 4 species in the collection Félidés, 5 needed", problems)
        self.assertIn("world 1: no animal in the milestone Oiseaux", problems)
        self.assertIn("world 1: the dinosaur Tyrannosaurus rex is missing", problems)
        self.assertIn("world 2: the dinosaur Ophiuchus is missing", problems)
        self.assertFalse([p for p in problems if "Mammifères" in p and "world 1" in p])


class SeedTests(DatabaseFileTests):
    async def run_seed(self, entries, taxa):
        """The seed on these entries; its output, and whether it failed."""
        answers = {
            name: {"description": "d", "image_url": "u", "wiki_url": "w", "iucn_status": "LC", "taxa": value}
            for name, value in taxa.items()
        }
        output = io.StringIO()
        failed = False
        with (
            patch.object(seed, "SessionLocal", self.sessions),
            patch.object(seed, "init_db", AsyncMock()),
            patch.object(Path, "read_text", return_value=json.dumps(entries)),
            patch.object(seed, "fetch_wikipedia", return_value=answers),
            patch.object(seed, "ENTRIES", []),  # world 2's creatures: tests/test_bestiary.py
            patch.object(seed, "pool_problems", return_value=[]),  # the pool is tiny here
            contextlib.redirect_stdout(output),
        ):
            try:
                await seed.seed()
            except SystemExit as error:
                failed = bool(error.code)
        return output.getvalue(), failed

    async def names(self):
        async with self.sessions() as session:
            return set(await session.scalars(select(Animal.name)))

    async def test_an_invalid_animal_waits_and_the_others_go_in(self):
        entries = [{"name": n, "scientific_name": n} for n in ("Cat", "Lynx")]
        output, failed = await self.run_seed(entries, {"Cat": FELID, "Lynx": None})
        self.assertTrue(failed)
        self.assertIn("Lynx: no taxa (not added)", output)
        self.assertEqual(await self.names(), {"Cat"})
        # Wikidata answers this time.
        output, failed = await self.run_seed(entries, {"Lynx": FELID})
        self.assertFalse(failed, output)
        self.assertEqual(await self.names(), {"Cat", "Lynx"})

    async def test_an_invalid_animal_already_there_is_reported_and_kept(self):
        async with self.sessions() as session:
            session.add(animal("|Panthera|", name="Cat"))
            await session.commit()
        entry = {"name": "Cat", "scientific_name": "Cat"}
        output, failed = await self.run_seed([entry], {})
        self.assertTrue(failed)
        self.assertIn("is in none", output)
        self.assertNotIn("not added", output)
        self.assertEqual(await self.names(), {"Cat"})
        # Fixed by hand, as the message says.
        output, failed = await self.run_seed([{**entry, "taxa": FELID}], {})
        self.assertFalse(failed, output)


if __name__ == "__main__":
    unittest.main()
