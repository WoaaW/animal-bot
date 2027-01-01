"""World 2's creatures (bot/bestiary.py, data/bestiary.json): complete, all
different, and shown the way players expect."""
import re
import unittest
from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from support import DatabaseFileTests  # first: it sets the environment

from bot import bestiary, dinosaurs, pictures, taxonomy
from bot.bestiary import ABILITIES, ENTRIES, HABITATS, ZONES, ability_of, seed_entry
from bot.cogs import dinos as dinos_cog
from bot.cogs.chat import Chat
from bot.cogs.profile import Profile
from bot.cogs.camp import animal_card, copy_line, copy_option
from bot.cogs.economy import pity_line, shop_embed
from bot.cogs.species_collections import Collections
from bot.cogs.top import Top
from bot.cogs.rolls import (
    RARITY_ODDS, RescueView, RolledAnimal, Rolls, add_stats_field, animal_badge, animal_embed, animal_header, find_group, label_of,
    new_dino_perks, no_group, rarity_initials, reserve_pages, roll_embed,
)
from bot.economy import get_status, hatch_fossils
from bot.milestones import milestones_of
from bot.models import Animal, PlayerState, PlayerWorld, Rescue, WorldScope
from bot.seed import seed
from bot.stats import PROFILE
from bot.species_collections import collections_of, completed, total_bonus


def creatures():
    return [Animal(id=n, **seed_entry(e)) for n, e in enumerate(ENTRIES, 1)]


POOL = {a.name: a for a in creatures()}
MEMBER = SimpleNamespace(display_name="Kim", display_avatar=SimpleNamespace(url="https://a/b.png"))


class DataTests(unittest.TestCase):
    def test_complete_and_all_different(self):
        self.assertEqual(len(ENTRIES), 150)
        self.assertEqual(set(ABILITIES), {e["name"] for e in ENTRIES})
        labels, effects = zip(*((a.label, a.effect) for a in ABILITIES.values()))
        columns = {"name": [e["name"] for e in ENTRIES],
                   "sprite": [(e["sprite"], e.get("recolor")) for e in ENTRIES]}  # the same one only in other colors
        for field, values in {**columns, "ability": labels, "effect": effects}.items():
            self.assertTrue(all(values), field)
            self.assertEqual(len(set(values)), 150, field)
        self.assertEqual(len({bestiary.picture_name(e["name"]) for e in ENTRIES}), 150)
        for e in ENTRIES:
            self.assertRegex(bestiary.picture_name(e["name"]), r"^[a-z0-9_]+\.gif$")
            self.assertIn(e["rarity"], RARITY_ODDS)
            self.assertIn(e["profile"], PROFILE)

    def test_every_card_is_there_and_moves(self):
        files = {p.name: p.read_bytes() for p in pictures.FOLDER.glob("*.gif")}
        self.assertEqual(set(files), {bestiary.picture_name(e["name"]) for e in ENTRIES})
        for name, data in files.items():
            self.assertEqual((data[:6], data[6:10]), (b"GIF89a", bytes((128, 2, 224, 1))), name)  # 640 × 480
            self.assertGreater(data.count(b"\x21\xf9\x04"), 5, name)  # one before each frame
            self.assertIn(b"NETSCAPE2.0\x03\x01\x00\x00", data, name)  # forever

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

    def test_the_lands_are_milestones_and_nothing_is_a_collection(self):
        self.assertEqual([m.label for m in milestones_of(2)], [ZONES[z].label for z in HABITATS])
        self.assertEqual(collections_of(2), [])
        everything = list(POOL.values())
        self.assertEqual((completed(everything), total_bonus(everything)), ([], 0))
        self.assertGreater(len(collections_of(1)), 20)  # world 1 keeps its own

    def test_a_family_is_not_a_group_anymore(self):
        self.assertIsNone(find_group("Crocs", 2))
        self.assertEqual(find_group("foret murmurante", 2).label, "Forêt Murmurante")
        self.assertNotIn("collection", no_group("Crocs", 2))
        self.assertIn("collection", no_group("Crocs", 1))


class ShownTests(unittest.TestCase):
    def test_cards(self):
        for animal in POOL.values():
            embed = animal_embed(animal, full=True)
            self.assertEqual(embed.image.url, f"attachment://{bestiary.picture_name(animal.name)}")
            self.assertEqual((embed.url, embed.footer.text), (None, None))
            self.assertEqual(embed.description, animal_header(animal))  # no description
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
        self.assertEqual([f.name for f in roll.fields], ["Aura"])  # no collections in this world

    def test_a_boss_shows_no_rarity(self):
        text = animal_embed(POOL["Jubokko"], full=False).description
        self.assertEqual(text, "*Forêt Murmurante · Plantes* — **boss**")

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
        self.assertIn("Rubis vivant", copy_line(copy, animal))
        self.assertTrue(copy_option(copy, animal).description.startswith("Rubis vivant · Agile · légendaire"))
        card = animal_card(copy, animal, [], expanded=True)
        self.assertIn(ABILITIES["Carbuncle"].effect, [f for f in card.fields if f.name == "Capacité"][0].value)
        self.assertEqual(card.footer.text, "Exemplaire #1")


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

    async def test_the_seed_takes_them_as_they_are(self):
        async with self.sessions() as session:
            old = creatures()[0]
            old.description, old.wiki_url, old.image_url = "Un texte.", "https://w", "attachment://kawabun.jpg"
            session.add(old)
            await session.commit()
        with (patch("bot.seed.SessionLocal", self.sessions), patch("bot.seed.init_db", AsyncMock()), patch("bot.seed.json.loads", return_value=[]),
              patch("bot.seed.fetch_wikipedia", side_effect=AssertionError("nothing to fetch")), patch("builtins.print")):
            with self.assertRaises(SystemExit):  # world 1 is empty here, its checks complain
                await seed()
        async with self.sessions() as session:
            stored = (await session.execute(select(Animal))).scalars().all()
        self.assertEqual({(a.description, a.wiki_url) for a in stored}, {("", None)})
        self.assertEqual({a.name: a.image_url for a in stored}, {n: a.image_url for n, a in POOL.items()})

    async def test_more_about_a_creature_is_its_ability(self):
        sent = AsyncMock()
        view = RescueView(POOL["Amarok"], -1, 3, 1)
        await view.more.callback(SimpleNamespace(response=SimpleNamespace(send_message=sent)))
        view.stop()
        self.assertIn(ABILITIES["Amarok"].effect, sent.await_args.kwargs["embed"].fields[0].value)

    async def test_lists_and_profile(self):
        async with self.sessions() as session:
            session.add(WorldScope(id=1, guild_id=100, world=2))
            session.add(PlayerWorld(guild_id=100, user_id=1, current=2, unlocked=2))
            session.add_all(creatures())
            await session.flush()
            for name in ("Leo", "Kitsune", "Jubokko"):
                animal = POOL[name]
                copy = Rescue(guild_id=-1, user_id=1, animal_id=animal.id, appeal=3)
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
            self.assertEqual(await title(group="zodiaque"), "Signes du zodiaque (13) · 1 sauvé ici")
            self.assertEqual(await title(group="mythique"), "Créatures mythiques (7) · 1 sauvée ici")  # no boss
            await Profile(None).profile.callback(Profile(None), ctx)
        view = ctx.send.await_args.kwargs["view"]
        view.stop()
        self.assertIn("Espèces : **2/132**", view.embeds[0].description)  # the boss doesn't count
        self.assertNotIn("collection", view.embeds[0].description)
        self.assertEqual(list(view.tabs), ["Équipe", "Réserve", "Milestones"])

    async def test_no_collections_on_the_screens(self):
        async with self.sessions() as session:
            session.add(WorldScope(id=1, guild_id=100, world=2))
            session.add(PlayerWorld(guild_id=100, user_id=1, current=2, unlocked=2))
            session.add_all(creatures())
            await session.flush()
            session.add(Rescue(guild_id=-1, user_id=1, animal_id=POOL["Kitsune"].id, appeal=3))
            await session.commit()
        ctx = SimpleNamespace(guild=SimpleNamespace(id=100, name="Zoo"), send=AsyncMock(), defer=AsyncMock(),
                              author=SimpleNamespace(id=1, display_name="Kim"))
        cog = Collections(SimpleNamespace())
        with patch("bot.cogs.top.SessionLocal", self.sessions), patch("bot.db.SessionLocal", self.sessions):
            await cog.collections.callback(cog, ctx)
            self.assertIn("/milestones", ctx.send.await_args.args[0])
            await cog.collections.callback(cog, ctx, group="Crocs")
            self.assertEqual(ctx.send.await_args.args[0], "Aucun milestone ne s'appelle « Crocs ».")
            await Top(None).top.callback(Top(None), ctx)
        view = ctx.send.await_args.kwargs["view"]
        view.stop()
        self.assertEqual([b.label for b in view.children], ["Score", "Runes"])
        self.assertNotIn("Crocs", str(reserve_pages([(POOL["Kitsune"], Rescue(id=1, appeal=3, rescued_at=datetime(2026, 12, 31)))],
                                                    MEMBER)[0].to_dict()))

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
