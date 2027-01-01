from collections import Counter
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from sqlalchemy import select

from .. import adventures, worlds, zones
from .portal import notify_unlock
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import (
    APPEAL,
    CURRENCY_WORD,
    add_points,
    bank_reserve,
    currency_in,
    currency_word,
    get_status,
    give_bonus,
    give_special_rolls,
    reset_player,
    roll_appeal,
)
from ..abilities import POWERS
from ..bestiary import ENGRAVABLE
from ..items import ITEMS, format_item, give_item
from ..models import Animal, Rescue
from ..stats import format_stats, has_stats
from .rolls import RARITY_LABEL, _fold, format_appeal, format_number, rarity_initials


class Admin(commands.Cog):
    """Testing/moderation tools, restricted to the bot's owner (the owner of
    the application in the Developer Portal, or its team members)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_check(self, ctx: commands.Context) -> bool:
        # Applies to every command here, slash and prefix alike.
        if not await self.bot.is_owner(ctx.author):
            raise commands.NotOwner()
        return True

    # hidden: left out of /help. default_permissions: Discord only shows the
    # slash command to server admins; the owner check above is what enforces.
    @commands.hybrid_group(name="admin", description="Outils d'administration du bot.", hidden=True)
    @app_commands.default_permissions(administrator=True)
    async def admin(self, ctx: commands.Context):
        await ctx.send(f"Sous-commandes : `give`, `animal`, `item`, `reset`. Voir `{ctx.prefix}admin give`.", ephemeral=True)

    @admin.command(name="give", description=f"Donne des {CURRENCY_WORD}, rolls, claims ou rolls spéciaux à un joueur.")
    @app_commands.describe(
        what="Ce qu'il faut donner",
        amount="La quantité",
        member="Le joueur (toi par défaut)",
    )
    async def give(
        self,
        ctx: commands.Context,
        what: Literal["points", "rolls", "claims", "special"],
        amount: commands.Range[int, 1, 1_000_000],
        member: discord.Member | None = None,
    ):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        # The target's current world (bot/worlds.py).
        gid = await worlds.scope(ctx.guild.id, target.id)
        async with SessionLocal() as session:
            if what == "points":
                await add_points(session, gid, target.id, amount, earned=False)
            elif what == "special":
                await give_special_rolls(session, gid, target.id, amount)
            else:
                await give_bonus(session, gid, target.id, **{what: amount})
            await session.commit()
            status = await get_status(session, gid, target.id)

        await ctx.send(
            f"{target.mention} reçoit **{format_number(amount)}** "
            f"{ {'points': currency_in(gid), 'special': 'rolls spéciaux (jusqu’à midi ou minuit)'}.get(what, what)}. "
            f"Ce joueur a maintenant {format_number(status.points)} {currency_in(gid)}, "
            f"{status.rolls_left} rolls (+{status.bonus_rolls} bonus), "
            f"{status.claims} claims (+{status.bonus_claims} bonus), "
            f"{status.special_rolls_left} rolls spéciaux.",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    # animal isn't keyword-only: a slash command can't put required options
    # after optional ones, so on the prefix side a multi-word name needs
    # quotes: !admin animal "Panda roux" @membre 5
    @admin.command(name="animal", description="Ajoute un animal à la réserve d'un joueur (debug).")
    @app_commands.describe(
        animal="L'animal à donner",
        member="Le joueur (toi par défaut)",
        aura="Son aura en étoiles (tirée au hasard par défaut)",
        copies="Combien d'exemplaires (1 par défaut)",
    )
    async def give_animal(
        self,
        ctx: commands.Context,
        animal: str,
        member: discord.Member | None = None,
        aura: commands.Range[int, 1, len(APPEAL)] = None,
        copies: commands.Range[int, 1, 20] = 1,
    ):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        # The target's current world (bot/worlds.py).
        gid = await worlds.scope(ctx.guild.id, target.id)
        await ctx.defer(ephemeral=True)
        async with SessionLocal() as session:
            animals = await worlds.pool(session, gid)
            needle = _fold(animal)
            found = next((a for a in animals if _fold(a.name) == needle), None)
            if found is None:
                await ctx.send(f"{worlds.capital(worlds.kind_in(gid).none)} ne s'appelle « {animal} ».", ephemeral=True)
                return
            # Like a rescue: a new species may complete a collection, which
            # raises totem income, so bank what was earned at the old rate.
            await bank_reserve(session, gid, target.id)
            given = []
            for _ in range(copies):
                rescue = Rescue(guild_id=gid, user_id=target.id, animal_id=found.id, appeal=aura or roll_appeal())
                session.add(rescue)
                given.append(rescue)
            new_world = await worlds.record_key_acquisition(session, gid, target.id, found.scientific_name)
            await session.commit()
        auras = sorted(Counter(r.appeal for r in given).items(), reverse=True)
        await ctx.send(
            f"{target.mention} reçoit **{found.name}** · {rarity_initials(found)} ({', '.join(f'{format_appeal(appeal)} ×{n}' if n > 1 else format_appeal(appeal) for appeal, n in auras)})."
            + (f"\n{format_stats(rescue, found)}" if has_stats(found.world) and copies == 1 else ""),
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )

        if new_world == 2:
            if ctx.interaction is not None and target.id == ctx.author.id:
                await notify_unlock(ctx.interaction.followup.send, ephemeral=True)
            else:
                await notify_unlock(target.send)

    @give_animal.autocomplete("animal")
    async def give_animal_autocomplete(self, interaction: discord.Interaction, current: str):
        # The animals of the target's world (the member option if already
        # filled, the invoker otherwise), the only ones the command accepts.
        if interaction.guild is None:
            return []
        target = getattr(interaction.namespace, "member", None) or interaction.user
        world = await worlds.player_world(interaction.guild.id, target.id)
        async with SessionLocal() as session:
            names = (
                await session.execute(select(Animal.name).where(worlds.animals_of(world)).order_by(Animal.name))
            ).scalars().all()
        needle = _fold(current)
        # Discord caps autocomplete at 25 choices.
        return [app_commands.Choice(name=n, value=n) for n in names if needle in _fold(n)][:25]

    # Same quoting as /admin animal on the prefix side: !admin item "Coffret de Mimic" @membre
    @admin.command(name="item", description="Donne un item de combat à un joueur (debug).")
    @app_commands.describe(
        item="L'item à donner",
        member="Le joueur (toi par défaut)",
        ability="La capacité du Coffret de Mimic (au hasard par défaut)",
    )
    async def give_item_cmd(
        self, ctx: commands.Context, item: str, member: discord.Member | None = None, ability: str | None = None,
    ):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        # The target's current world (bot/worlds.py); items only exist where there are fights.
        gid = await worlds.scope(ctx.guild.id, target.id)
        needle = _fold(item)
        kind = next((k for k in ITEMS if needle in (_fold(k.label), k.key)), None)
        if kind is None:
            await ctx.send(f"Aucun item ne s'appelle « {item} ».", ephemeral=True)
            return
        engraved = None
        if ability:
            engraved = next((n for n in ENGRAVABLE if _fold(ability) in (_fold(POWERS[n].label), _fold(n))), None)
            if engraved is None:
                await ctx.send(f"Le Coffret de Mimic ne peut pas contenir « {ability} ».", ephemeral=True)
                return
        async with SessionLocal() as session:
            if not has_stats(await worlds.world_of(session, gid)):
                await ctx.send("Ce joueur est dans un monde sans combats.", ephemeral=True)
                return
            given = await give_item(session, gid, target.id, kind=kind.key, ability=engraved)
            await session.commit()
            label = format_item(given, RARITY_LABEL, effect=True)
        await ctx.send(
            f"{target.mention} reçoit {label}", ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    @give_item_cmd.autocomplete("item")
    async def give_item_autocomplete(self, interaction: discord.Interaction, current: str):
        needle = _fold(current)
        return [
            app_commands.Choice(name=f"{k.label} ({RARITY_LABEL[k.rarity]})", value=k.label)
            for k in ITEMS if needle in _fold(k.label)
        ][:25]

    @give_item_cmd.autocomplete("ability")
    async def give_item_ability_autocomplete(self, interaction: discord.Interaction, current: str):
        needle = _fold(current)
        found = [(f"{POWERS[n].label} ({n})", n) for n in ENGRAVABLE]
        return [app_commands.Choice(name=label, value=n) for label, n in found if needle in _fold(label)][:25]

    @admin.command(name="zone", description="Place un joueur devant un combat des zones (debug).")
    @app_commands.describe(level="Le combat à débloquer, comme 3-7", member="Le joueur (toi par défaut)")
    async def set_zone(self, ctx: commands.Context, level: str, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        number = zones.parse_level(level)
        if number is None:
            await ctx.send(f"Les combats vont de 1-1 à {zones.code(zones.LAST_LEVEL)}.", ephemeral=True)
            return
        gid = await worlds.scope(ctx.guild.id, target.id)
        async with SessionLocal() as session:
            if await worlds.world_of(session, gid) != zones.WORLD:
                await ctx.send("Ce joueur est dans un monde sans combats.", ephemeral=True)
                return
            await zones.set_progress(session, gid, target.id, number - 1)
            await session.commit()
        await ctx.send(
            f"Le prochain combat de {target.mention} est le {zones.code(number)} (rejeux et essais du jour remis à zéro).",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    @admin.command(name="adventure", description="Fait revenir tout de suite le groupe en aventure d'un joueur (debug).")
    @app_commands.describe(member="Le joueur (toi par défaut)")
    async def end_adventure(self, ctx: commands.Context, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        gid = await worlds.scope(ctx.guild.id, target.id)
        async with SessionLocal() as session:
            back = await adventures.hurry(session, gid, target.id)
            await session.commit()
        await ctx.send(
            f"Le groupe de {target.mention} est revenu : son événement l'attend dans `{PREFIX}adventure`." if back
            else f"{target.mention} n'a aucun groupe en aventure.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    @admin.command(name="reset", description=f"Remet à zéro les {CURRENCY_WORD}, rolls, claims et améliorations d'un joueur.")
    @app_commands.describe(member="Le joueur (toi par défaut)")
    async def reset(self, ctx: commands.Context, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.", ephemeral=True)
            return
        target = member or ctx.author
        # The target's current world (bot/worlds.py).
        gid = await worlds.scope(ctx.guild.id, target.id)
        async with SessionLocal() as session:
            await reset_player(session, gid, target.id)
            await session.commit()
        await ctx.send(
            f"{currency_word(1 if gid > 0 else 2).capitalize()}, rolls, claims, échanges, prestige et améliorations de {target.mention} "
            "remis à zéro, et totems retirés, aventure annulée (la réserve ne change pas).",
            ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none(),
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(Admin(bot))
