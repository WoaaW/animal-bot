"""The settings file (bot/config.py)."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent


class StartTests(unittest.TestCase):
    """The real module, loaded from a settings file in a fresh process."""

    def load(self, content, code="from bot import config; print(config.FIGHT_ANIMATION, config.DEV_GUILD_ID)"):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "settings")
            if content is not None:
                path.write_text("DISCORD_TOKEN=x\n" + content)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("FIGHT_", "DEV_", "DISCORD_", "DATABASE_"))}
            return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**env, "ENV_FILE": str(path)},
                                  capture_output=True, text=True)

    def test_from_a_file(self):
        self.assertEqual(self.load("").stdout.strip(), "a None")
        self.assertEqual(self.load("FIGHT_ANIMATION=t\nDEV_GUILD_ID=123\n").stdout.strip(), "t 123")

    def test_a_missing_file_stops_everything(self):
        result = self.load(None)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("introuvable", result.stderr)


if __name__ == "__main__":
    unittest.main()
