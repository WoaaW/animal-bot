"""The arena (bot/combat.py), in worlds past the first: !equipe, !arene,
!combat.

Prefix-only and silent in the first world, like !monde: a slash command
would show up in everyone's list, and worlds are a secret."""

import asyncio
import math
from datetime import datetime, timedelta

import discord
from discord.ext import commands
from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from .. import worlds
from ..combat import (
    BACK, COOLDOWN_HOURS, FRONT, LEVELS, MAX_BACK, ROW_LABEL, TRAIT, FightResult, Fighter, boss_fighter,
    simulate, team_fighter, trait_levels,
)
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import get_status, roll_appeal
from ..models import Animal, ArenaProgress, Rescue
from ..stats import format_stats, give_stats, has_stats, power, profile_of
from .rolls import RARITY_COLOR, RARITY_LABEL, RARITY_ODDS, _fold, format_appeal, format_number

FRAME_SECONDS = 1.5   # between two rounds of the animation
FAST_FRAME_SECONDS = 1.0  # for long fights
LONG_FIGHT = 12       # rounds
SHOWN_LINES = 6       # action lines shown per frame
BAR_CELLS = 10
NAME_CHARS = 16
TANKS = {"armored", "colossus"}  # profiles placed in front by default
ROW_WORDS = {"avant": FRONT, "front": FRONT, "arriere": BACK, "back": BACK}


def _bar(hp: int, max_hp: int) -> str:
    filled = math.ceil(BAR_CELLS * hp / max_hp) if hp > 0 else 0
    return "▰" * filled + "▱" * (BAR_CELLS - filled)


def _short(name: str) -> str:
    return name if len(name) <= NAME_CHARS else name[: NAME_CHARS - 1] + "."


def _fighter_line(f: Fighter, hp: int) -> str:
    if hp <= 0:
        return f"{f.emoji} {_short(f.name)} · ☠️ KO"
    return f"{f.emoji} {_short(f.name)} `{_bar(hp, f.max_hp)}` {format_number(hp)}/{format_number(f.max_hp)}"


def _traits_line(levels: dict[str, int]) -> str:
    if not levels:
        return "Aucun trait actif"
    return " · ".join(
        f"{TRAIT[k].emoji} {TRAIT[k].label}" + (" ×2" if n == 2 else "") for k, n in levels.items()
    )


def _fight_embed(result: FightResult, level: int, image: str | None, team_hp: list[int], boss_hp: int,
                 lines: list[str], title: str, color: discord.Color) -> discord.Embed:
    boss = result.boss
    rows = [_fighter_line(boss, boss_hp), "──────────────"]
    for row in (FRONT, BACK):
        members = [(f, hp) for f, hp in zip(result.team, team_hp) if f.row == row]
        if members:
            rows.append(f"__{ROW_LABEL[row]}__")
            rows += [_fighter_line(f, hp) for f, hp in members]
    if lines:
        rows += ["──────────────"] + lines[-SHOWN_LINES:]
    embed = discord.Embed(title=title, description="\n".join(rows), color=color)
    embed.set_footer(text=f"Traits : {_traits_line(result.traits)}")
    if image:
        embed.set_thumbnail(url=image)
    return embed


class SkipView(discord.ui.View):
    """The ⏩ button jumping to the end of the animation (the fight's owner only)."""

    def __init__(self, owner_id: int):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.skipped = asyncio.Event()

    @discord.ui.button(label="Passer", emoji="⏩", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Ce n'est pas ton combat.", ephemeral=True)
            return
        await interaction.response.defer()
        self.skipped.set()


class Arena(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _scope(self, session, ctx: commands.Context) -> int | None:
        """The invoker's scope if their world has fights, else None (and the
        command stays silent)."""
        if ctx.guild is None:
            return None
        gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
        return gid if has_stats(await worlds.world_of(session, gid)) else None

    async def _team(self, session, gid: int, user_id: int) -> list[tuple[Rescue, Animal]]:
        rows = (
            await session.execute(
                select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
                .where(Rescue.guild_id == gid, Rescue.user_id == user_id, Rescue.team > 0)
            )
        ).all()
        return sorted(rows, key=lambda ra: (ra[0].team, -power(*ra)))

    # ------------------------------------------------------------ !equipe

    @commands.group(name="equipe", aliases=["équipe", "team"], invoke_without_command=True, hidden=True)
    async def equipe(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            team = await self._team(session, gid, ctx.author.id)
            size = (await get_status(session, gid, ctx.author.id)).max_reserve
        await ctx.send(embed=self._team_embed(ctx.author, team, size))

    def _team_embed(self, member: discord.abc.User, team: list[tuple[Rescue, Animal]], size: int) -> discord.Embed:
        lines = []
        for row in (FRONT, BACK):
            members = [(r, a) for r, a in team if r.team == row]
            lines.append(f"__{ROW_LABEL[row]}__" + (f" (max {MAX_BACK})" if row == BACK else ""))
            if not members:
                lines.append("*personne*")
            for r, a in members:
                trait = TRAIT.get(a.trait)
                lines.append(
                    f"{profile_of(a).emoji} **{a.name}** {format_appeal(r.appeal)} · 💪 {power(r, a)}"
                    + (f" · {trait.emoji} {trait.label}" if trait else "")
                    + f"\n  {format_stats(r)}"
                )
        levels = trait_levels(list({a.name: a.trait for _, a in team}.values()))
        traits = "\n".join(
            f"{TRAIT[k].emoji} **{TRAIT[k].label}**{' ×2' if n == 2 else ''} : {TRAIT[k].description}"
            + (" (doublé)" if n == 2 else "")
            for k, n in levels.items()
        ) or "*Aucun : deux animaux d'espèces différentes partageant un trait l'activent (trois le doublent).*"
        embed = discord.Embed(
            title=f"⚔️ Équipe de {member.display_name} · {len(team)}/{size}",
            description="\n".join(lines), color=discord.Color.dark_red(),
        )
        embed.add_field(name="Traits actifs", value=traits, inline=False)
        embed.add_field(
            name="Placement",
            value="L'adversaire frappe l'avant d'abord, l'arrière seulement quand l'avant est tombé. "
                  "Tant que l'avant tient, l'arrière frappe 25 % plus fort.",
            inline=False,
        )
        embed.set_footer(
            text=f"{PREFIX}equipe ajouter <animal> [avant|arrière] · {PREFIX}equipe retirer <animal> · "
                 f"{PREFIX}equipe vider · places = places de totems"
        )
        return embed

    @equipe.command(name="ajouter", aliases=["add", "placer"])
    async def equipe_add(self, ctx: commands.Context, *, animal: str):
        words = animal.split()
        row = ROW_WORDS.get(_fold(words[-1])) if len(words) > 1 else None
        name = " ".join(words[:-1]) if row else animal
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            copies = (
                await session.execute(
                    select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
                    .where(Rescue.guild_id == gid, Rescue.user_id == ctx.author.id)
                )
            ).all()
            copies = [(r, a) for r, a in copies if _fold(a.name) == _fold(name)]
            if not copies:
                await ctx.send(f"Tu n'as pas de **{name}** dans ta réserve.")
                return
            team = await self._team(session, gid, ctx.author.id)
            size = (await get_status(session, gid, ctx.author.id)).max_reserve
            free = sorted((ra for ra in copies if ra[0].team == 0), key=lambda ra: power(*ra), reverse=True)
            if free:
                rescue, found = free[0]
                if len(team) >= size:
                    await ctx.send(
                        f"Ton équipe est complète ({size} place{'s' if size > 1 else ''}, autant que de places de totems). "
                        f"Retire d'abord un animal avec `{PREFIX}equipe retirer`."
                    )
                    return
            else:
                # Every copy is already in the team: move the strongest.
                rescue, found = max(copies, key=lambda ra: power(*ra))
                if row is None or rescue.team == row:
                    await ctx.send(f"**{found.name}** est déjà dans ton équipe ({ROW_LABEL[rescue.team].lower()}).")
                    return
            back = sum(1 for r, _ in team if r.team == BACK and r.id != rescue.id)
            if row is None:
                row = FRONT if profile_of(found).key in TANKS or back >= MAX_BACK else BACK
            if row == BACK and back >= MAX_BACK:
                await ctx.send(f"L'arrière est plein ({MAX_BACK} au plus) : place-le à l'avant.")
                return
            moved = rescue.team != 0
            rescue.team = row
            await session.commit()
            team = await self._team(session, gid, ctx.author.id)
        verb = "passe" if moved else "rejoint l'équipe"
        await ctx.send(
            f"**{found.name}** {format_appeal(rescue.appeal)} {verb} à l'{ROW_LABEL[row].lower()}.",
            embed=self._team_embed(ctx.author, team, size),
        )

    @equipe.command(name="retirer", aliases=["remove"])
    async def equipe_remove(self, ctx: commands.Context, *, animal: str):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            team = await self._team(session, gid, ctx.author.id)
            matches = [(r, a) for r, a in team if _fold(a.name) == _fold(animal)]
            if not matches:
                await ctx.send(f"Pas de **{animal}** dans ton équipe.")
                return
            rescue, found = min(matches, key=lambda ra: power(*ra))
            rescue.team = 0
            await session.commit()
            team = await self._team(session, gid, ctx.author.id)
            size = (await get_status(session, gid, ctx.author.id)).max_reserve
        await ctx.send(f"**{found.name}** quitte l'équipe.", embed=self._team_embed(ctx.author, team, size))

    @equipe.command(name="vider", aliases=["clear"])
    async def equipe_clear(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            await session.execute(
                update(Rescue).where(Rescue.guild_id == gid, Rescue.user_id == ctx.author.id, Rescue.team > 0)
                .values(team=0)
            )
            await session.commit()
        await ctx.send("Ton équipe est vide.")

    # ------------------------------------------------------------ !arene

    @commands.command(name="arene", aliases=["arène", "arena"], hidden=True)
    async def arene(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            world = await worlds.world_of(session, gid)
            bosses = (
                await session.execute(select(Animal).where(worlds.animals_of(world), Animal.boss))
            ).scalars().all()
            progress = {
                p.animal_id: p
                for p in (
                    await session.execute(
                        select(ArenaProgress).where(
                            ArenaProgress.guild_id == gid, ArenaProgress.user_id == ctx.author.id
                        )
                    )
                ).scalars()
            }
            team_size = await session.scalar(
                select(func.count()).select_from(Rescue)
                .where(Rescue.guild_id == gid, Rescue.user_id == ctx.author.id, Rescue.team > 0)
            )
        now = datetime.utcnow()
        embed = discord.Embed(
            title="🏟️ L'arène",
            description=(
                "Bats les six auras d'un adversaire, une par combat, pour gagner un exemplaire de l'animal. "
                + (f"Un combat par adversaire toutes les {COOLDOWN_HOURS:g} h, gagné ou perdu.\n" if COOLDOWN_HOURS else "Sans temps de repos (test).\n")
                + f"Ton équipe : {team_size} {'animaux' if team_size > 1 else 'animal'} · `{PREFIX}equipe`"
            ),
            color=discord.Color.dark_red(),
        )
        order = list(RARITY_ODDS)
        for rarity in order:
            group = sorted((b for b in bosses if b.rarity == rarity), key=lambda b: b.name)
            if not group:
                continue
            lines = []
            for boss in group:
                p = progress.get(boss.id)
                beaten = p.beaten if p else 0
                ready_at = p.last_fight + timedelta(hours=COOLDOWN_HOURS) if p and p.last_fight else None
                state = (
                    f"⏳ <t:{int((ready_at - datetime(1970, 1, 1)).total_seconds())}:R>"
                    if ready_at and ready_at > now else "✅ prêt"
                )
                won = f" · 🏆×{p.copies_won}" if p and p.copies_won else ""
                lines.append(
                    f"{profile_of(boss).emoji} **{boss.name}** · {format_appeal(beaten + 1)} ({beaten}/{LEVELS}) · {state}{won}"
                )
            embed.add_field(name=RARITY_LABEL[rarity], value="\n".join(lines), inline=False)
        embed.set_footer(text=f"{PREFIX}combat <adversaire>")
        await ctx.send(embed=embed)

    # ------------------------------------------------------------ !combat

    @commands.command(name="combat", aliases=["fight"], hidden=True)
    async def combat(self, ctx: commands.Context, *, adversaire: str):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            world = await worlds.world_of(session, gid)
            bosses = (
                await session.execute(select(Animal).where(worlds.animals_of(world), Animal.boss))
            ).scalars().all()
            needle = _fold(adversaire)
            found = next((b for b in bosses if _fold(b.name) == needle), None)
            if found is None:
                starts = [b for b in bosses if _fold(b.name).startswith(needle)]
                found = starts[0] if len(starts) == 1 else None
            if found is None:
                await ctx.send(f"Aucun adversaire de ce nom dans l'arène. `{PREFIX}arene` pour la liste.")
                return
            team = await self._team(session, gid, ctx.author.id)
            status = await get_status(session, gid, ctx.author.id)
            team = team[: status.max_reserve]
            if not team:
                await ctx.send(f"Ton équipe est vide : `{PREFIX}equipe ajouter <animal>`.")
                return

            # The cooldown, taken atomically before the fight is played.
            now = datetime.utcnow()
            key = (ArenaProgress.guild_id == gid, ArenaProgress.user_id == ctx.author.id,
                   ArenaProgress.animal_id == found.id)
            await session.execute(
                insert(ArenaProgress).values(guild_id=gid, user_id=ctx.author.id, animal_id=found.id)
                .on_conflict_do_nothing()
            )
            beaten = (
                await session.execute(
                    update(ArenaProgress)
                    .where(*key, or_(ArenaProgress.last_fight.is_(None),
                                     ArenaProgress.last_fight <= now - timedelta(hours=COOLDOWN_HOURS)))
                    .values(last_fight=now)
                    .returning(ArenaProgress.beaten)
                )
            ).scalar_one_or_none()
            if beaten is None:
                name = found.name  # the rollback expires it
                await session.rollback()
                last = await session.scalar(select(ArenaProgress.last_fight).where(*key))
                ready = int((last + timedelta(hours=COOLDOWN_HOURS) - datetime(1970, 1, 1)).total_seconds())
                await ctx.send(f"**{name}** se repose encore. Prochain combat <t:{ready}:R>.")
                return

            level = beaten + 1
            result = simulate([team_fighter(r, a, r.team) for r, a in team], boss_fighter(found, level))
            prize = None
            if result.won:
                if level == LEVELS:
                    prize = Rescue(guild_id=gid, user_id=ctx.author.id, animal_id=found.id,
                                   appeal=roll_appeal(status.appeal_level))
                    give_stats(prize, found)
                    session.add(prize)
                    values = {"beaten": 0, "copies_won": ArenaProgress.copies_won + 1}
                else:
                    values = {"beaten": level}
                await session.execute(update(ArenaProgress).where(*key).values(**values))
            await session.commit()
            image = found.image_url
            rarity = found.rarity
        await self._animate(ctx, result, level, image, rarity, prize)

    async def _animate(self, ctx: commands.Context, result: FightResult, level: int, image: str | None,
                       rarity: str, prize: Rescue | None) -> None:
        title = f"⚔️ {ctx.author.display_name} contre {result.boss.name} {format_appeal(level)}"
        color = RARITY_COLOR.get(rarity, discord.Color.dark_red())
        start_hp = [f.max_hp for f in result.team]
        view = SkipView(ctx.author.id)
        message = await ctx.send(
            embed=_fight_embed(result, level, image, start_hp, result.boss.max_hp, ["Le combat commence !"], title, color),
            view=view,
        )
        delay = FAST_FRAME_SECONDS if len(result.rounds) > LONG_FIGHT else FRAME_SECONDS
        for rnd in result.rounds:
            try:
                await asyncio.wait_for(view.skipped.wait(), timeout=delay)
                break
            except asyncio.TimeoutError:
                pass
            header = "**Attaque éclair**" if rnd.number == 0 else f"**Tour {rnd.number}**"
            try:
                await message.edit(embed=_fight_embed(
                    result, level, image, rnd.team_hp, rnd.boss_hp, [header] + rnd.lines, title, color
                ))
            except discord.HTTPException:
                break
        view.stop()
        last = result.rounds[-1] if result.rounds else None
        team_hp = last.team_hp if last else start_hp
        boss_hp = last.boss_hp if last else result.boss.max_hp
        if result.won:
            outcome = [f"🏆 **Victoire !** {result.boss.name} {format_appeal(level)} est battu."]
            if prize:
                outcome.append(
                    f"Tu as vaincu ses six auras : **{result.boss.name}** {format_appeal(prize.appeal)} "
                    f"rejoint ta réserve !\n{format_stats(prize)}"
                )
            else:
                wait = f", dans {COOLDOWN_HOURS:g} h" if COOLDOWN_HOURS else ""
                outcome.append(f"Prochain niveau : {format_appeal(level + 1)}{wait}.")
            color = discord.Color.gold()
        else:
            ready = int((datetime.utcnow() + timedelta(hours=COOLDOWN_HOURS) - datetime(1970, 1, 1)).total_seconds())
            reason = "Le temps est écoulé" if result.boss.alive and any(f.alive for f in result.team) else "Ton équipe est tombée"
            outcome = [f"💀 **Défaite…** {reason}. " + (f"Revanche <t:{ready}:R>." if COOLDOWN_HOURS else "Revanche quand tu veux.")]
            color = discord.Color.dark_grey()
        final = _fight_embed(result, level, image, team_hp, boss_hp, outcome, title, color)
        try:
            await message.edit(embed=final, view=None)
        except discord.HTTPException:
            await ctx.send(embed=final)


async def setup(bot: commands.Bot):
    await bot.add_cog(Arena(bot))
