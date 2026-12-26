"""The tactical arena consumes actual fight events, never another simulation."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import support  # noqa: F401
import discord

from bot.cogs.fight_display import (
    Scene, STYLES, TACTICAL_LINES, _tactical_action, _tactical_entries,
    _tactical_names, find_style, tactical_frames, tactical_replay_pages,
)
from bot.cogs.fights import TacticalReplayView
from bot.combat import BACK, FRONT, Event, FightResult, Round, simulate
from test_combat import Dice, boss, fighter


def scene_for(result, hp):
    return Scene("Combat", discord.Color.red(), "Aucun", result.initial_team_hp, [hp], "Début")


def field_text(embed, prefix):
    return next(f.value for f in embed.fields if f.name.startswith(prefix))


class TacticalTests(unittest.TestCase):
    def test_arrow_directions_and_rows(self):
        result = simulate([fighter("A"), fighter("B", row=BACK)], boss(hp=500), Dice(), max_rounds=1)
        frames = tactical_frames(result, scene_for(result, 500))
        self.assertEqual(len(frames), 2)
        actions = field_text(frames[1], "⚔️ ÉCHANGES")
        self.assertIn("Boss → A", actions)
        self.assertIn("A → Boss", actions)
        self.assertIn("B → Boss", actions)
        self.assertIn("A", field_text(frames[1], "🛡️"))
        self.assertIn("B", field_text(frames[1], "🏹 RANGÉE"))
        self.assertIn("PV à la fin", frames[1].description)
        self.assertIsNone(frames[1].image.url)

    def test_arena_zones_stay_in_order_even_with_empty_rows(self):
        for row in (FRONT, BACK):
            result = simulate([fighter("A", row=row)], boss(hp=500), Dice(), max_rounds=1)
            scene = scene_for(result, 500)
            frames = tactical_frames(result, scene)
            frames += tactical_replay_pages(result, scene)
            frames.append(STYLES["t"].final(result, scene, result.rounds[-1].team_hp,
                                            result.rounds[-1].enemy_hp, ["Butin"], discord.Color.red()))
            for frame in frames:
                boss_field, front, back = frame.fields[:3]
                self.assertTrue(boss_field.name.startswith("🦴 ADVERSAIRE"))
                self.assertTrue(front.name.startswith("🛡️ RANGÉE"))
                self.assertTrue(back.name.startswith("🏹 RANGÉE"))
                for field in (boss_field, front, back):
                    self.assertFalse(field.inline)
                    self.assertIn("━━━━━━━━━━", field.name)
                self.assertEqual((back if row == FRONT else front).value, "*Aucun combattant*")

    def test_duplicate_names_and_critical_annotation(self):
        a, b, enemy = fighter("A"), fighter("A"), boss()
        result = FightResult(False, 0, [a, b], [enemy], {})
        names = _tactical_names(result)
        event = Event("crit", "🎯 A attaque Boss : -80 (🩸 +5)", b, enemy, 80)
        line = _tactical_action(event, names)
        self.assertIn("A #2 → Boss", line)
        self.assertIn("80 dégâts", line)
        self.assertIn("critique", line)
        self.assertIn("🩸 +5", line)

    def test_replay_preserves_all_visible_actions(self):
        a, enemy = fighter("A"), boss()
        actions = [Event("attack", f"💥 A attaque Boss : -{n}", a, enemy, n)
                   for n in range(1, 21)]
        rnd = Round("**Tour 1**", actions, [900], [790], [1000])
        result = FightResult(False, 210, [a], [enemy], {}, [rnd], [1000])
        scene = scene_for(result, 1000)
        frames = tactical_frames(result, scene)
        self.assertEqual(len(frames), 2)
        self.assertIn("supplémentaire", frames[1].description)
        pages = tactical_replay_pages(result, scene)
        lines = [line for p in pages for line in field_text(p, "⚔️ ÉCHANGES").splitlines()]
        self.assertEqual(lines, [line for _, line in _tactical_entries(result, rnd)])
        self.assertTrue(all(len(p) <= 6000 and len(p.fields) <= 25 for p in pages))
        self.assertTrue(all(len(f.value) <= 1024 for p in pages for f in p.fields))
        self.assertTrue(all(len(field_text(p, "⚔️ ÉCHANGES").splitlines()) <= TACTICAL_LINES for p in pages))

    def test_historical_caps_and_zero_pool(self):
        a, enemy = fighter("A", hp=1200), boss(hp=100)
        rnd = Round("**Tour 1**", [], [900], [0], [1000])
        result = FightResult(True, 0, [a], [enemy], {}, [rnd], [1000])
        frames = tactical_frames(result, scene_for(result, 100))
        self.assertIn("1 000/1 000", field_text(frames[0], "🛡️").replace("\u202f", " ").replace("\xa0", " "))
        self.assertIn("900/1 000", field_text(frames[1], "🛡️").replace("\u202f", " ").replace("\xa0", " "))
        self.assertIn("0 PV", field_text(frames[1], "🦴"))

    def test_previously_silent_item_effects_are_logged(self):
        result = simulate([fighter("A", items=("orbe_sang", "baies"))], boss(), Dice(), max_rounds=1)
        lines = result.rounds[0].lines
        self.assertTrue(any("Orbe de sang" in line for line in lines))
        self.assertTrue(any("baies soignent" in line for line in lines))

    def test_style_aliases(self):
        self.assertIs(find_style("tactique"), STYLES["t"])
        self.assertIs(find_style("arène"), STYLES["t"])
        self.assertIs(find_style("plateau"), STYLES["b"])


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_replay_and_return_without_sending_new_message(self):
        result = simulate([fighter("A")], boss(), Dice(), max_rounds=2)
        final = discord.Embed(title="Résultat")
        view = TacticalReplayView(1, result, scene_for(result, 1000), final)
        interaction = SimpleNamespace(response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
                                      edit_original_response=AsyncMock(), user=SimpleNamespace(id=1))
        try:
            self.assertIsNone(view.pages)
            await view._show(interaction, "replay")
            self.assertEqual(view.index, 0)
            await view._show(interaction, 1)
            self.assertEqual(view.index, 1)
            await view._show(interaction, "equipment")
            self.assertEqual(view.index, -2)
            self.assertIn("Contribution des équipements", interaction.edit_original_response.await_args.kwargs["embed"].title)
            self.assertFalse(view.finish.disabled)
            await view._show(interaction, "result")
            self.assertIs(interaction.edit_original_response.await_args.kwargs["embed"], final)
            interaction.user.id = 2
            self.assertFalse(await view.interaction_check(interaction))
        finally:
            view.stop()
