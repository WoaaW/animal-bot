import asyncio
import logging

import discord
from discord.ext import commands

from . import backup, pictures
from .config import DEV_GUILD_ID, DISCORD_TOKEN, PREFIX
from .db import init_db
from .emojis import sync as sync_emojis

intents = discord.Intents.default()
# Prefix commands (!rescue) need to read message text. This is a privileged
# intent: it must also be enabled in the Developer Portal (Bot tab).
intents.message_content = True
# help_command=None: our hybrid /help replaces discord.py's built-in !help.
bot = commands.Bot(command_prefix=PREFIX, intents=intents, help_command=None)


@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    # "!" is common in chat, so unknown "!something" messages are ignored silently.
    if isinstance(error, commands.CommandNotFound):
        return
    if isinstance(error, commands.NotOwner):
        await ctx.send("Cette commande est réservée au propriétaire du bot.")
        return
    if isinstance(error, (commands.BadArgument, commands.BadLiteralArgument)):
        await ctx.send(f"Argument invalide : {error}")
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"Argument manquant : `{error.param.name}`. Voir `{PREFIX}help`.")
        return
    await commands.Bot.on_command_error(bot, ctx, error)  # default: log it


# Discord drops an interaction not answered within 3 s ("Unknown interaction").
# Log how old each one already is when it reaches us: a late arrival points to
# the network, not to our code.
LATE_INTERACTION_SECONDS = 1.5
log = logging.getLogger("bot")


@bot.event
async def on_interaction(interaction: discord.Interaction):
    age = (discord.utils.utcnow() - interaction.created_at).total_seconds()
    if age > LATE_INTERACTION_SECONDS:
        log.warning("Interaction reçue avec %.1f s de retard (type %s)", age, interaction.type.name)


@bot.event
async def setup_hook():
    # In the background: uploading many images takes a while.
    bot.emoji_sync = asyncio.create_task(sync_emojis(bot))
    bot.backups = asyncio.create_task(backup.daily())


@bot.event
async def on_ready():
    print(f"Connecté en tant que {bot.user}")
    try:
        if DEV_GUILD_ID:
            # Test bot: every command on the test server right away.
            guild = discord.Object(id=DEV_GUILD_ID)
            bot.tree.copy_global_to(guild=guild)
            synced = await bot.tree.sync(guild=guild)
            print(f"{len(synced)} commandes slash synchronisées sur le serveur de test {DEV_GUILD_ID}")
        else:
            synced = await bot.tree.sync()
            print(f"{len(synced)} commandes slash synchronisées")
    except Exception as exc:
        print(f"Échec de la synchronisation des commandes slash : {exc}")


async def main():
    logging.basicConfig(level=logging.INFO)
    # Before init_db, so an update's schema changes come after a copy.
    await backup.backup_if_due()
    pictures.install()  # world 2's pictures, kept on disk (bot/pictures.py)
    await init_db()
    async with bot:
        await bot.load_extension("bot.cogs.rolls")
        await bot.load_extension("bot.cogs.economy")
        await bot.load_extension("bot.cogs.totems")
        await bot.load_extension("bot.cogs.species_collections")
        await bot.load_extension("bot.cogs.milestones")
        await bot.load_extension("bot.cogs.dinos")
        # Prestige is shelved: milestones give their badge and bonus directly.
        # Its code stays in bot/cogs/prestige.py, load it here to bring it back.
        await bot.load_extension("bot.cogs.profile")
        await bot.load_extension("bot.cogs.top")
        await bot.load_extension("bot.cogs.wishes")
        await bot.load_extension("bot.cogs.trades")
        await bot.load_extension("bot.cogs.tutorial")
        await bot.load_extension("bot.cogs.settings")
        await bot.load_extension("bot.cogs.image_review")  # temporary: /newimages
        await bot.load_extension("bot.cogs.chat")  # answers when mentioned (Ollama)
        await bot.load_extension("bot.cogs.help")
        await bot.load_extension("bot.cogs.admin")
        await bot.load_extension("bot.cogs.worlds")  # !world, secret (bot/worlds.py)
        await bot.load_extension("bot.cogs.fights")  # !team, !zones, !fight, !items, prefix-only (bot/zones.py)
        await bot.load_extension("bot.cogs.ranks")  # !rank, likewise (bot/ranks.py)
        await bot.load_extension("bot.cogs.camp")  # !camp, world 2 with buttons
        await bot.start(DISCORD_TOKEN)


if __name__ == "__main__":
    asyncio.run(main())
