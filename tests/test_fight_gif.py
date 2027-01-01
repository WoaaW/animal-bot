"""The fights' GIF (bot/fight_gif.py): its art, where it puts what happens in
the fight, the file itself, and the message it's sent in."""
import asyncio
import io
import json
import random
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import support  # noqa: F401  (first: it sets the environment)

import discord
from PIL import Image

from bot import fight_gif, pictures, zones
from bot.bestiary import ENTRIES, HABITATS, picture_name, seed_entry
from bot.cogs import fights
from bot.combat import simulate
from bot.zone_tuning import STAGES, load, random_team
from discord.http import handle_message_parameters

ANIMALS, POOL = load()


def fought(level, seed=0):
    rng = random.Random(f"{level}:{seed}")
    team = random_team(STAGES[(level - 1) // 7][seed % 2], POOL, rng)
    return simulate(team, zones.enemies_of(level, ANIMALS), rng)


def script_of(level, seed=0):
    result = fought(level, seed)
    return result, json.loads(json.dumps(fight_gif.script(result, HABITATS[zones.place(level)[0] - 1])))


class ArtTests(unittest.TestCase):
    def test_every_creature_and_land_has_its_own(self):
        wanted = {picture_name(e["name"]).removesuffix(".gif") for e in ENTRIES}
        wanted |= {f"land_{key}" for key in HABITATS} | {"spark", "spark_crit"}
        self.assertEqual({p.stem for p in fight_gif.ART.glob("*.png")}, wanted)
        for key in HABITATS:
            with Image.open(fight_gif.ART / f"land_{key}.png") as land:
                self.assertEqual((land.size, land.mode), ((fight_gif.WIDTH, fight_gif.HEIGHT), "P"))
                self.assertLess(land.getextrema()[1], fight_gif.LAND_COLORS)

    def test_every_creature_can_be_drawn(self):
        for entry in ENTRIES:
            with self.subTest(entry["name"]), Image.open(fight_gif.ART / picture_name(entry["name"]).replace(".gif", ".png")) as image:
                poses = json.loads(image.text["poses"])
                self.assertGreater(len(poses["rest"]), 1)
                for pose, most in fight_gif.POSE_FRAMES.items():
                    self.assertTrue(1 <= len(poses[pose]) <= most, pose)
                self.assertTrue(0 < poses["wide"] <= 160 and 0 < poses["tall"] <= 160)
                for group in ("rest", "attack", "death", "hit"):
                    for x, _, _, w, h in poses[group]:
                        self.assertTrue(x + w <= image.width and h <= image.height)
                # Color 0 is the transparent one, and the only one outside the creature.
                self.assertEqual(image.getextrema()[0], 0)
                self.assertLessEqual(image.getextrema()[1], 48)


class TimelineTests(unittest.TestCase):
    """What the GIF shows is what happened in the fight."""

    def test_random_fights(self):
        seen = set()
        for level in range(1, zones.LAST_LEVEL + 1):
            for seed in range(4):
                result, data = script_of(level, seed)
                scene = fight_gif.Scene(data)
                time = scene.time
                with self.subTest(level=level, seed=seed):
                    self.assertEqual(time.moments, sorted(time.moments))
                    self.assertLess(time.moments[-1], time.end)
                    self.assertEqual(len(time.rounds), len(result.rounds))
                    final = [*result.rounds[-1].team_hp, *result.rounds[-1].enemy_hp]
                    self.assertEqual([max(0, hp) for hp in time.hp[-1][1]], [max(0, hp) for hp in final])
                    numbers = [0] * len(scene.actors)
                    for at, n, text, ink in time.labels:
                        if text.lstrip("+").isdigit():
                            numbers[n] += int(text) if ink == "heal" else -int(text)
                    for actor, start, end, change in zip(scene.actors, data["start"], time.hp[-1][1], numbers):
                        standing = actor.fallen(time.length) is None
                        self.assertEqual(standing, end > 0, actor.name)
                        if len(actor.lives) == 1 and start > 0:  # never came back: the numbers say it all
                            self.assertEqual(start + change, max(0, end), actor.name)
                        seen |= {"late"} if start < 0 and actor.lives else {"back"} if len(actor.lives) > 1 else set()
                    for (a, *_), (b, *_) in zip(time.captions, time.captions[1:]):
                        self.assertGreaterEqual(b - a, 9)
                    for _, _, text in time.captions:
                        self.assertTrue(text and text == fight_gif.plain(text), text)
                        text.encode("latin-1")
                    seen |= {"small"} if any(w["small"] for w in data["fighters"]) else set()
        self.assertEqual(seen, {"late", "back", "small"})  # young ones and revivals were among them

    def test_the_team_answers_once_the_enemies_are_done(self):
        for seed in range(5):
            _, data = script_of(49, seed)
            time = fight_gif.Scene(data).time
            for start, following in zip(time.rounds, [*time.rounds[1:], time.end]):
                theirs, ours = ([at for a in time.actors if a.side == side for at, _ in a.attacks if start <= at < following]
                                for side in (1, 0))
                self.assertTrue(theirs or ours)

    def test_plain_text(self):
        for text, wanted in (
            ("☠️ **Shaccad'Yoggoth tombe !**", "Shaccad'Yoggoth tombe !"),
            ("✨ Source sans fond : l'équipe récupère 1 234 PV.", "Source sans fond : l'équipe récupère 1 234 PV."),
            ("<:item_silex_ab12:123456789012345678> Œil de Fetero : X se fige…", "Oeil de Fetero : X se fige..."),
            ("🍇 Cœur : +3 %", "Coeur : +3 %"),
        ):
            self.assertEqual(fight_gif.plain(text), wanted)


class FileTests(unittest.TestCase):
    def test_the_gif_shows_what_was_drawn(self):
        for level, seed in ((1, 0), (42, 1), (49, 0)):
            _, data = script_of(level, seed)
            scene, gif = fight_gif.Scene(data), fight_gif.render(data)
            self.assertLess(len(gif), fight_gif.MAX_BYTES)
            image = Image.open(io.BytesIO(gif))
            size = fight_gif.WIDTH * fight_gif.SCALE, fight_gif.HEIGHT * fight_gif.SCALE
            self.assertEqual((image.size, image.n_frames, image.info["loop"]), (size, scene.time.length, 0))
            for n in (0, 1, scene.time.length // 2, scene.time.length - 1):
                image.seek(n)
                frame = scene.frame(n).resize(size, Image.Resampling.NEAREST)
                drawn = Image.frombytes("P", size, frame.tobytes())
                drawn.putpalette(scene.palette)
                self.assertEqual(image.convert("RGB").tobytes(), drawn.convert("RGB").tobytes(), (level, n))

    def test_nothing_without_art(self):
        result = fought(1)
        for image in (None, "attachment://nobody.gif"):
            result.team[0].image = image
            with self.assertLogs("bot.fight_gif", "WARNING"):
                self.assertIsNone(fight_gif.script(result, "foret"))

    def test_a_light_process(self):
        code = "import sys, bot.fight_gif; print([m for m in ('discord', 'sqlalchemy', 'aiohttp', 'PIL') if m in sys.modules])"
        self.assertEqual(subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip(), "[]")


class ProcessTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_same_as_here_and_one_at_a_time(self):
        scripts = [script_of(level)[1] for level in (1, 2, 3)]
        self.assertEqual(await asyncio.gather(*map(fight_gif.make, scripts)), [fight_gif.render(d) for d in scripts])
        self.assertEqual(fight_gif._waiting, 0)

    async def test_failures_are_logged_and_give_none(self):
        data = script_of(1)[1]
        with self.assertLogs("bot.fight_gif", "WARNING") as logs:
            self.assertIsNone(await fight_gif.make({**data, "land": "nowhere"}))
            with patch.object(fight_gif, "TIMEOUT", 0.01):
                self.assertIsNone(await fight_gif.make(data))
            with patch.object(fight_gif, "MAX_BYTES", 10):
                self.assertIsNone(await fight_gif.make(data))
            with patch.object(asyncio, "create_subprocess_exec", side_effect=OSError("no memory")):
                self.assertIsNone(await fight_gif.make(data))
        self.assertEqual(len(logs.output), 4)
        self.assertEqual(fight_gif._waiting, 0)
        self.assertIsNotNone(await fight_gif.make(data))  # and the next one is made

    async def test_too_many_waiting(self):
        with patch.object(fight_gif, "_waiting", fight_gif.MAX_WAITING):
            self.assertIsNone(await fight_gif.make({}))


class MessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gif = MagicMock(spec=discord.Attachment)
        edit = AsyncMock()
        self.message, edited = SimpleNamespace(edit=edit, attachments=[]), SimpleNamespace(edit=edit, attachments=[self.gif])
        edit.return_value = edited
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=1, display_name="Kim"), send=AsyncMock(return_value=self.message))
        self.outcome = zones.FightOutcome(7, fought(7), first=True)

    async def show(self, made):
        with patch.object(fight_gif, "make", AsyncMock(**made)):
            task = await fights.show_fight(self.ctx, self.outcome)
            self.first = self.ctx.send.await_args.kwargs
            if task:
                await task
        self.assertEqual(fights._animating, set())

    def view(self):
        view = self.message.edit.await_args.kwargs["view"]
        self.addCleanup(view.stop)
        return view

    async def click(self, view, button):
        click = SimpleNamespace(user=SimpleNamespace(id=1), message=view.message, response=SimpleNamespace(edit_message=AsyncMock()))
        await button.callback(click)
        return click.response.edit_message.await_args.kwargs

    async def test_the_gif_stays_above_every_page(self):
        await self.show({"return_value": b"GIF89a"})
        self.assertIn("commence", self.first["embed"].description)
        self.assertNotIn("view", self.first)
        self.message.edit.assert_awaited_once()
        sent, view = self.message.edit.await_args.kwargs, self.view()
        self.assertEqual([f.filename for f in sent["attachments"]], ["combat.gif"])
        self.assertIn("Victoire" if self.outcome.result.won else "Défaite", sent["embed"].description)
        self.assertNotIn("Tour 1", sent["embed"].description)
        for button, title in ((view.next, "Tour 1"), (view.toggle, None), (view.toggle, "Tour 1"), (view.previous, None), (view.previous, "Tour ")):
            shown = await self.click(view, button)
            self.assertEqual(shown["attachments"], [self.gif])
            self.assertIsNone(shown["embed"].thumbnail.url)
            self.assertIn(title or "", shown["embed"].description)
        await view.on_timeout()
        self.assertEqual(self.message.edit.await_args.kwargs["attachments"], [self.gif])

    async def check_the_account_alone(self):
        sent = self.message.edit.await_args.kwargs
        self.assertNotIn("attachments", sent)
        self.assertRegex(sent["embed"].description, "Victoire|Défaite")
        view = self.view()
        self.assertFalse((await self.click(view, view.next)).get("attachments"))

    async def test_the_account_alone_when_it_fails(self):
        for made in ({"return_value": None}, {"side_effect": RuntimeError("bug")}):
            with self.subTest(made):
                if "side_effect" in made:
                    with self.assertLogs("bot.cogs.fights", "ERROR"):
                        await self.show(made)
                else:
                    await self.show(made)
                self.assertIn("Tour 1", self.message.edit.await_args.kwargs["embed"].description)
                await self.check_the_account_alone()

    async def test_the_account_alone_when_discord_refuses_it(self):
        self.message.edit.side_effect = [discord.HTTPException(MagicMock(status=413), "too large"), None]
        with self.assertLogs("bot.cogs.fights", "ERROR"):
            await self.show({"return_value": b"GIF89a"})
        await self.check_the_account_alone()

    async def test_as_before_without_pillow_or_art(self):
        for lacking in ({"available": MagicMock(return_value=False)}, {"script": MagicMock(return_value=None)}):
            with patch.multiple(fight_gif, **lacking):
                await self.show({"side_effect": AssertionError("not asked")})
            self.assertIn("Tour 1", self.first["embed"].description)
            self.addCleanup(self.first["view"].stop)
        self.message.edit.assert_not_awaited()

    async def test_the_pictures_leave_it_alone(self):
        """bot/pictures.py wraps discord.py's builder: the GIF must go through."""
        build = pictures._with_pictures(handle_message_parameters)
        file = discord.File(io.BytesIO(b"GIF89a"), filename="combat.gif")
        with build(embed=discord.Embed(title="x"), attachments=[file]) as params:
            self.assertEqual([f.filename for f in params.files], ["combat.gif"])
        self.gif.to_dict.return_value = {"id": 5}
        with build(embed=discord.Embed(title="x"), attachments=[self.gif]) as params:
            self.assertEqual(params.payload["attachments"], [{"id": 5}])


if __name__ == "__main__":
    unittest.main()
