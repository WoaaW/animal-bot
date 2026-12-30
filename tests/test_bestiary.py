"""World 2's creatures (bot/bestiary.py, data/bestiary.json): complete, all
different, and shown the way players expect."""
import math
import random
import re
import statistics
import unittest
from collections import Counter
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from support import DatabaseFileTests  # first: it sets the environment

from bot import bestiary, dinosaurs, taxonomy
from bot.bestiary import ABILITIES, ENTRIES, FAMILIES, HABITATS, ZONES, ability_of, seed_entry
from bot.cogs import dinos as dinos_cog
from bot.cogs.chat import Chat
from bot.cogs.profile import Profile
from bot.cogs.species_collections import Collections
from bot.cogs.camp import animal_card, copy_line, copy_option
from bot.cogs.economy import pity_line, shop_embed
from bot.cogs.rolls import (
    RARITY_ODDS, RolledAnimal, Rolls, add_stats_field, animal_badge, animal_embed, label_of, new_dino_perks, rarity_initials,
    rarity_odds, roll_embed,
)
from bot.economy import BASE_ROLLS, get_status, hatch_fossils
from bot.milestones import milestones_of
from bot.models import Animal, PlayerState, PlayerWorld, Rescue, WorldScope
from bot.stats import PROFILE, give_stats
from bot.species_collections import collections_of, completed


def creatures():
    return [Animal(id=n, **seed_entry(e)) for n, e in enumerate(ENTRIES, 1)]


POOL = {a.name: a for a in creatures()}
MEMBER = type("Member", (), {"display_name": "Kim"})()


class DataTests(unittest.TestCase):
    def test_complete_and_all_different(self):
        self.assertEqual(len(ENTRIES), 150)
        self.assertEqual(set(ABILITIES), {e["name"] for e in ENTRIES})
        labels, effects = zip(*((a.label, a.effect) for a in ABILITIES.values()))
        columns = {f: [e[f] for e in ENTRIES] for f in ("name", "picture", "description")}
        for field, values in {**columns, "ability": labels, "effect": effects}.items():
            self.assertTrue(all(values), field)
            self.assertEqual(len(set(values)), 150, field)
        self.assertEqual(len({bestiary.picture_name(e["name"]) for e in ENTRIES}), 150)
        for e in ENTRIES:
            self.assertRegex(bestiary.picture_name(e["name"]), r"^[a-z0-9_]+\.jpg$")
            self.assertIn(e["rarity"], RARITY_ODDS)
            self.assertIn(e["profile"], PROFILE)
            self.assertLessEqual(len(e["description"]), 300)

    def test_the_checks_of_the_seed_accept_them(self):
        world = [p for p in taxonomy.all_problems(list(POOL.values())) if not p.startswith("world 1")]
        self.assertEqual(world, [])

    def test_seventeen_creatures_and_a_boss_in_each_zone(self):
        for zone in HABITATS:
            own = [e for e in ENTRIES if e["zone"] == zone]
            bosses = [e for e in own if e.get("boss")]
            self.assertEqual((len(own) - len(bosses), len(bosses)), (17, 1), zone)
            rollable = {e["rarity"] for e in own if not e.get("boss")}
            self.assertEqual(rollable, set(RARITY_ODDS) - {"dinosaur"}, zone)

    def test_milestones_and_collections(self):
        self.assertEqual([m.label for m in milestones_of(2)], [ZONES[z].label for z in HABITATS])
        self.assertEqual({c.label for c in collections_of(2)}, set(FAMILIES.values()))
        # A shared name would always give the collection (find_group).
        self.assertFalse({m.label for m in milestones_of(2)} & {c.label for c in collections_of(2)})
    def test_the_collections_difficulties(self):
        """Each family's follows the hours it takes to find enough of it, like
        world 1's (bot/species_collections.py): no luck level, 10 rolls an hour."""
        bounds = (("easy", 25), ("medium", 50), ("hard", 75), ("very_hard", 100), ("extreme", math.inf))
        rollable = [a for a in POOL.values() if not a.boss]
        tiers = Counter(a.rarity for a in rollable)
        odds = {r: o for r, o in rarity_odds(0).items() if o and r in tiers}
        rng = random.Random(1)
        for collection in collections_of(2):
            chances = [odds[a.rarity] / sum(odds.values()) / tiers[a.rarity]
                       for a in rollable if collection.includes(a) and a.rarity in odds]
            self.assertGreaterEqual(len(chances), collection.target, collection.label)
            draws = [sorted(rng.expovariate(c) for c in chances)[collection.target - 1] for _ in range(1500)]
            hours = statistics.mean(draws) / BASE_ROLLS
            self.assertEqual(next(d for d, most in bounds if hours <= most), collection.difficulty,
                             f"{collection.label}: {hours:.0f} h")

    def test_a_family_needs_its_own_number(self):
        family = next(c for c in collections_of(2) if c.label == "Plantes")
        plants = [a for a in POOL.values() if family.includes(a)]
        self.assertEqual(completed(plants[:family.target - 1]), [])
        self.assertEqual(completed(plants[:family.target]), [family])
        shown = Collections._overview(MEMBER, plants[:family.target], 2)
        self.assertIn(f"✓ **Plantes** `|{'*' * family.target}|` {family.target}/{family.target}", str(shown.to_dict()))
        self.assertNotIn("None", str(shown.description))


class ShownTests(unittest.TestCase):
    def test_cards(self):
        for animal in POOL.values():
            embed = animal_embed(animal, full=True)
            self.assertEqual(embed.image.url, f"attachment://{bestiary.picture_name(animal.name)}")
            self.assertEqual((embed.url, embed.footer.text), (bestiary.ARTIST_URL, bestiary.CREDIT))
            self.assertIn(animal.description, embed.description)
            self.assertNotIn(f"*{animal.name}*", embed.description)  # no made-up scientific name
            self.assertNotIn("UICN", embed.description)
            self.assertNotIn("dinosaure", embed.description)
            add_stats_field(embed, animal, [])
            self.assertIn(ability_of(animal).label, embed.fields[0].value)
            self.assertLessEqual(len(embed.fields[0].value), 1024)

    def test_kitsune(self):
        animal = POOL["Kitsune"]
        self.assertTrue(animal_embed(animal, full=False).description.startswith("*Forêt Murmurante · Crocs* — **mythique**"))
        self.assertEqual(animal_badge(animal), "🌿")
        roll = roll_embed(RolledAnimal(animal, 3, 1), [])
        self.assertIn("Crocs · 0/13", [f.value for f in roll.fields])

    def test_a_boss_shows_no_rarity(self):
        text = animal_embed(POOL["Jubokko"], full=False).description
        self.assertTrue(text.startswith("*Forêt Murmurante · Plantes* — **boss**\n"), text)

    def test_the_first_world_is_unchanged(self):
        lion = Animal(name="Lion", scientific_name="Panthera leo", rarity="rare", world=1, wiki_url="https://w", taxa="|Felidae|",
                      description="Un félin. Il dort.")
        embed = animal_embed(lion, full=False)
        self.assertTrue(embed.description.startswith("*Panthera leo* — **rare**"))
        self.assertEqual(embed.footer.text, "Source : Wikipédia")
        self.assertIsNone(ability_of(lion))
        rex = Animal(name="Rex", scientific_name=dinosaurs.TREX, rarity="dinosaur", world=1)
        self.assertEqual((label_of(rex), rarity_initials(rex)), ("dinosaure", "D"))

    def test_camp(self):
        copy, animal = Rescue(id=1, appeal=3), POOL["Carbuncle"]
        give_stats(copy, animal)
        self.assertIn("Rubis vivant", copy_line(copy, animal))
        self.assertTrue(copy_option(copy, animal).description.startswith("Rubis vivant · Agile · légendaire"))
        card = animal_card(copy, animal, [], expanded=True)
        self.assertIn(ABILITIES["Carbuncle"].effect, [f for f in card.fields if f.name == "Capacité"][0].value)
        self.assertIn(bestiary.CREDIT, card.footer.text)


class ZodiacTests(DatabaseFileTests):
    SIGNS = [POOL[n] for n in dinosaurs.ZODIAC]
    LAST = POOL[dinosaurs.OPHIUCHUS]

    def test_the_tier(self):
        tier = {a.name for a in POOL.values() if a.rarity == dinosaurs.DINO_TIER}
        self.assertEqual(tier, {*dinosaurs.ZODIAC, dinosaurs.OPHIUCHUS})
        self.assertEqual(len(dinosaurs.ZODIAC), 12)
        self.assertEqual((label_of(self.LAST), rarity_initials(self.LAST)), ("zodiaque", "Z"))
        self.assertEqual(len({animal_badge(a) for a in (*self.SIGNS, self.LAST)}), 13)
        for group in dinosaurs.ZODIAC_GROUPS:
            self.assertEqual({POOL[s].taxa.split("|")[1] for s in group.species},
                             {next(k for k, z in ZONES.items() if z.label == group.label)})

    def test_the_thirteenth_waits_for_the_twelve(self):
        pool = list(POOL.values())
        some, every = dinosaurs.dino_bonus(self.SIGNS[1:]), dinosaurs.dino_bonus(self.SIGNS)
        self.assertNotIn(self.LAST, dinosaurs.rollable(pool, some))
        self.assertEqual(dinosaurs.rollable(pool, every), pool)
        self.assertEqual(len(dinosaurs.rollable(pool, some)), 149)

    def test_announcements(self):
        self.assertIn("Zodiaque 1/12", new_dino_perks([], self.SIGNS[0]))
        self.assertNotIn("treizième", new_dino_perks([], self.SIGNS[0]))
        self.assertIn("treizième", new_dino_perks(self.SIGNS[1:], self.SIGNS[0]))
        self.assertIn("treizième", new_dino_perks(self.SIGNS, self.LAST))
        self.assertEqual(new_dino_perks(self.SIGNS, self.SIGNS[0]), "")
        gained, lost = dinosaurs.perk_changes(self.SIGNS[1:], self.SIGNS)
        self.assertEqual((len(gained), lost), (1, []))
        self.assertEqual(dinosaurs.perk_changes(self.SIGNS, self.SIGNS[1:])[1][0].count("treizième"), 1)

    def test_dinos_command(self):
        for owned, count, last in (([], 0, "Réunis"), (self.SIGNS, 12, "peut maintenant"), ([*self.SIGNS, self.LAST], 12, "✅")):
            embed = dinos_cog.zodiac_embed(owned, {}, [], MEMBER)
            self.assertIn(f"{count}/12", embed.title)
            self.assertEqual(len(embed.fields), 5)
            self.assertIn(last, embed.fields[-1].value)

    async def test_the_chat_ignores_the_signs(self):
        async with self.sessions() as session:
            session.add_all(creatures())
            await session.commit()
        with patch("bot.cogs.chat.SessionLocal", self.sessions):
            known = {a.name for _, a in await Chat(None)._load_animals()}
        self.assertEqual(known, set(POOL) - {*dinosaurs.ZODIAC, dinosaurs.OPHIUCHUS})

    async def test_lists_and_profile(self):
        async with self.sessions() as session:
            session.add(WorldScope(id=1, guild_id=100, world=2))
            session.add(PlayerWorld(guild_id=100, user_id=1, current=2, unlocked=2))
            session.add_all(creatures())
            await session.flush()
            for name in ("Leo", "Kitsune", "Jubokko"):
                animal = POOL[name]
                copy = Rescue(guild_id=-1, user_id=1, animal_id=animal.id, appeal=3)
                give_stats(copy, animal)
                session.add(copy)
            await session.commit()
        ctx = SimpleNamespace(guild=SimpleNamespace(id=100), send=AsyncMock(), defer=AsyncMock(), interaction=None,
                              author=SimpleNamespace(id=1, display_name="Kim", display_avatar=SimpleNamespace(url="https://a/b.png")),
                              message=SimpleNamespace(mentions=[]))

        async def title(**kwargs):
            await Rolls(None).animals.callback(Rolls(None), ctx, **kwargs)
            sent = ctx.send.await_args.kwargs
            sent["view"].stop()
            return sent["embed"].title

        with patch("bot.cogs.rolls.SessionLocal", self.sessions), patch("bot.cogs.profile.SessionLocal", self.sessions), patch("bot.cogs.totems.SessionLocal", self.sessions), \
                patch("bot.db.SessionLocal", self.sessions):
            self.assertEqual(await title(group="zodiaque"), "Signes du zodiaque (13) · 1 sauvés ici")
            self.assertEqual(await title(group="mythique"), "Animaux mythiques (7) · 1 sauvés ici")  # no boss
            await Profile(None).profile.callback(Profile(None), ctx)
        view = ctx.send.await_args.kwargs["view"]
        view.stop()
        self.assertIn("Espèces : **2/132**", view.embeds[0].description)  # the boss doesn't count

    async def test_stardust_calls_a_sign_never_the_thirteenth(self):
        async with self.sessions() as session:
            session.add(WorldScope(id=1, guild_id=100, world=2))
            session.add_all(creatures())
            session.add(PlayerState(guild_id=-1, user_id=1, fossils=1000, luck_level=10))
            await session.commit()
            names = Counter()
            for _ in range(60):
                names[(await hatch_fossils(session, -1, 1, None)).rescue.animal.name] += 1
            self.assertLessEqual(set(names), set(dinosaurs.ZODIAC))
            self.assertGreater(len(names), 6)
            status = await get_status(session, -1, 1)
            text = str(shop_embed(status).to_dict()) + pity_line(status, 12)
        self.assertRegex(text, "fragments d'étoile")
        self.assertIn("signe du zodiaque", text)
        self.assertIsNone(re.search("dinosaur|fossile|T-rex", text, re.I))


if __name__ == "__main__":
    unittest.main()
