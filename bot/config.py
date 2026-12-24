import os
from collections.abc import Mapping

from dotenv import load_dotenv

# ENV_FILE picks another settings file, e.g. ENV_FILE=.env.test for the test
# bot (its own token and database). Variables already set in the shell win.
ENV_FILE = os.environ.get("ENV_FILE")
if ENV_FILE and not os.path.isfile(ENV_FILE):
    # Going on would use the default settings, and so bot.db, not the test database.
    raise SystemExit(f"ENV_FILE={ENV_FILE} : fichier introuvable")
load_dotenv(ENV_FILE or ".env")

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
PREFIX = os.environ.get("COMMAND_PREFIX", "!")
# A test server's ID: slash commands are synced to it alone, instantly,
# instead of globally (which can take an hour). Meant for the test bot.
DEV_GUILD_ID = int(os.environ["DEV_GUILD_ID"]) if os.environ.get("DEV_GUILD_ID") else None
# Local model answering when the bot is mentioned (bot/cogs/chat.py).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:0.5b")


def read_test_settings(env: Mapping[str, str]) -> tuple[bool, str | None, list[str]]:
    """(RAID_REPEAT, RAID_BOSS_RARITY, warnings) from the environment. They
    break the game's rules (and changing the rarity erases today's raid), so
    they only work on a test bot, one with a DEV_GUILD_ID: left in the live
    bot's settings by mistake, they're ignored."""
    warnings = []
    repeat, rarity = env.get("RAID_REPEAT", ""), env.get("RAID_BOSS_RARITY", "")
    if not env.get("DEV_GUILD_ID"):
        for name, value in (("RAID_REPEAT", repeat), ("RAID_BOSS_RARITY", rarity)):
            if value not in ("", "0"):
                warnings.append(f"{name}={value} ignoré : réglage de test, sans effet sans DEV_GUILD_ID")
        return False, None, warnings
    if repeat not in ("", "0", "1"):
        warnings.append(f"RAID_REPEAT={repeat} ignoré : 1 ou 0 attendu")
    if rarity and rarity not in RAID_RARITIES:
        # No boss would ever match it: the day's would be erased and redrawn at every look.
        warnings.append(f"RAID_BOSS_RARITY={rarity} ignoré : une de {', '.join(RAID_RARITIES)} attendue")
        rarity = ""
    return repeat == "1", rarity or None, warnings


# The raid bosses' rarities (bot/raids.py's DAY_RARITY, which imports this module).
RAID_RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "mythic", "dinosaur")
# Test bot only. RAID_REPEAT=1 lets a player attack the raid boss more than
# once a day (bot/raids.py), to try raids in a row. RAID_BOSS_RARITY is the
# boss's rarity every day instead of the weekday's, e.g. "mythic"; changing
# it replaces today's boss. CONFIG_WARNINGS is logged when the bot starts.
RAID_REPEAT, RAID_BOSS_RARITY, CONFIG_WARNINGS = read_test_settings(os.environ)
# The raid fights' default animation (bot/cogs/raid_display.py): a classic,
# b board, d highlights, f journal, t tactical arena; `!raid attack <style>` picks another.
RAID_ANIMATION = os.environ.get("RAID_ANIMATION") or "a"
