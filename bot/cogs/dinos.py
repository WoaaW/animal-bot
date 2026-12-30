"""/dinos, /hunt and /refresh: the dinosaurs and the perks they unlock
(bot/dinosaurs.py). The fossil shop lives in /shop (cogs/economy.py)."""

from datetime import datetime, timezone

import discord
from discord import app_commands
from discord.ext import commands

from .. import dinosaurs, worlds
from ..db import SessionLocal
from ..economy import get_status, refresh_rolls, seconds_until_day_reset, set_hunt
from ..models import Animal
from .economy import pity_line
from .rolls import MENU_COLOR, RARITY_UNLOCK_LEVEL, ZODIAC_COLOR, _fold, dino_pity, format_wait, label_of


def dinos_embed(
    active: list[Animal], waking: dict[str, datetime], pool: list[Animal], member: discord.abc.User
) -> discord.Embed:
    """Each group with the member's dinosaurs and the perks they've unlocked.
    `active`: the dinosaurs giving their perks; `waking`: those received by
    trade, with when they start (dinosaurs.waking_dinos)."""
    owned = {a.scientific_name for a in active}
    names = {a.scientific_name: a.name for a in pool}
    bonus = dinosaurs.dino_bonus(active)
    embed = discord.Embed(
        title=f"Dinosaures de {member.display_name}",
        description=(
            f"Les dinosaures sont plus rares que les mythiques : ils apparaissent dans les rolls à partir du "
            f"niveau {RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER]} de chance. Chaque famille donne un bonus "
            "selon le nombre de ses espèces que tu possèdes."
        ),
        color=MENU_COLOR,
    )
    for group in dinosaurs.DINO_GROUPS:
        count = bonus.count(group)
        species_line = " · ".join(_species_mark(s, owned, waking, names) for s in group.species)
        perks = "\n".join(
            f"{'✅' if count > i else '🔒'} **{i + 1}/{len(group.species)}** : {perk}"
            for i, perk in enumerate(group.perks)
        )
        embed.add_field(
            name=f"{group.badge} {group.label} · {count}/{len(group.species)}",
            value=f"{species_line}\n{perks}",
            inline=False,
        )
    if bonus.trex:
        trex = f"{dinosaurs.TREX_BADGE} Le **{names.get(dinosaurs.TREX, 'Tyrannosaure')}** est dans ta réserve !"
    elif bonus.all_nine:
        trex = "Les neuf sont réunis : le roi des dinosaures peut maintenant apparaître dans tes rolls…"
    else:
        trex = "Réunis les neuf dinosaures pour que le dixième puisse apparaître…"
    embed.add_field(name=f"{dinosaurs.TREX_BADGE} Le dixième", value=trex, inline=False)
    if waking:
        hours = int(dinosaurs.DINO_TRADE_DELAY.total_seconds() // 3600)
        embed.set_footer(text=f"⏳ Un dinosaure reçu par échange donne ses bonus {hours} h après l'échange.")
    return embed


def zodiac_embed(
    active: list[Animal], waking: dict[str, datetime], pool: list[Animal], member: discord.abc.User
) -> discord.Embed:
    """/dinos in world 2: the twelve signs by element, whose perks aren't
    decided yet, and the thirteenth."""
    owned = {a.scientific_name for a in active}
    names = {name: f"{badge} {name}" for name, badge in dinosaurs.SIGN_BADGES.items()}
    bonus = dinosaurs.dino_bonus(active)
    embed = discord.Embed(
        title=f"🌌 Zodiaque de {member.display_name} · {bonus.zodiac}/{len(dinosaurs.ZODIAC)}",
        description=(
            f"Les signes sont plus rares que les mythiques : ils apparaissent dans les rolls à partir du "
            f"niveau {RARITY_UNLOCK_LEVEL[dinosaurs.DINO_TIER]} de chance."
        ),
        color=ZODIAC_COLOR,
    )
    for group in dinosaurs.ZODIAC_GROUPS:
        count = sum(s in owned for s in group.species)
        embed.add_field(
            name=f"{group.badge} {group.label} · {count}/{len(group.species)}",
            value="\n".join(_species_mark(s, owned, waking, names) for s in group.species),
        )
    last = dinosaurs.OPHIUCHUS
    if last in owned or last in waking:
        text = _species_mark(last, owned, waking, names)
    elif bonus.all_signs:
        text = "Les douze sont réunis : le treizième peut maintenant apparaître dans tes rolls…"
    else:
        text = "Réunis les douze signes pour que le treizième puisse apparaître…"
    embed.add_field(name=f"{dinosaurs.SIGN_BADGES[last]} Le treizième", value=text, inline=False)
    if waking:
        hours = int(dinosaurs.DINO_TRADE_DELAY.total_seconds() // 3600)
        embed.set_footer(text=f"⏳ Un signe reçu par échange compte {hours} h après l'échange.")
    return embed


def _species_mark(name: str, owned: set[str], waking: dict[str, datetime], names: dict[str, str]) -> str:
    if name in owned:
        return f"✅ {names.get(name, name)}"
    if name in waking:
        ready = int(waking[name].replace(tzinfo=timezone.utc).timestamp())
        return f"⏳ {names.get(name, name)} (<t:{ready}:R>)"
    return f"▫️ {names.get(name, name)}"


class Dinos(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="dinos", description="Tes dinosaures et les bonus qu'ils te donnent.")
    @app_commands.describe(member="Le joueur dont voir les dinosaures (toi par défaut)")
    async def dinos(self, ctx: commands.Context, member: discord.Member | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()
        target = member or ctx.author
        async with SessionLocal() as session:
            active = await dinosaurs.active_dinos(session, gid, target.id)
            waking = await dinosaurs.waking_dinos(session, gid, target.id)
            world = await worlds.world_of(session, gid)
            pool = [a for a in await worlds.pool(session, gid) if a.rarity == dinosaurs.DINO_TIER]
            status = await get_status(session, gid, target.id)
            pity = await dino_pity(session, gid, target.id)
        embed = (dinos_embed if world == 1 else zodiac_embed)(active, waking, pool, target)
        footer = pity_line(status, pity).strip()
        if status.fossils or status.fossil_roll_level or status.dinos.fossils:
            words = dinosaurs.WORDS[world]
            footer += f"\n{words.dig} {words.fragments.capitalize()} : {status.fossils}/{dinosaurs.FOSSILS_PER_DINO}"
        if footer.strip():
            embed.add_field(name="Pour le prochain", value=footer.strip(), inline=False)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="hunt", description="Choisis l'animal que tu chasses (2 Théropodes).")
    @app_commands.describe(animal="L'animal à chasser (vide : voir ta proie actuelle)")
    async def hunt(self, ctx: commands.Context, *, animal: str | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()
        async with SessionLocal() as session:
            status = await get_status(session, gid, ctx.author.id)
            if not status.dinos.hunt:
                await ctx.send(
                    "La chasse se débloque avec **2 Théropodes** 🦖 (voir `/dinos`). "
                    f"L'animal chassé sort alors ×{dinosaurs.HUNT_WEIGHT} plus souvent dans sa rareté."
                )
                return
            pool = await worlds.pool(session, gid)
            if animal is None:
                current = next((a for a in pool if a.id == status.hunt_animal_id), None)
                if current is None:
                    await ctx.send("Tu ne chasses rien pour l'instant. Choisis une proie avec `/hunt <animal>`.")
                else:
                    await ctx.send(
                        f"🎯 Tu chasses **{current.name}** ({label_of(current)}) : il sort "
                        f"×{dinosaurs.HUNT_WEIGHT} plus souvent quand tu tires un animal de sa rareté."
                    )
                return
            needle = _fold(animal)
            found = next((a for a in pool if _fold(a.name) == needle), None)
            if found is None:
                await ctx.send(f"Aucun animal ne s'appelle « {animal} ».")
                return
            await set_hunt(session, gid, ctx.author.id, found.id)
            await session.commit()
        await ctx.send(
            f"🎯 Tu chasses maintenant **{found.name}** ({label_of(found)}) : il sortira "
            f"×{dinosaurs.HUNT_WEIGHT} plus souvent quand tu tires un animal de sa rareté, jusqu'à ce que tu changes de proie."
        )

    @hunt.autocomplete("animal")
    async def hunt_autocomplete(self, interaction: discord.Interaction, current: str):
        async with SessionLocal() as session:
            gid = await worlds.player_scope(session, interaction.guild.id, interaction.user.id) if interaction.guild else None
            names = sorted(a.name for a in await worlds.pool(session, gid))
        needle = _fold(current)
        return [app_commands.Choice(name=n, value=n) for n in names if needle in _fold(n)][:25]

    @commands.hybrid_command(
        name="refresh", description="Recharge tes rolls, tes claims et tes rolls spéciaux, une fois par jour (2 Cuirassés)."
    )
    async def refresh(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()
        async with SessionLocal() as session:
            status = await refresh_rolls(session, gid, ctx.author.id)
            await session.commit()
            if status is None:
                current = await get_status(session, gid, ctx.author.id)
        if status is not None:
            message = (
                f"🛡️ Recharge complète ! Rolls **{status.rolls_left}/{status.max_rolls}** · "
                f"claims **{status.claims}/{status.max_claims}**"
            )
            if status.special_roll:
                message += f" · rolls spéciaux **{status.special_rolls_left}/{max(status.special_roll, status.special_rolls_left)}**"
            await ctx.send(message + " !")
        elif not current.dinos.refresh:
            await ctx.send("Le refresh se débloque avec **2 Cuirassés** 🛡️ (voir `/dinos`).")
        elif current.refresh_ready:
            await ctx.send(
                f"Tes rolls (**{current.rolls_left}/{current.max_rolls}**) et tes claims "
                f"(**{current.claims}/{current.max_claims}**) sont déjà pleins : "
                "garde ton refresh pour quand tu les auras utilisés !"
            )
        else:
            await ctx.send(
                f"Tu as déjà utilisé ton refresh aujourd'hui ! Il revient dans "
                f"{format_wait(seconds_until_day_reset())}."
            )


async def setup(bot: commands.Bot):
    await bot.add_cog(Dinos(bot))
