"""The test bot's settings must never act on the live one (bot/config.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import support  # noqa: F401  first: it sets the environment

from bot import config, raids

ROOT = Path(__file__).parent.parent
TEST_BOT = {"DEV_GUILD_ID": "123"}


class ReadTests(unittest.TestCase):
    def test_ignored_without_a_test_server(self):
        for more in ({}, {"DEV_GUILD_ID": ""}):
            repeat, rarity, warnings = config.read_test_settings(
                {"RAID_REPEAT": "1", "RAID_BOSS_RARITY": "mythic", **more})
            self.assertEqual((repeat, rarity), (False, None))
            self.assertEqual(len(warnings), 2)

    def test_work_on_the_test_bot(self):
        self.assertEqual(
            config.read_test_settings({"RAID_REPEAT": "1", "RAID_BOSS_RARITY": "mythic", **TEST_BOT}),
            (True, "mythic", []))

    def test_nothing_to_say_when_unset(self):
        for env in ({}, TEST_BOT, {"RAID_REPEAT": "0", "RAID_BOSS_RARITY": ""}):
            self.assertEqual(config.read_test_settings(env), (False, None, []))

    def test_typos(self):
        repeat, rarity, warnings = config.read_test_settings(
            {"RAID_REPEAT": "yes", "RAID_BOSS_RARITY": "mythik", **TEST_BOT})
        self.assertEqual((repeat, rarity, len(warnings)), (False, None, 2))

    def test_the_rarities_are_the_raids(self):
        self.assertEqual(config.RAID_RARITIES, raids.DAY_RARITY)


class StartTests(unittest.TestCase):
    """The real module, loaded from a settings file in a fresh process."""

    def load(self, content, code="from bot import config, raids; print(raids.RAID_REPEAT, raids.RAID_BOSS_RARITY)"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "settings")
            if content is not None:
                path.write_text("DISCORD_TOKEN=x\n" + content)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("RAID_", "DEV_", "DISCORD_", "DATABASE_"))}
            return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**env, "ENV_FILE": str(path)},
                                  capture_output=True, text=True)

    def test_from_a_file(self):
        cheats = "RAID_REPEAT=1\nRAID_BOSS_RARITY=mythic\n"
        self.assertEqual(self.load(cheats).stdout.strip(), "False None")
        self.assertEqual(self.load(cheats + "DEV_GUILD_ID=123\n").stdout.strip(), "True mythic")

    def test_a_missing_file_stops_everything(self):
        result = self.load(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("introuvable", result.stderr)


if __name__ == "__main__":
    unittest.main()
