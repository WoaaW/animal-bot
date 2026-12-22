import os

from dotenv import load_dotenv

# ENV_FILE picks another settings file, e.g. ENV_FILE=.env.test for the test
# bot (its own token and database). Variables already set in the shell win.
load_dotenv(os.environ.get("ENV_FILE", ".env"))

DISCORD_TOKEN = os.environ["DISCORD_TOKEN"]
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///bot.db")
PREFIX = os.environ.get("COMMAND_PREFIX", "!")
# A test server's ID: slash commands are synced to it alone, instantly,
# instead of globally (which can take an hour). Meant for the test bot.
DEV_GUILD_ID = int(os.environ["DEV_GUILD_ID"]) if os.environ.get("DEV_GUILD_ID") else None
# Local model answering when the bot is mentioned (bot/cogs/chat.py).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:0.5b")
# Test bot only: lets a player attack the raid boss more than once a day
# (bot/raids.py), to try raids in a row.
RAID_REPEAT = os.environ.get("RAID_REPEAT") == "1"
# Test bot only: the raid boss's rarity every day instead of the weekday's
# (bot/raids.py), e.g. "mythic"; changing it replaces today's boss.
RAID_BOSS_RARITY = os.environ.get("RAID_BOSS_RARITY") or None
# The raid fights' default animation (bot/cogs/raid_display.py): a classic,
# b board, d highlights, f journal; `!raid attaquer <style>` picks another.
RAID_ANIMATION = os.environ.get("RAID_ANIMATION") or "a"
