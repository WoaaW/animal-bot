"""!world: move between the worlds a player has unlocked (bot/worlds.py).

Prefix-only on purpose: a slash command would show up in everyone's command
list, and worlds are a secret. Someone who hasn't unlocked a second world
gets no answer at all, as if the command didn't exist."""

import discord
from discord.ext import commands

from .. import worlds
from ..config import PREFIX
from ..db import SessionLocal
from .portal import notify_unlock
from .world_guide import guide_embed


class Worlds(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="world", aliases=["monde"], hidden=True)
    async def world(self, ctx: commands.Context, number: int | None = None):
        if ctx.guild is None:
            return
        async with SessionLocal() as session:
            newly_unlocked = []
            unlocked = await worlds.unlocked_worlds(session, ctx.guild.id, ctx.author.id, newly_unlocked=newly_unlocked)
            if 2 in newly_unlocked:
                await notify_unlock(ctx.author.send)
            if unlocked < 2:
                return
            current = await worlds.current_world(session, ctx.guild.id, ctx.author.id)
            if number is None:
                lines = [
                    f"{w.emoji} **{w.number}. {w.name}**" + (" · *tu es ici*" if w.number == current else "")
                    for w in worlds.WORLDS
                    if w.number <= unlocked
                ]
                embed = discord.Embed(title="🌀 Tes mondes", description="\n".join(lines), color=discord.Color.dark_purple())
                embed.set_footer(text=f"{PREFIX}world <numéro> pour changer de monde.")
                await ctx.send(embed=embed)
                return
            if not 1 <= number <= unlocked:
                await ctx.send("Ce monde t'est encore inconnu… 🌀")
                return
            if number == current:
                await ctx.send(f"Tu es déjà dans le monde **{worlds.WORLD[number].name}**.")
                return
            first = await worlds.move_to(session, ctx.guild.id, ctx.author.id, number)
        world = worlds.WORLD[number]
        await ctx.send(f"🌀 {ctx.author.mention} passe dans le monde {world.emoji} **{world.name}**…",
                       embed=guide_embed(number) if first else None)


async def setup(bot: commands.Bot):
    await bot.add_cog(Worlds(bot))
