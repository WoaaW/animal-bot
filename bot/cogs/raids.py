"""Raids and teams (bot/raids.py, bot/combat.py, bot/items.py), in worlds
past the first: !equipe, !raid, !items.

Prefix-only and silent in the first world, like !monde: a slash command
would show up in everyone's list, and worlds are a secret."""

import asyncio
import math

import discord
from discord.ext import commands
from sqlalchemy import select, update

from .. import raids, worlds
from ..combat import (
    BACK, FRONT, MAX_BACK, RAID_ROUNDS, ROW_LABEL, TRAIT, FightResult, Fighter, team_slots, team_traits,
    working_items,
)
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import CURRENCY_NAME, get_status
from ..items import ITEM, ITEMS_BY_RARITY, ITEMS_PER_ANIMAL, equip, equipped_on, format_item, items_of, unequip
from ..models import Animal, Item, Rescue
from ..stats import format_stats, has_stats, power, profile_of
from .rolls import RARITY_COLOR, RARITY_LABEL, _fold, format_appeal, format_number

FRAME_SECONDS = 1.5   # between two rounds of the animation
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


def _strength(value: float) -> str:
    """" ×2", " ×1,5"…: how strong an active trait is (nothing at 1)."""
    return "" if value == 1 else f" ×{value:g}".replace(".", ",")


def _traits_line(levels: dict[str, float]) -> str:
    if not levels:
        return "Aucun trait actif"
    return " · ".join(f"{TRAIT[k].emoji} {TRAIT[k].label}{_strength(n)}" for k, n in levels.items())


def _chance(pct: float) -> str:
    """"45 %", "2,7 %", "0,35 %"."""
    decimals = 0 if pct >= 10 else 1 if pct >= 1 else 2
    return f"{pct:.{decimals}f} %".replace(".", ",")


def _odds_line(odds: dict[str, float]) -> str:
    return " · ".join(f"{RARITY_LABEL[r]} {_chance(p)}" for r, p in odds.items())


def _members(team, held: dict[int, list[Item]]) -> list[tuple[str, tuple, tuple]]:
    """team_traits' input: species, traits and item kinds of each member."""
    result = []
    for r, a in team:
        items = held.get(r.id, [])
        traits = (a.trait, *(i.trait for i in items if i.kind == "os_grave" and i.trait))
        result.append((a.name, traits, tuple(i.kind for i in items)))
    return result


def _fitting(team, held: dict[int, list[Item]], size: int):
    """The members that fit in `size` places, in order (a giant takes two)."""
    kept, used = [], 0
    for r, a in team:
        need = team_slots([tuple(i.kind for i in held.get(r.id, []))])
        if used + need <= size:
            kept.append((r, a))
            used += need
    return kept


def _fight_embed(result: FightResult, image: str | None, team_hp: list[int], boss_hp: int,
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
            await interaction.response.send_message("Ce n'est pas ton attaque.", ephemeral=True)
            return
        await interaction.response.defer()
        self.skipped.set()


class Raids(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _scope(self, session, ctx: commands.Context) -> int | None:
        """The invoker's scope if their world has raids, else None (and the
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
            held = await equipped_on(session, [r.id for r, _ in team])
        await ctx.send(embed=self._team_embed(ctx.author, team, size, held))

    def _team_embed(self, member: discord.abc.User, team: list[tuple[Rescue, Animal]], size: int,
                    held: dict[int, list[Item]]) -> discord.Embed:
        lines = []
        kinds = [tuple(i.kind for i in held.get(r.id, [])) for r, _ in team]
        used = team_slots(kinds)
        working = working_items(kinds)
        idle_mythics = sum(len(k) - len(w) for k, w in zip(kinds, working))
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
                    + "".join(f"\n  {format_item(i, RARITY_LABEL)}" for i in held.get(r.id, []))
                )
        levels = team_traits(_members(team, held))
        traits = "\n".join(
            f"{TRAIT[k].emoji} **{TRAIT[k].label}**{_strength(n)} : {TRAIT[k].description}"
            for k, n in levels.items()
        ) or "*Aucun : deux animaux d'espèces différentes partageant un trait l'activent (trois le doublent).*"
        embed = discord.Embed(
            title=f"⚔️ Équipe de {member.display_name} · {used}/{size} places",
            description="\n".join(lines), color=discord.Color.dark_red(),
        )
        embed.add_field(name="Traits actifs", value=traits, inline=False)
        warnings = []
        if idle_mythics:
            warnings.append("Un seul item mythique fonctionne par équipe : le premier (avant d'abord).")
        if used > size:
            warnings.append("L'équipe dépasse ses places : les derniers animaux ne combattront pas.")
        if warnings:
            embed.add_field(name="⚠️ Attention", value="\n".join(warnings), inline=False)
        embed.add_field(
            name="Placement",
            value="Le boss frappe l'avant d'abord, l'arrière seulement quand l'avant est tombé. "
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
                held = await equipped_on(session, [r.id for r, _ in team] + [rescue.id])
                kinds = [tuple(i.kind for i in held.get(r.id, [])) for r, _ in (*team, (rescue, found))]
                if team_slots(kinds) > size:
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
            held = await equipped_on(session, [r.id for r, _ in team])
        verb = "passe" if moved else "rejoint l'équipe"
        await ctx.send(
            f"**{found.name}** {format_appeal(rescue.appeal)} {verb} à l'{ROW_LABEL[row].lower()}.",
            embed=self._team_embed(ctx.author, team, size, held),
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
            held = await equipped_on(session, [r.id for r, _ in team])
        await ctx.send(f"**{found.name}** quitte l'équipe.", embed=self._team_embed(ctx.author, team, size, held))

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

    # ------------------------------------------------------------ !raid

    @commands.group(name="raid", invoke_without_command=True, hidden=True)
    async def raid(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            today = await raids.todays_raid(session, gid)
            if today is None:
                return
            boss, animal = today
            attacks = await raids.attacks_of(session, boss.id)
        left = max(0, boss.max_hp - boss.damage)
        state = (
            f"☠️ **Vaincu !** Chaque participant a reçu un item bonus et "
            f"{format_number(raids.kill_berries(animal.rarity))} {CURRENCY_NAME}, "
            "et ceux qui l'attaquent encore aujourd'hui les reçoivent aussi."
            if boss.killed_at else
            f"`{_bar(left, boss.max_hp)}` {format_number(left)}/{format_number(boss.max_hp)} PV"
        )
        lines = [
            f"{profile_of(animal).emoji} *{animal.scientific_name}* — **{RARITY_LABEL[animal.rarity]}**",
            state,
            "",
            "Chaque joueur l'attaque **une fois par jour** avec son équipe "
            f"(`{PREFIX}equipe`), {RAID_ROUNDS} tours au plus. Chaque attaque rapporte des {CURRENCY_NAME} "
            f"et un item ; s'il tombe avant minuit, **tous les participants** reçoivent un item de plus "
            f"et {format_number(raids.kill_berries(animal.rarity))} {CURRENCY_NAME}.",
            f"Nouveau boss <t:{raids.next_reset()}:R>.",
        ]
        share = raids.RAID_HP_PER_PLAYER[animal.rarity]
        embed = discord.Embed(
            title=f"🦴 Boss du jour : {animal.name}", url=animal.wiki_url, description="\n".join(lines),
            color=RARITY_COLOR.get(animal.rarity, discord.Color.dark_red()),
        )
        if attacks:
            embed.add_field(
                name=f"Participants ({len(attacks)})",
                value="\n".join(f"<@{a.user_id}> · {format_number(a.damage)} dégâts" for a in attacks[:20])
                + (f"\n… et {len(attacks) - 20} autres" if len(attacks) > 20 else ""),
                inline=False,
            )
        embed.add_field(
            name="🎁 Butin",
            value=f"**{format_number(raids.raid_berries(animal.rarity))}** {CURRENCY_NAME} · "
                  f"{_odds_line(raids.drop_odds(animal.rarity))}\n"
                  f"Si tu fais **ta part** : {format_number(share)} dégâts. En dessous, moins de "
                  f"{CURRENCY_NAME} (au moins {format_number(raids.raid_berries(animal.rarity, 0))}) "
                  "et les items les plus rares deviennent moins probables.",
            inline=False,
        )
        mine = next((a for a in attacks if a.user_id == ctx.author.id), None)
        embed.set_footer(
            text=("Tu as déjà attaqué aujourd'hui." if mine else f"{PREFIX}raid attaquer pour lancer ton équipe.")
            + f" · {PREFIX}raid butin : la chance de chaque item"
        )
        if animal.image_url:
            embed.set_image(url=animal.image_url)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @raid.command(name="attaquer", aliases=["attaque", "attack"])
    async def raid_attack(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            team = await self._team(session, gid, ctx.author.id)
            held = await equipped_on(session, [r.id for r, _ in team])
            team = _fitting(team, held, (await get_status(session, gid, ctx.author.id)).max_reserve)
            if not team:
                await ctx.send(f"Ton équipe est vide : `{PREFIX}equipe ajouter <animal>`.")
                return
            if await raids.todays_raid(session, gid) is None:
                return
            outcome = await raids.attack(session, gid, ctx.author.id, [(r, a, held.get(r.id, [])) for r, a in team])
            if outcome is None:
                await ctx.send(f"Tu as déjà attaqué le boss aujourd'hui. Nouveau boss <t:{raids.next_reset()}:R>.")
                return
            loot = [format_item(i, RARITY_LABEL) for i in outcome.items]
            image = outcome.animal.image_url
            rarity = outcome.animal.rarity
        await self._animate(ctx, outcome, loot, image, rarity)

    async def _animate(self, ctx: commands.Context, outcome: raids.AttackOutcome, loot: list[str],
                       image: str | None, rarity: str) -> None:
        result = outcome.result
        fallen = outcome.hp_before == 0
        title = f"⚔️ {ctx.author.display_name} attaque {result.boss.name}"
        color = RARITY_COLOR.get(rarity, discord.Color.dark_red())
        start_hp = [f.max_hp for f in result.team]
        boss_start = outcome.hp_before
        opening = ["Le boss est déjà tombé aujourd'hui : ton attaque compte quand même pour le butin."
                   if fallen else "L'attaque commence !"]
        view = SkipView(ctx.author.id)
        message = await ctx.send(
            embed=_fight_embed(result, image, start_hp, boss_start, opening, title, color), view=view,
        )
        for rnd in result.rounds:
            try:
                await asyncio.wait_for(view.skipped.wait(), timeout=FRAME_SECONDS)
                break
            except asyncio.TimeoutError:
                pass
            try:
                await message.edit(embed=_fight_embed(
                    result, image, rnd.team_hp, rnd.boss_hp, [rnd.header] + rnd.lines, title, color
                ))
            except discord.HTTPException:
                break
        view.stop()
        last = result.rounds[-1] if result.rounds else None
        team_hp = last.team_hp if last else start_hp
        boss_hp = last.boss_hp if last else boss_start
        ending = (
            "Tous tes animaux sont tombés." if not any(f.alive for f in result.team)
            else f"Les {RAID_ROUNDS} tours sont passés."
        )
        if fallen:
            ending = "Le boss était déjà tombé aujourd'hui. " + ending
        outcome_lines = [f"{ending} **{format_number(result.damage)}** dégâts infligés."]
        if outcome.killed:
            outcome_lines.append("☠️ **Tu portes le coup final !** Le boss tombe.")
            if outcome.bonus_users:
                outcome_lines.append(
                    f"Item bonus et {format_number(outcome.kill_berries)} {CURRENCY_NAME} pour les autres "
                    "participants : " + ", ".join(f"<@{u}>" for u in outcome.bonus_users)
                )
        elif not fallen:
            outcome_lines.append(f"Il reste au boss {format_number(outcome.hp_after)} PV.")
        outcome_lines.append(
            f"📊 {_chance(100 * outcome.share)} de ta part → {_odds_line(raids.drop_odds(rarity, outcome.share))}"
        )
        outcome_lines.append(
            f"🎁 Butin : **+{format_number(outcome.berries + outcome.kill_berries)}** {CURRENCY_NAME}"
            + (f" (dont {format_number(outcome.kill_berries)} du boss vaincu)" if outcome.kill_berries else "")
            + " · " + " · ".join(loot)
        )
        final = _fight_embed(result, image, team_hp, boss_hp, outcome_lines, title,
                             discord.Color.gold() if outcome.killed else color)
        try:
            await message.edit(embed=final, view=None)
        except discord.HTTPException:
            await ctx.send(embed=final)

    @raid.command(name="butin", aliases=["loot", "drops"])
    async def raid_loot(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            today = await raids.todays_raid(session, gid)
            if today is None:
                return
            boss, animal = today
            mine = next((a for a in await raids.attacks_of(session, boss.id) if a.user_id == ctx.author.id), None)
        odds = raids.drop_odds(animal.rarity)
        embed = discord.Embed(
            title=f"🎁 Butin de {animal.name}",
            description=(
                f"Chaque attaque rapporte **{format_number(raids.raid_berries(animal.rarity))}** "
                f"{CURRENCY_NAME} et **un** item, tiré selon ces chances (s'il tombe, chaque participant "
                f"reçoit un item de plus et {format_number(raids.kill_berries(animal.rarity))} {CURRENCY_NAME}). C'est si tu fais ta part, "
                f"**{format_number(raids.RAID_HP_PER_PLAYER[animal.rarity])}** dégâts ; à la moitié, par "
                f"exemple : {format_number(raids.raid_berries(animal.rarity, 0.5))} {CURRENCY_NAME} et "
                f"{_odds_line(raids.drop_odds(animal.rarity, 0.5))}."
            ),
            color=RARITY_COLOR.get(animal.rarity, discord.Color.dark_gold()),
        )
        for rarity, pct in odds.items():
            kinds = ITEMS_BY_RARITY[rarity]
            embed.add_field(
                name=f"{RARITY_LABEL[rarity]} · {_chance(pct)} ({_chance(pct / len(kinds))} chacun)",
                value="\n".join(f"{k.emoji} **{k.label}** : {k.description}" for k in kinds)[:1024],
                inline=False,
            )
        if mine:
            share = raids.contribution(mine.damage, animal.rarity)
            embed.set_footer(text=f"Aujourd'hui, tu as fait {round(100 * share)} % de ta part.")
        await ctx.send(embed=embed)

    # ------------------------------------------------------------ !items

    @commands.group(name="items", aliases=["item", "sac"], invoke_without_command=True, hidden=True)
    async def items(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            owned = await items_of(session, gid, ctx.author.id)
            holders = {
                r.id: a.name
                for r, a in (
                    await session.execute(
                        select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
                        .where(Rescue.id.in_({i.rescue_id for i in owned if i.rescue_id}))
                    )
                ).all()
            }
        bag = [format_item(i, RARITY_LABEL, effect=True) for i in owned if not i.rescue_id]
        worn = [
            f"{format_item(i, RARITY_LABEL)} → **{holders.get(i.rescue_id, '?')}**\n  *{ITEM[i.kind].description}*"
            for i in owned if i.rescue_id and i.kind in ITEM
        ]
        lines = []
        if worn:
            lines += ["__Équipés__"] + worn
        lines += ["__Dans le sac__"] + (bag or ["*vide*"])
        embed = discord.Embed(
            title=f"🎒 Items de {ctx.author.display_name} · {len(owned)}",
            description="\n".join(lines)[:4000], color=discord.Color.dark_gold(),
        )
        embed.add_field(
            name="Comment ça marche",
            value=f"Le boss du jour (`{PREFIX}raid`) en fait tomber. {ITEMS_PER_ANIMAL} items au plus par animal, "
                  "jamais deux fois le même, et un seul item mythique fonctionne par équipe.",
            inline=False,
        )
        embed.set_footer(text=f"{PREFIX}items equiper <#n> <animal> · {PREFIX}items retirer <#n>")
        await ctx.send(embed=embed)

    @items.command(name="equiper", aliases=["équiper", "equip"])
    async def items_equip(self, ctx: commands.Context, item: str, *, animal: str):
        item_id = _item_id(item)
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            if item_id is None:
                await ctx.send(f"Donne le numéro de l'item, par exemple `{PREFIX}items equiper #3 {animal}`.")
                return
            found = await session.get(Item, item_id)
            if found is None or found.guild_id != gid or found.user_id != ctx.author.id:
                await ctx.send(f"Tu n'as pas d'item `#{item_id}`.")
                return
            copies = [
                (r, a)
                for r, a in (
                    await session.execute(
                        select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
                        .where(Rescue.guild_id == gid, Rescue.user_id == ctx.author.id)
                    )
                ).all()
                if _fold(a.name) == _fold(animal)
            ]
            if not copies:
                await ctx.send(f"Tu n'as pas de **{animal}** dans ta réserve.")
                return
            # The copy in the team first, then the strongest.
            rescue, target = max(copies, key=lambda ra: (ra[0].team > 0, power(*ra)))
            label = format_item(found, RARITY_LABEL)
            if not await equip(session, gid, ctx.author.id, item_id, rescue.id):
                worn = (await equipped_on(session, [rescue.id])).get(rescue.id, [])
                if any(i.kind == found.kind and i.id != found.id for i in worn):
                    await ctx.send(f"**{target.name}** {format_appeal(rescue.appeal)} porte déjà cet item.")
                else:
                    await ctx.send(
                        f"**{target.name}** {format_appeal(rescue.appeal)} porte déjà {ITEMS_PER_ANIMAL} items : "
                        f"retires-en un avec `{PREFIX}items retirer <#n>`."
                    )
                return
            await session.commit()
        await ctx.send(f"{label} équipé sur **{target.name}** {format_appeal(rescue.appeal)}.")

    @items.command(name="retirer", aliases=["remove", "desequiper"])
    async def items_remove(self, ctx: commands.Context, item: str):
        item_id = _item_id(item)
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            if item_id is None or not await unequip(session, gid, ctx.author.id, item_id):
                await ctx.send(f"Aucun item `{item}` équipé à toi.")
                return
            await session.commit()
        await ctx.send(f"Item `#{item_id}` remis dans le sac.")


def _item_id(text: str) -> int | None:
    text = text.lstrip("#")
    return int(text) if text.isdigit() else None


async def setup(bot: commands.Bot):
    await bot.add_cog(Raids(bot))
