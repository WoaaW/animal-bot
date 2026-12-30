"""The bot's own emojis (bot/emojis.py), with a fake Discord client."""
import asyncio
import itertools
import random
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import support  # noqa: F401  first: it sets the environment

from bot import emojis
from bot.abilities import POWERS
from bot.cogs import fights
from bot.cogs.fight_display import Scene, round_pages, summary_embed
from bot.combat import BACK, FRONT, enemy_fighter, simulate, team_fighter
from bot.items import ITEM, ITEMS, item_name
from bot.models import Animal, Item, Rescue
from bot.stats import PROFILE, give_stats

MARKUP = re.compile(r"<a?:\w+:\d+>")


class Client:
    """Keeps the emojis it's sent, like the application would."""

    def __init__(self, broken=False):
        self.emojis, self.sent, self.broken = [], [], broken

    async def fetch_application_emojis(self):
        if self.broken:
            raise ConnectionError
        return list(self.emojis)

    async def create_application_emoji(self, *, name, image):
        if image == b"refused":
            raise ValueError("bad image")
        self.sent.append(name)
        emoji = type("Emoji", (), {"name": name, "__str__": lambda e: f"<:{e.name}:{10**18}>"})()
        self.emojis.append(emoji)
        return emoji


class EmojiTests(unittest.TestCase):
    def setUp(self):
        for cache in (emojis._custom, emojis._standard):
            patcher = patch.dict(cache, clear=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def sync(self, client, **files):
        for name, data in files.items():
            (self.folder / f"{name}.png").write_bytes(data)
        asyncio.run(emojis.sync(client, self.folder))

    def everything_custom(self):
        emojis._custom.update({k: f"<:{k}_abcdef:{10**18}>" for k in emojis.known_keys()})

    def test_uploaded_once_and_again_when_changed(self):
        client = Client()
        self.sync(client, profile_agile=b"one")
        self.assertRegex(PROFILE["agile"].emoji, r"^<:profile_agile_\w{6}:\d+>$")
        first = PROFILE["agile"].emoji
        self.sync(client)  # a restart
        self.assertEqual((len(client.sent), PROFILE["agile"].emoji), (1, first))
        self.sync(client, profile_agile=b"two")
        self.assertEqual(len(client.sent), 2)
        self.assertNotEqual(PROFILE["agile"].emoji, first)

    def test_the_rest_stays_standard(self):
        with self.assertLogs("bot", "WARNING") as logs:
            self.sync(Client(), profile_agile=b"ok", profile_agil=b"typo", profile_armored=b"refused",
                      item_silex=b"x" * (emojis.MAX_BYTES + 1))
        self.assertEqual(len(logs.output), 3)
        self.assertEqual((PROFILE["armored"].emoji, ITEM["silex"].emoji), ("🐢", ITEM["silex"].standard_emoji))
        self.assertIn("profile_agile", PROFILE["agile"].emoji)

    def test_discord_down(self):
        with self.assertLogs("bot", "WARNING"):
            self.sync(Client(broken=True), profile_agile=b"ok")
        self.assertEqual(PROFILE["agile"].emoji, "🪶")

    def test_plain(self):
        self.everything_custom()
        name = item_name(Item(kind="os_grave", rarity="rare", ability="Fangrot"))
        self.assertEqual(len(MARKUP.findall(name)), 1)
        self.assertEqual(emojis.plain(name), f"{ITEM['os_grave'].standard_emoji} Os gravé (Croque-cheville)")

    def test_power_in_info(self):
        """The longest /info stats field: every emoji custom, many copies."""
        import discord
        from bot.cogs.camp import animal_card
        from bot.cogs.rolls import add_stats_field

        self.everything_custom()
        for name, profile in zip(POWERS, itertools.cycle(PROFILE)):
            animal = Animal(name=name, scientific_name=name, rarity="mythic", world=2, taxa=f"|{profile}|")
            copies = [Rescue(appeal=6) for _ in range(15)]
            for copy in copies:
                give_stats(copy, animal)
            embed = discord.Embed()
            add_stats_field(embed, animal, copies)
            text = embed.fields[0].value
            self.assertLessEqual(len(text), 1024)
            self.assertIn("<:stat_puissance_patte_", text)
            shown = len(re.findall(r"· \*\*\d{3}\*\* ·", text))
            self.assertGreaterEqual(shown, 5)
            self.assertTrue(text.endswith(f"… et {15 - shown} autres"))
            self.assertNotRegex(MARKUP.sub("", text), r"<a?:|:\d{5,}")
        self.assertIn("<:stat_puissance_patte_", animal_card(copies[0], animal, []).description)

    def test_names(self):
        readme = (emojis.FOLDER / "README.md").read_text()
        for key in emojis.known_keys():
            self.assertRegex(key, r"^[a-z0-9_]{2,25}$")  # 32 with the hash
            self.assertIn(f"`{key}`", readme)
        known = set(emojis.known_keys())
        for path in emojis.FOLDER.iterdir():
            if path.suffix in emojis.SUFFIXES:
                self.assertIn(path.stem, known)

    def test_fights_with_custom_emojis_everywhere(self):
        self.everything_custom()
        for seed in range(40):
            rng = random.Random(seed)
            random.seed(seed)

            def animal(n):
                profile = rng.choice(list(PROFILE.values()))
                return Animal(name=f"Un animal au nom long {n}", scientific_name=rng.choice(list(POWERS)), rarity="legendary",
                              world=2, taxa=f"|{profile.key}|")

            team = []
            for n in range(5):
                copy, who = Rescue(appeal=5), animal(n)
                give_stats(copy, who)
                held = [(k.key, "Fangrot") for k in rng.sample(ITEMS, 2)]
                team.append(team_fighter(copy, who, FRONT if n < 3 else BACK, held))
            result = simulate(team, [enemy_fighter(animal(9 + n), 3, 3, boss=n == 0) for n in range(rng.randint(1, 4))], rng)
            scene = Scene("Combat", fights.ZONE_COLOR, fights.boss_line(("Leviathan",), "-# 👑 "), ["Fin"])
            for page in [*round_pages(result, scene), summary_embed(result, scene)]:
                with self.subTest(seed=seed, page=page.title):
                    self.assertLessEqual(len(page), 6000)
                    self.assertLessEqual(len(page.description), 4096)
                    self.assertIn("Déluge", page.description)
                    self.assertTrue(all(len(f.value) <= 1024 and len(f.name) <= 256 for f in page.fields))
                    for text in [page.title, page.description, *(t for f in page.fields for t in (f.name, f.value))]:
                        self.assertNotRegex(MARKUP.sub("", text), r"<a?:|:\d{5,}")  # none cut in half
                    self.assertNotRegex(page.footer.text, MARKUP)


if __name__ == "__main__":
    unittest.main()
