import os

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
# The fights' default animation (bot/cogs/fight_display.py): a classic,
# b board, d highlights, f journal, t tactical arena; `!fight <style>` picks another.
FIGHT_ANIMATION = os.environ.get("FIGHT_ANIMATION") or "a"
