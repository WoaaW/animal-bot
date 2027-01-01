"""World 1 has animals, world 2 creatures: no text of world 2 says "animal"."""
import ast
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import support  # noqa: F401  first: it sets the environment

from bot import worlds
from bot.cogs.economy import shop_embed
from bot.cogs.rolls import RolledAnimal, multi_roll_embed
from bot.cogs.trades import TradeView
from bot.economy import get_status
from bot.models import Animal

BOT = Path(worlds.__file__).parent
ANIMAL = re.compile(r"\banima(l|ux)\b", re.I)
# Read by world 2's players only.
WORLD_2 = ("abilities", "adventures", "bestiary", "combat", "fight_gif", "item_synergies", "items", "ranks", "teams", "zones",
           "cogs/adventure_pages", "cogs/camp", "cogs/fight_display", "cogs/fights", "cogs/ranks")


def texts(path):
    """Every string of a module but its docstrings; an f-string's fixed parts."""
    tree = ast.parse(path.read_text())
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and isinstance(n.body[0], ast.Expr)}
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


class WordTests(support.DatabaseFileTests):
    def test_world_2_alone(self):
        for name in WORLD_2:
            # "animal" alone is an identifier (a page, an argument).
            found = [(line, t) for line, t in texts(BOT / f"{name}.py") if ANIMAL.search(t) and t != "animal"]
            self.assertEqual(found, [], name)

    async def test_shared_screens(self):
        for scope, world in ((100, 1), (-1, 2)):
            async with self.sessions() as session:
                shop = str(shop_embed(await get_status(session, scope, 1)).to_dict())
            rolled = [RolledAnimal(Animal(id=n, name=f"N{n}", scientific_name=f"N{n}", rarity="common", world=world, taxa="|foret|"),
                                   1, 10) for n in range(2)]
            table = str(multi_roll_embed(rolled, MagicMock(display_name="X")).to_dict())
            view = TradeView(scope, SimpleNamespace(id=1), SimpleNamespace(id=2), [], [])
            trade = view._failure_text(SimpleNamespace(failure="gone", failed_user_id=1))
            for text in (shop, table, trade):
                self.assertEqual((bool(ANIMAL.search(text)), "créature" in text), (world == 1, world == 2), text)

    def test_agreement(self):
        self.assertEqual(worlds.capital(worlds.kind_in(-3).this), "Cette créature")
        self.assertEqual(worlds.capital(worlds.kind_in(123).none), "Aucun animal")


if __name__ == "__main__":
    unittest.main()
