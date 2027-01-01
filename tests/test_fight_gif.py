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
from bot.combat import BACK, FRONT, enemy_fighter, simulate, team_fighter
from bot.models import Rescue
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

    def test_rows_and_mark(self):
        """Both rows stand on their side, the back one shoots, the mark follows its enemy."""
        team = [team_fighter(Rescue(appeal=3), ANIMALS[n], row, items) for n, row, items in (
            ("Noxluff", FRONT, [("encre", None)]), ("Nipwing", BACK, []))]
        foes = [enemy_fighter(ANIMALS["Mobun"], 3, .1, name=f"Mobun {n}", row=FRONT if n < 3 else BACK) for n in range(6)]
        result = simulate(team, foes, random.Random(3))
        scene = fight_gif.Scene(json.loads(json.dumps(fight_gif.script(result, "foret"))))
        time, actors = scene.time, scene.actors
        front, back = ([a for a in actors if a.side and a.front is ahead] for ahead in (True, False))
        self.assertEqual((len(front), len(back)), (3, 3))
        self.assertLess(max(a.x for a in actors if not a.side), min(a.x for a in front))
        self.assertLess(max(a.x for a in front), min(a.x for a in back))
        self.assertTrue(all(0 < a.x < fight_gif.WIDTH and 0 < a.y < fight_gif.HEIGHT for a in actors))
        shooters = {actors[source] for _, source, _ in time.shots}
        self.assertTrue(shooters & set(back))
        self.assertFalse(any(a.front for a in shooters))
        marks = [e for r in result.rounds for e in r.events if e.kind == "mark"]
        self.assertEqual([actors[n].name for _, n in time.marks], [e.target.name for e in marks])
        at, number = time.marks[0]
        self.assertEqual((time.marked(at - 1), time.marked(at)), (None, number))
        fell = actors[number].lives[-1][1]
        if fell is not None:
            self.assertNotEqual(time.marked(fell), number)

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
            scene, movie = fight_gif.Scene(data), fight_gif.render(data)
            self.assertLess(len(movie.gif), fight_gif.MAX_BYTES)
            image = Image.open(io.BytesIO(movie.gif))
            size = fight_gif.WIDTH * fight_gif.SCALE, fight_gif.HEIGHT * fight_gif.SCALE
            self.assertEqual((image.size, image.n_frames), (size, scene.time.length))
            self.assertNotIn("loop", image.info)  # played once
            for n in (0, 1, scene.time.length // 2, scene.time.length - 1):
                image.seek(n)
                frame = scene.frame(n).resize(size, Image.Resampling.NEAREST)
                drawn = Image.frombytes("P", size, frame.tobytes())
                drawn.putpalette(scene.palette)
                self.assertEqual(image.convert("RGB").tobytes(), drawn.convert("RGB").tobytes(), (level, n))
            # The last one is the image left in its place, and comes when said.
            self.assertEqual(Image.open(io.BytesIO(movie.end)).convert("RGB").tobytes(), image.convert("RGB").tobytes())
            waits = []
            for n in range(image.n_frames - 1):
                image.seek(n)
                waits.append(image.info["duration"])
            self.assertAlmostEqual(sum(waits) / 1000, movie.seconds)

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


class Message:
    """A message that remembers what it showed."""

    def __init__(self):
        self.attachments, self.shown, self.failing = [], [], {}

    async def edit(self, **sent):
        number = len(self.shown)
        self.shown.append(sent)
        if number in self.failing:
            raise self.failing[number]
        self.attachments = [MagicMock(spec=discord.Attachment, filename=f.filename) for f in sent.get("attachments", [])]
        return self


REFUSED = discord.HTTPException(MagicMock(status=413), "too large")
MOVIE = fight_gif.Movie(b"GIF89a", b"PNG", 0)


@patch.object(fights, "LOADING_SECONDS", 0)
class MessageTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.gif = MagicMock(spec=discord.Attachment)
        self.message = Message()
        self.ctx = SimpleNamespace(author=SimpleNamespace(id=1, display_name="Kim"), send=AsyncMock(return_value=self.message))
        self.outcome = zones.FightOutcome(7, fought(7), first=True)

    async def show(self, made):
        """Everything a fight shows, once it's over; its view."""
        with patch.object(fight_gif, "make", AsyncMock(**made)):
            task = await fights.show_fight(self.ctx, self.outcome)
            if task:
                await task
        self.assertEqual(fights._playing, set())
        sent = self.ctx.send.await_args.kwargs
        view = sent.get("view") or self.message.shown[-1]["view"]
        self.addCleanup(view.stop)
        return view

    async def click(self, view, button):
        """What a click changes in the message."""
        edit = AsyncMock()
        click = SimpleNamespace(
            user=SimpleNamespace(id=1), message=view.message, followup=SimpleNamespace(send=AsyncMock()),
            response=SimpleNamespace(edit_message=edit, defer=AsyncMock()))
        await button.callback(click)
        self.clicked = click
        return edit.await_args.kwargs if edit.await_args else None

    def names(self, sent):
        return [f.filename for f in sent["attachments"]]

    def labels(self, view):
        return [b.label or str(b.emoji) for b in view.children]

    def assert_secret(self, embed):
        """Nothing tells how the fight ends."""
        text = str(embed.to_dict())
        self.assertNotRegex(text, "Victoire|Défaite|Tour |🎁|🏆|💀")
        self.assertEqual(embed.color, fights.ZONE_COLOR)

    async def test_the_result_waits_for_the_end_of_the_gif(self):
        movie = fight_gif.Movie(b"GIF89a", b"PNG", 0.3)
        with patch.object(fight_gif, "make", AsyncMock(return_value=movie)):
            task = await fights.show_fight(self.ctx, self.outcome)
            self.assert_secret(self.ctx.send.await_args.kwargs["embed"])
            await asyncio.sleep(0.1)
            (playing,) = self.message.shown
            self.assert_secret(playing["embed"])
            self.assertEqual(self.names(playing), ["combat.gif"])
            self.assertEqual(self.labels(playing["view"]), ["Voir le résultat"])
            self.assertFalse(task.done())
            await task
        _, ended = self.message.shown
        self.addCleanup(ended["view"].stop)
        self.assertRegex(ended["embed"].description, "Victoire|Défaite")
        self.assertEqual(self.names(ended), ["combat.png"])  # its last image stays
        self.assertEqual(self.labels(ended["view"]), ["◀️", "▶️", "Récap global", "Revoir"])

    async def test_it_can_be_skipped(self):
        with patch.object(fight_gif, "make", AsyncMock(return_value=fight_gif.Movie(b"GIF89a", b"PNG", 60))):
            task = await fights.show_fight(self.ctx, self.outcome)
            await asyncio.sleep(0.01)
            view = self.message.shown[0]["view"]
            self.addCleanup(view.stop)
            self.assertIsNone(await self.click(view, view.next))  # an old button does nothing
            self.assertEqual(len(self.message.shown), 1)
            await self.click(view, view.skip)
            self.clicked.response.defer.assert_awaited_once()
            await asyncio.wait_for(task, 1)
        self.assertEqual(self.names(self.message.shown[-1]), ["combat.png"])

    async def test_the_last_image_stays_above_every_page(self):
        view = await self.show({"return_value": MOVIE})
        for button, said in ((view.next, "Tour 1"), (view.toggle, None), (view.toggle, "Tour 1"), (view.previous, None), (view.previous, "Tour ")):
            shown = await self.click(view, button)
            self.assertEqual(shown["attachments"], self.message.attachments)
            self.assertEqual(self.names(shown), ["combat.png"])
            self.assertIsNone(shown["embed"].thumbnail.url)
            self.assertIn(said or "", shown["embed"].description)
        await view.on_timeout()
        self.assertEqual(self.names(self.message.shown[-1]), ["combat.png"])

    async def test_it_plays_again(self):
        view = await self.show({"return_value": MOVIE})
        await self.click(view, view.next)
        page, before = view.embed, len(self.message.shown)
        for _ in range(2):  # as often as wanted
            with patch.object(fight_gif, "make", AsyncMock(return_value=MOVIE)) as make:
                shown = await self.click(view, view.replay)
                self.assert_secret(shown["embed"])
                self.assertEqual(self.names(shown), ["combat.png"])  # until the GIF is there
                self.assertIsNone(await self.click(view, view.replay))  # a double click
                self.assertIsNone(await self.click(view, view.toggle))
                await asyncio.gather(*fights._playing)
                make.assert_awaited_once()
        shown = self.message.shown[before:]
        self.assertEqual([self.names(s) for s in shown], [["combat.gif"], ["combat.png"]] * 2)
        self.assertIs(shown[-1]["embed"], page)  # where they were
        self.assertEqual(len(view.pages), len(self.outcome.result.rounds) + 1)
        self.assertIn("Revoir", self.labels(view))

    async def test_skipped_before_it_plays_again(self):
        view = await self.show({"return_value": MOVIE})
        ready = asyncio.Event()

        async def slow(_):
            await ready.wait()
            return MOVIE

        with patch.object(fight_gif, "make", slow):
            await self.click(view, view.replay)
            await asyncio.sleep(0)
            await self.click(view, view.skip)
            ready.set()
            await asyncio.gather(*fights._playing)
        self.assertEqual([self.names(s) for s in self.message.shown], [["combat.gif"], ["combat.png"], ["combat.png"]])
        self.assertIn("Revoir", self.labels(view))

    async def test_when_it_cannot_play_again(self):
        view = await self.show({"return_value": MOVIE})
        with patch.object(fight_gif, "make", AsyncMock(return_value=None)):
            await self.click(view, view.replay)
            await asyncio.gather(*fights._playing)
        self.clicked.followup.send.assert_awaited_once()
        last = self.message.shown[-1]
        self.assertEqual(self.names(last), ["combat.png"])
        self.assertRegex(last["embed"].description, "Victoire|Défaite")
        self.assertIn("Revoir", self.labels(view))

    async def check_the_account_alone(self, view):
        sent = self.message.shown[-1]
        self.assertFalse(sent.get("attachments"))
        self.assertRegex(sent["embed"].description, "Victoire|Défaite")
        self.assertIn("Récap global", self.labels(view))
        self.assertFalse((await self.click(view, view.next)).get("attachments"))

    async def test_the_account_alone_when_it_fails(self):
        view = await self.show({"return_value": None})
        self.assertIn("Tour 1", self.message.shown[-1]["embed"].description)
        self.assertNotIn("Revoir", self.labels(view))
        await self.check_the_account_alone(view)
        with self.assertLogs("bot.cogs.fights", "ERROR"):
            view = await self.show({"side_effect": RuntimeError("bug")})
        self.assertIn("Tour 1", self.message.shown[-1]["embed"].description)
        await self.check_the_account_alone(view)

    async def test_the_end_is_told_when_discord_refuses_an_image(self):
        for number in (0, 1):  # the GIF, its last image
            self.message = self.ctx.send.return_value = Message()
            self.message.failing[number] = REFUSED
            with self.assertLogs("bot.cogs.fights", "ERROR"):
                view = await self.show({"return_value": MOVIE})
            last = self.message.shown[-1]
            self.assertRegex(last["embed"].description, "Victoire|Défaite")
            self.assertIn("Récap global", self.labels(view))
            if number:  # the GIF that was there stays
                self.assertEqual(self.names(last), ["combat.gif"])

    async def test_as_before_without_pillow_or_art(self):
        for lacking in ({"available": MagicMock(return_value=False)}, {"script": MagicMock(return_value=None)}):
            with patch.multiple(fight_gif, **lacking):
                await self.show({"side_effect": AssertionError("not asked")})
            self.assertIn("Tour 1", self.ctx.send.await_args.kwargs["embed"].description)
        self.assertEqual(self.message.shown, [])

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
