"""A fight's account (bot/cogs/fight_display.py) and its buttons: built from
what the engine logged, never another simulation."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import support  # noqa: F401  first: it sets the environment
import discord

from bot.cogs.fight_display import (
    FIELD_CHARS, LOG_CHARS, Scene, action_line, fighter_names, round_pages, summary_embed,
)
from bot.cogs.fights import FightView
from bot.combat import BACK, Event, FightResult, Round, simulate
from test_combat import Dice, boss, fighter


def scene(**more):
    return Scene("Combat", discord.Color.red(), result=["Gagné", "Butin", "Suite"], **more)


def value(embed, prefix):
    return next(f.value for f in embed.fields if f.name.startswith(prefix))


def flat(text):
    return text.replace("\u202f", " ").replace("\xa0", " ")


class RoundTests(unittest.TestCase):
    def test_one_page_per_round_with_every_action(self):
        result = simulate([fighter("A"), fighter("B", row=BACK)], [boss(hp=60), boss(hp=500)], Dice(), 4)
        pages = round_pages(result, scene())
        self.assertEqual(len(pages), len(result.rounds))
        names = fighter_names(result)
        for page, rnd in zip(pages, result.rounds):
            position = -1
            for event in rnd.events:  # in order
                if event.text:
                    position = page.description.index(action_line(event, names), position + 1)
            self.assertIn(rnd.header.strip("*"), page.description)
        self.assertIn("**A → Boss #1** : 50 dégâts", pages[0].description)
        self.assertIn("**Boss #2 → A**", pages[0].description)
        self.assertEqual([f.name for f in pages[0].fields], ["⚔️ Adversaires", "🛡️ Avant", "🏹 Arrière"])
        self.assertIn("☠️ KO", value(pages[0], "⚔️"))

    def test_the_enemies_rows(self):
        """Named only when there are two."""
        result = simulate([fighter("A")], [boss(row=BACK), fighter("F"), fighter("G")], Dice(), 2)
        for shown in (value(round_pages(result, scene())[0], "⚔️"), value(summary_embed(result, scene()), "⚔️")):
            places = [shown.index(text) for text in ("🛡️ Avant", "**F**", "**G**", "🏹 Arrière", "**Boss**")]
            self.assertEqual(places, sorted(places))
        result = simulate([fighter("A")], [fighter("F"), fighter("G")], Dice(), 2)
        self.assertNotIn("Avant", value(round_pages(result, scene())[0], "⚔️"))

    def test_the_result_stays_in_sight(self):
        result = simulate([fighter()], boss(), Dice(), 2)
        for page in round_pages(result, scene(headline=2)):
            self.assertTrue(page.description.startswith("Gagné\nButin\n"))
            self.assertNotIn("Suite", page.description)
        self.assertIn("Gagné\nButin\nSuite", summary_embed(result, scene()).description)

    def test_a_long_round_takes_several_pages(self):
        a, enemy = fighter("A"), boss()
        events = [Event("attack", f"💥 A attaque Boss : -{n} (" + "x" * 80 + ")", a, enemy, n) for n in range(1, 61)]
        result = FightResult(False, 1830, [a], [enemy], [Round("**Tour 1**", events, [900], [790], [1000])], [1000])
        pages = round_pages(result, scene())
        self.assertGreater(len(pages), 1)
        self.assertIn(f"Tour 1 (1/{len(pages)})", pages[0].description)
        whole = "\n".join(p.description for p in pages)
        self.assertEqual([whole.count(f": {n} dégâts") for n in range(1, 61)], [1] * 60)
        self.assertTrue(all(len(p.description) <= LOG_CHARS + 200 for p in pages))

    def test_annotations_are_kept(self):
        a, enemy = fighter("A"), boss()
        names = fighter_names(FightResult(False, 0, [a], [enemy]))
        line = action_line(Event("crit", "🎯 A riposte sur Boss : -80 (🩸 +5)", a, enemy, 80), names)
        self.assertEqual(line, "🎯 **A → Boss** : 80 dégâts · critique · riposte (🩸 +5)")
        self.assertEqual(action_line(Event("ko", "", enemy, a), names), "")

    def test_hit_points_of_the_round(self):
        a, enemy = fighter("A", hp=1200), boss(hp=100)
        result = FightResult(True, 0, [a], [enemy], [Round("**Tour 1**", [], [900], [0], [1000])], [1000])
        [page] = round_pages(result, scene())
        self.assertIn("900/1 000", flat(value(page, "🛡️")))  # the maximum at that moment
        self.assertIn("Aucune action", page.description)


class SummaryTests(unittest.TestCase):
    def test_the_figures_add_up(self):
        team = [fighter("A", items=("dard", "baies")), fighter("B", row=BACK, hp=200)]
        result = simulate(team, [boss(hp=120), boss(hp=10**6)], Dice(), 6)
        embed = summary_embed(result, scene())
        events = [e for r in result.rounds for e in r.events]
        venom = sum(e.amount for e in events if e.kind == "effect")
        hits = {f.name: sum(e.amount for e in events if e.kind in ("attack", "crit") and e.actor is f) for f in result.team}
        self.assertEqual(result.damage, venom + sum(hits.values()))
        mine = flat(value(embed, "🐾"))
        for name in "AB":
            self.assertIn(f"⚔️ {hits[name]:,}".replace(",", " "), mine)
        self.assertIn(f"Venin, brûlures et autres effets d'équipe · ⚔️ {venom}", mine)
        self.assertIn(f"{result.damage} dégâts infligés", flat(embed.description))
        self.assertIn("Dard d'Hornette", value(embed, "🎒"))
        self.assertIn("☠️ KO (Tour ", value(embed, "⚔️"))

    def test_abilities(self):
        """What they did, a young of Moltenbrood's before and after it comes."""
        result = simulate([fighter("Blightmane", abilities=("Blightmane",))],
                          [fighter("Moltenbrood", 10**6, abilities=("Moltenbrood",), boss=True)], Dice(), 3)
        pages = round_pages(result, scene(note="-# 👑 Couvée"))
        self.assertEqual([f.name for f in pages[0].fields], ["👑 Boss", "🛡️ Avant"])
        self.assertNotIn("Petit", str(pages[0].to_dict()))
        self.assertIn("Petit de Moltenbrood", value(pages[2], "⚔️ Adversaires"))
        self.assertTrue(all("-# 👑 Couvée" in p.description for p in pages))
        told = value(summary_embed(result, scene()), "✨")
        self.assertIn("**Blightmane · Nuage toxique** : ", told)
        self.assertIn("dégâts directs", told)

    def test_without_items(self):
        embed = summary_embed(simulate([fighter()], boss(), Dice(), 1), scene())
        self.assertFalse([f for f in embed.fields if f.name.startswith("🎒")])
        self.assertTrue(all(len(f.value) <= FIELD_CHARS for f in embed.fields))


class ViewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.pages = [discord.Embed(title=str(n)) for n in range(3)]
        self.summary = discord.Embed(title="Récap")

    async def press(self, view, button):
        click = SimpleNamespace(user=SimpleNamespace(id=1), message=SimpleNamespace(attachments=[]), response=SimpleNamespace(edit_message=AsyncMock()))
        await button.callback(click)
        return click.response.edit_message.await_args.kwargs["embed"].title

    async def test_pages_and_summary(self):
        view = FightView(1, self.pages, self.summary)
        self.addCleanup(view.stop)
        self.assertEqual(view.embed.title, "0")
        self.assertEqual([await self.press(view, b) for b in (view.next, view.next, view.next, view.previous)],
                         ["1", "2", "0", "2"])
        self.assertEqual(await self.press(view, view.toggle), "Récap")
        self.assertEqual((view.next.disabled, view.toggle.label), (True, "Tour par tour"))
        self.assertEqual(await self.press(view, view.toggle), "2")  # where they were
        self.assertEqual((view.next.disabled, view.toggle.label), (False, "Récap global"))

    async def test_only_for_the_player(self):
        view = FightView(1, self.pages, self.summary)
        self.addCleanup(view.stop)
        other = SimpleNamespace(user=SimpleNamespace(id=2), response=SimpleNamespace(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(other))

    async def test_the_summary_is_left_at_the_end(self):
        view = FightView(1, self.pages, self.summary)
        self.addCleanup(view.stop)
        view.message = SimpleNamespace(edit=AsyncMock(), attachments=[])
        await view.on_timeout()
        view.message.edit.assert_awaited_once_with(embed=self.summary, view=None)
        view.message.edit.side_effect = discord.NotFound(MagicMock(status=404), "deleted")
        await view.on_timeout()


if __name__ == "__main__":
    unittest.main()
