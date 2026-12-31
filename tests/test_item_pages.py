"""!items' pages, and the section pagination they share with /reserve."""
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from support import DatabaseFileTests  # first: it sets the environment

import discord

from bot import worlds, zones
from bot.abilities import POWERS
from bot.cogs import fights as fights_cog
from bot.cogs.fights import ITEMS_PER_PAGE, MAX_IDS_SHOWN, catalogue_pages, item_pages
from bot.cogs.rolls import PAGE_CHARS, PAGE_SIZE, RARITY_LABEL, PaginatorView, paginate_sections
from bot.items import ITEM_RARITIES, ITEMS
from bot.models import Animal, Item, Rescue

MEMBER = SimpleNamespace(id=1, display_name="Player")


def item(number, kind="silex", rarity="common", rescue_id=None, ability=None):
    return Item(id=number, guild_id=-1, user_id=1, kind=kind, rarity=rarity, rescue_id=rescue_id, ability=ability)


def text(pages):
    return "\n".join(p.description for p in pages)


class SectionTests(unittest.TestCase):
    def pages(self, *sections, **more):
        return [p.description.split("\n") for p in paginate_sections("T", list(sections), discord.Color.green(), **more)]

    def test_page_size_and_repeated_headers(self):
        pages = self.pages(("A", [f"a{n}" for n in range(5)]), ("B", ["b0"]), page_size=4)
        self.assertEqual(pages, [["A", "a0", "a1", "a2"], ["A (suite)", "a3", "a4"], ["B", "b0"]])

    def test_the_default_page_size_is_unchanged(self):
        pages = self.pages(("A", [str(n) for n in range(40)]))
        self.assertEqual([len(p) for p in pages], [PAGE_SIZE, PAGE_SIZE, 3])

    def test_long_lines_end_a_page_early(self):
        lines = [f"{n}" + "x" * 700 for n in range(12)]
        pages = paginate_sections("T", [("A", lines)], discord.Color.green())
        self.assertTrue(all(len(p.description) <= PAGE_CHARS for p in pages))
        self.assertEqual([l for p in pages for l in p.description.split("\n") if l[0].isdigit()], lines)


class ItemPageTests(unittest.TestCase):
    def test_empty_bag(self):
        pages = item_pages([], {}, MEMBER)
        self.assertEqual(len(pages), 1)
        self.assertIn("*vide*", pages[0].description)
        self.assertIn("items equip", pages[0].footer.text)

    def test_order_and_grouping(self):
        owned = [item(1), item(2, "pangee", "mythic"), item(3), item(4, "duvet"), item(5, "silex", rescue_id=9)]
        shown = text(item_pages(owned, {9: "Smilodon"}, MEMBER))
        places = [shown.index(x) for x in ("Équipés", "`#5`", "Smilodon", "Sac · mythique", "`#2`", "Sac · commun", "`#1` `#3`")]
        self.assertEqual(places, sorted(places))
        self.assertIn("Silex de Flinthare ×2", shown)
        self.assertNotIn("Touffe de Quickpaw ×", shown)

    def test_engraved_bones_are_grouped_by_ability(self):
        owned = [item(n, "os_grave", "rare", ability=a) for n, a in ((1, "Fangrot"), (2, "Loamy"), (3, "Fangrot"))]
        shown = text(item_pages(owned, {}, MEMBER))
        self.assertIn("`#1` `#3`", shown)
        self.assertEqual(shown.count("Coffret de Mimic"), 2)
        self.assertIn("Coffret de Mimic (Croque-cheville)", shown)
        self.assertIn(POWERS["Fangrot"].effect(), shown)

    def test_many_identical_items(self):
        shown = text(item_pages([item(n) for n in range(1, 201)], {}, MEMBER))
        self.assertIn("×200", shown)
        self.assertEqual(shown.count("`#"), MAX_IDS_SHOWN)

    def test_a_full_collection_shows_everything_within_discords_limits(self):
        # Every kind, in the bag and on 100 animals.
        kinds = [(k.key, k.rarity) for k in ITEMS]
        owned = [item(10**6 + n, *kind) for n, kind in enumerate(kinds)]
        owned += [item(2 * 10**6 + n, *kinds[n % 50], rescue_id=n // 2 + 1) for n in range(200)]
        pages = item_pages(owned, {n: f"Animal au nom assez long {n}" for n in range(1, 101)}, MEMBER)
        for page in pages:
            self.assertLessEqual(len(page.description), 4096)
            self.assertLessEqual(len(page), 6000)
            self.assertLessEqual(sum(not line.startswith("  ") for line in page.description.split("\n")), ITEMS_PER_PAGE)
        self.assertEqual(sorted(map(int, re.findall(r"`#(\d+)`", text(pages)))), sorted(i.id for i in owned))
        self.assertTrue(pages[-1].footer.text.startswith(f"Page {len(pages)}/{len(pages)} · "))


class CatalogueTests(unittest.TestCase):
    def test_every_item_with_its_effect(self):
        owned = [item(1), item(2), item(3, "pangee", "mythic", rescue_id=9)]
        pages = catalogue_pages(owned)
        shown = text(pages)
        for kind in ITEMS:
            self.assertEqual(shown.count(f"**{kind.label}**"), 1, kind.key)
            self.assertIn(f"*{kind.description}*", shown)
        self.assertIn("✅ 🪨 **Silex de Flinthare** ×2\n", shown)
        self.assertIn("**Larme de Tiamat**\n", shown)  # equipped ones count too
        self.assertEqual(shown.count("✅"), 2)
        self.assertIn(f"2/{len(ITEMS)}", pages[0].title)
        places = [shown.index(f"**{RARITY_LABEL[r].capitalize()}**") for r in ITEM_RARITIES]
        self.assertEqual(places, sorted(places))
        for number, page in enumerate(pages, 1):
            self.assertLessEqual(len(page.description), 4096)
            self.assertLessEqual(len(page), 6000)
            self.assertTrue(page.footer.text.startswith(f"Page {number}/{len(pages)} · "))

    def test_where_they_drop(self):
        """"zones 2 à 7" must be true: no zone skipped in between."""
        shown = text(catalogue_pages([]))
        self.assertNotIn("✅", shown)
        for rarity in ITEM_RARITIES:
            found = [n for n, z in enumerate(zones.ZONES, 1) if z.drops.get(rarity)]
            self.assertEqual(found, list(range(found[0], found[-1] + 1)), rarity)
            self.assertRegex(shown, rf"butin des zones {found[0]} (à|et) {found[-1]}\b")


class CommandTests(DatabaseFileTests):
    async def test_the_command_sends_pages_only_when_needed(self):
        async with self.sessions() as session:
            scope = await worlds.scope_for_world(session, 100, 2)
            who = Animal(name="Smilodon", scientific_name="Smilodon", world=2, rarity="rare")
            session.add(who)
            await session.flush()
            rescue = Rescue(guild_id=scope, user_id=1, animal_id=who.id, appeal=3)
            session.add(rescue)
            await session.flush()
            session.add(Item(guild_id=scope, user_id=1, kind="silex", rarity="common", rescue_id=rescue.id))
            session.add(Item(guild_id=scope, user_id=2, kind="lazare", rarity="mythic"))  # someone else's
            await session.commit()
            await worlds.move_to(session, 100, 1, 2)
        sent = []

        async def send(content=None, **kwargs):
            sent.append(kwargs)

        ctx = SimpleNamespace(guild=SimpleNamespace(id=100), author=MEMBER, send=send)
        cog = fights_cog.Fights(None)
        with patch.object(fights_cog, "SessionLocal", self.sessions):
            await cog.items.callback(cog, ctx)
            self.assertNotIn("view", sent[-1])
            self.assertIn("→ **Smilodon**", sent[-1]["embed"].description)
            self.assertNotIn("Lazare", sent[-1]["embed"].description)
            async with self.sessions() as session:
                session.add_all(
                    Item(guild_id=scope, user_id=1, kind=k.key, rarity=k.rarity) for k in ITEMS)
                await session.commit()
            await cog.items.callback(cog, ctx)
            view = sent[-1]["view"]
            self.assertIsInstance(view, PaginatorView)
            await cog.items_all.callback(cog, ctx)
            everything = sent[-1]["view"]
            self.assertIn(f"{len(ITEMS)}/{len(ITEMS)}", everything.pages[0].title)
            everything.stop()
            self.assertGreater(len(view.pages), 1)
            self.assertEqual(view.owner_id, 1)
            view.stop()


if __name__ == "__main__":
    unittest.main()
