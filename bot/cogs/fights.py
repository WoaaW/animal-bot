"""Fights and teams (bot/zones.py, bot/combat.py, bot/items.py), in worlds
past the first: !team, !zones, !fight, !items.

Prefix-only and silent in the first world, like !world: a slash command
would show up in everyone's list, even those with no second world."""


import discord
from discord.ext import commands
from sqlalchemy import select

from .. import teams, worlds, zones
from ..combat import (
    BACK, FRONT, MAX_BACK, MAX_ROUNDS, ROW_LABEL, TRAIT, team_slots, team_traits, working_items,
)
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import CURRENCY_NAME
from ..items import ITEM, ITEM_RARITIES, ITEMS_PER_ANIMAL, equip, equipped_on, format_item, item_name, items_of, unequip
from ..models import Animal, Item, Rescue
from ..stats import format_stats, has_stats, power, power_emoji, profile_of
from .fight_display import Scene, round_pages, summary_embed
from .detail_view import DetailView
from .rolls import (
    RARITY_LABEL, _fold, format_appeal, format_number, paginate_sections, send_pages,
)

ITEMS_PER_PAGE = 12  # !items: lines, section headers included, each item taking two on screen
MAX_IDS_SHOWN = 5    # numbers listed for identical items
ZONE_COLOR = discord.Color.dark_green()
ROW_WORDS = {"avant": FRONT, "front": FRONT, "arriere": BACK, "back": BACK}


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


def item_pages(owned: list[Item], holders: dict[int, str], member: discord.abc.User) -> list[discord.Embed]:
    """!items' pages: what's equipped, by holder (`holders`: rescue id →
    name), then the bag, rarest first, identical items on one line."""
    def entry(item: Item, ids: str, count: int = 1, holder: str = "") -> str:
        kind = ITEM.get(item.kind)
        return (
            f"{ids} {item_name(item)}" + (f" ×{count}" if count > 1 else "") + holder
            + (f"\n  *{kind.description}*" if kind else "")
        )

    worn = sorted((i for i in owned if i.rescue_id), key=lambda i: (holders.get(i.rescue_id, "?"), i.rescue_id, i.id))
    sections = []
    if worn:
        sections.append((
            f"__**Équipés**__ ({len(worn)})",
            [entry(i, f"`#{i.id}`", holder=f" → **{holders.get(i.rescue_id, '?')}**") for i in worn],
        ))
    bag: dict[str, dict[tuple, list[Item]]] = {}
    for item in owned:
        if not item.rescue_id:
            bag.setdefault(item.rarity, {}).setdefault((item.kind, item.trait), []).append(item)
    for rarity in reversed(ITEM_RARITIES):
        if rarity in bag:
            lines = []
            for same in bag[rarity].values():
                # Any of them will do for !items equip: a few numbers are enough.
                ids = " ".join(f"`#{i.id}`" for i in same[:MAX_IDS_SHOWN])
                lines.append(entry(same[0], ids + (" …" if len(same) > MAX_IDS_SHOWN else ""), len(same)))
            count = sum(map(len, bag[rarity].values()))
            sections.append((f"__**Sac · {RARITY_LABEL[rarity]}**__ ({count})", lines))
    if not bag:
        sections.append(("__**Sac**__", ["*vide*"]))
    pages = paginate_sections(
        f"🎒 Items de {member.display_name} · {len(owned)}", sections, discord.Color.dark_gold(), ITEMS_PER_PAGE
    )
    pages[0].add_field(
        name="Comment ça marche",
        value=f"Chaque combat gagné (`{PREFIX}zones`) en donne. {ITEMS_PER_ANIMAL} items au plus par animal, "
              "jamais deux fois le même, et un seul item mythique fonctionne par équipe.",
        inline=False,
    )
    usage = f"{PREFIX}items equip <#n> <animal> · {PREFIX}items unequip <#n>"
    for page in pages:
        page.set_footer(text=f"{page.footer.text} · {usage}" if page.footer.text else usage)
    return pages


class FightView(discord.ui.View):
    """A fight's rounds, one page each, and a button for its summary."""

    def __init__(self, owner_id: int, pages: list[discord.Embed], summary: discord.Embed):
        super().__init__(timeout=900)
        self.owner_id, self.pages, self.summary = owner_id, pages, summary
        self.index = 0
        self.whole = not pages  # showing the summary
        self.message = None
        self._sync()

    @property
    def embed(self) -> discord.Embed:
        return self.summary if self.whole else self.pages[self.index]

    def _sync(self):
        self.previous.disabled = self.next.disabled = self.whole or len(self.pages) < 2
        self.toggle.label, self.toggle.emoji = ("Tour par tour", "📜") if self.whole else ("Récap global", "📊")
        self.toggle.disabled = not self.pages

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Ce n'est pas ton combat.", ephemeral=True)
            return False
        return True

    async def _show(self, interaction: discord.Interaction):
        self._sync()
        await interaction.response.edit_message(embed=self.embed, view=self)

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = (self.index - 1) % len(self.pages)
        await self._show(interaction)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.index = (self.index + 1) % len(self.pages)
        await self._show(interaction)

    @discord.ui.button(label="Récap global", emoji="📊", style=discord.ButtonStyle.primary)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.whole = not self.whole
        await self._show(interaction)

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.edit(embed=self.summary, view=None)  # what's worth keeping
            except discord.HTTPException:
                pass


async def show_fight(ctx: commands.Context, outcome: zones.FightOutcome) -> None:
    """Post a fight already played (for !fight and !camp), on its first round."""
    result, level = outcome.result, outcome.level
    lines = result_lines(outcome)
    scene = Scene(
        title=f"{zones.zone_of(level).emoji} {ctx.author.display_name} · Combat {zones.code(level)}",
        color=discord.Color.gold() if result.won else discord.Color.dark_grey(),
        traits=_traits_line(result.traits),
        result=lines,
        headline=2 if outcome.items else 1,  # with the loot
    )
    view = FightView(ctx.author.id, round_pages(result, scene), summary_embed(result, scene))
    view.message = await ctx.send(embed=view.embed, view=view)


def result_lines(outcome: zones.FightOutcome) -> list[str]:
    """What a fight's end tells: the result, what it pays and what comes next."""
    result, level = outcome.result, outcome.level
    if not result.won:
        left = sum(result.rounds[-1].enemy_hp) if result.rounds else 1
        share = max(1, round(100 * left / sum(e.max_hp for e in result.enemies)))
        why = (
            "Tous tes animaux sont tombés." if not any(f.alive for f in result.team)
            else f"Les {MAX_ROUNDS} tours sont passés."
        )
        return [f"💀 **Défaite.** {why} Il restait {share} % des PV adverses.",
                "Perdre ne coûte rien : change ton équipe ou tes items, et retente ta chance."]
    lines = [f"🏆 **Victoire !** Combat {zones.code(level)} " + ("remporté." if outcome.first else "regagné.")]
    if outcome.items:
        loot = " · ".join(format_item(i, RARITY_LABEL) for i in outcome.items)
        lines.append(f"🎁 **+{format_number(outcome.berries)}** {CURRENCY_NAME} · {loot}")
    if not outcome.first:
        lines.append(
            f"Victoires rejouées avec butin restantes aujourd'hui : {outcome.replays_left}/{zones.REPLAY_WINS}."
            if outcome.items else
            f"Pas de butin : tes {zones.REPLAY_WINS} victoires rejouées du jour sont passées."
        )
    elif level == zones.LAST_LEVEL:
        lines.append("👑 **Tu as vaincu toutes les zones de la Préhistoire !**")
    elif zones.is_boss(level):
        following = zones.zone_of(level + 1)
        lines.append(f"🗺️ Nouvelle zone : {following.emoji} **{following.name}** !")
    return lines


def zone_embed(number: int, won: int, replays: int, animals: dict[str, Animal]) -> discord.Embed:
    """A zone's fights for a player whose last level won is `won`."""
    zone = zones.ZONES[number - 1]
    first = zones.level_of(number, 1)
    title = f"Zone {number}/{len(zones.ZONES)}"
    if won + 1 < first:
        return discord.Embed(
            title=f"🔒 {title} · ???", description=f"Bats le boss de la zone {number - 1} pour la découvrir.",
            color=discord.Color.dark_grey(),
        )
    lines = []
    for level in range(first, first + zones.FIGHTS_PER_ZONE):
        mark = "✅" if level <= won else "⚔️" if level == won + 1 else "🔒"
        text = f"{mark} `{zones.code(level)}` {zones.enemies_text(level, animals)}"
        lines.append(f"**{text}**" if level == won + 1 else text)
    embed = discord.Embed(title=f"{zone.emoji} {title} · {zone.name}", description="\n".join(lines), color=ZONE_COLOR)
    embed.add_field(
        name="🎁 Butin",
        value=f"1re victoire : **{format_number(zone.berries)}** {CURRENCY_NAME} et 1 item "
              f"(boss : {format_number(zone.berries * zones.BOSS_BERRIES)} et {zones.BOSS_ITEMS} items)\n"
              f"Combat rejoué : {format_number(zone.berries * zones.REPLAY_BERRIES_PCT // 100)} et 1 item, "
              f"encore {replays}/{zones.REPLAY_WINS} fois aujourd'hui\n"
              f"{_odds_line(zone.drops)}",
        inline=False,
    )
    boss = animals.get(zone.boss)
    if boss is not None and boss.image_url:
        embed.set_thumbnail(url=boss.image_url)
    return embed


class Fights(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _scope(self, session, ctx: commands.Context) -> int | None:
        """The invoker's scope if their world has fights, else None (and the
        command stays silent)."""
        if ctx.guild is None:
            return None
        gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
        return gid if has_stats(await worlds.world_of(session, gid)) else None

    async def _team_view(self, session, gid: int, member: discord.abc.User) -> discord.Embed:
        team = await teams.team_of(session, gid, member.id)
        size = await teams.team_size(session, gid, member.id)
        held = await equipped_on(session, [r.id for r, _ in team])
        return self._team_embed(member, team, size, held, detailed=False)

    # ------------------------------------------------------------ !team

    @commands.group(name="team", aliases=["equipe", "équipe"], invoke_without_command=True, hidden=True)
    async def team(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            team = await teams.team_of(session, gid, ctx.author.id)
            size = await teams.team_size(session, gid, ctx.author.id)
            held = await equipped_on(session, [r.id for r, _ in team])
        summary = self._team_embed(ctx.author, team, size, held, detailed=False)
        detail = self._team_embed(ctx.author, team, size, held, detailed=True)
        view = DetailView(ctx.author.id, gid, summary, detail)
        view.message = await ctx.send(embed=summary, view=view)

    def _team_embed(self, member: discord.abc.User, team: list[tuple[Rescue, Animal]], size: int,
                    held: dict[int, list[Item]], *, detailed: bool = True) -> discord.Embed:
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
                    f"{profile_of(a).emoji} **{a.name}** · {power_emoji()} {power(r, a)}"
                    + (f" · {format_appeal(r.appeal)}" if detailed else "")
                    + (f" · {trait.emoji} {trait.label}" if trait else "")
                    + (f"\n  {format_stats(r)}" if detailed else "")
                    + ("".join(f"\n  {format_item(i, RARITY_LABEL)}" for i in held.get(r.id, [])) if detailed else "")
                )
        kept = teams.fitting(team, held, size)
        active = working_items([tuple(i.kind for i in held.get(r.id, [])) for r, _ in kept])
        effective = {r.id: [i for i in held.get(r.id, []) if i.kind in kinds]
                     for (r, _), kinds in zip(kept, active)}
        levels = team_traits(_members(kept, effective))
        traits = ("\n".join(
            f"{TRAIT[k].emoji} **{TRAIT[k].label}**{_strength(n)} : {TRAIT[k].description}"
            for k, n in levels.items()
        ) or "*Aucun : deux animaux d'espèces différentes partageant un trait l'activent (trois le doublent).*") if detailed else _traits_line(levels)
        description = "\n".join(lines)
        limit = 3500 if detailed else 1800
        if len(description) > limit:
            description = description[:limit - 50] + f"\n… Tous les exemplaires dans {PREFIX}camp."
        embed = discord.Embed(
            title=f"⚔️ Équipe de {member.display_name} · {used}/{size} places",
            description=description, color=discord.Color.dark_red(),
        )
        embed.add_field(name="Traits actifs", value=traits[:1024], inline=False)
        warnings = []
        if idle_mythics:
            warnings.append("Un seul item mythique fonctionne par équipe : le premier (avant d'abord).")
        if len(kept) != len(team):
            warnings.append("Certains animaux ne tiennent pas dans l’équipe de combat.")
        if warnings:
            embed.add_field(name="⚠️ Attention", value="\n".join(warnings), inline=False)
        if detailed:
            embed.add_field(
                name="Placement",
                value="Les ennemis frappent l'avant d'abord, l'arrière seulement quand l'avant est tombé. "
                      "Tant que l'avant tient, l'arrière frappe 25 % plus fort.",
                inline=False,
            )
        embed.set_footer(
            text=f"{PREFIX}team add <animal> [avant|arrière] · {PREFIX}team remove <animal> · "
                 f"{PREFIX}team clear · {PREFIX}camp pour gérer tes exemplaires"
        )
        return embed

    @team.command(name="add", aliases=["ajouter", "placer"])
    async def team_add(self, ctx: commands.Context, *, animal: str):
        words = animal.split()
        row = ROW_WORDS.get(_fold(words[-1])) if len(words) > 1 else None
        name = " ".join(words[:-1]) if row else animal
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            change = await teams.add_to_team(session, gid, ctx.author.id, lambda a: _fold(a.name) == _fold(name), row)
            if change.failure is None:
                await session.commit()
                embed = await self._team_view(session, gid, ctx.author)
        # Out of the session: a failure's lock is released before sending.
        if change.failure == "unknown":
            await ctx.send(f"Tu n'as pas de **{name}** dans ta réserve.")
        elif change.failure == "full":
            await ctx.send(
                f"Ton équipe est complète ({change.size} place{'s' if change.size > 1 else ''}, autant que de places de totems). "
                f"Retire d'abord un animal avec `{PREFIX}team remove`."
            )
        elif change.failure == "back_full":
            await ctx.send(f"L'arrière est plein ({MAX_BACK} au plus) : place-le à l'avant.")
        elif change.failure == "already":
            await ctx.send(f"**{change.animal.name}** est déjà dans ton équipe ({ROW_LABEL[change.row].lower()}).")
        else:
            verb = "passe" if change.moved else "rejoint l'équipe"
            await ctx.send(
                f"**{change.animal.name}** {format_appeal(change.rescue.appeal)} {verb} à l'{ROW_LABEL[change.row].lower()}.",
                embed=embed,
            )

    @team.command(name="remove", aliases=["retirer"])
    async def team_remove(self, ctx: commands.Context, *, animal: str):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            removed = await teams.remove_from_team(session, gid, ctx.author.id, lambda a: _fold(a.name) == _fold(animal))
            if removed is not None:
                await session.commit()
                embed = await self._team_view(session, gid, ctx.author)
        if removed is None:
            await ctx.send(f"Pas de **{animal}** dans ton équipe.")
        else:
            await ctx.send(f"**{removed.name}** quitte l'équipe.", embed=embed)

    @team.command(name="clear", aliases=["vider"])
    async def team_clear(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            await teams.clear_team(session, gid, ctx.author.id)
            await session.commit()
        await ctx.send("Ton équipe est vide.")

    # ------------------------------------------------------------ !zones, !fight

    @commands.command(name="zones", aliases=["zone"], hidden=True)
    async def zones(self, ctx: commands.Context, number: int | None = None):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            won, replays = await zones.progress(session, gid, ctx.author.id)
            animals = await zones.zone_animals(session)
        if number is None:
            number = zones.place(min(won + 1, zones.LAST_LEVEL))[0]
        if not 1 <= number <= len(zones.ZONES):
            await ctx.send(f"Il y a {len(zones.ZONES)} zones : `{PREFIX}zones 1` à `{PREFIX}zones {len(zones.ZONES)}`.")
            return
        embed = zone_embed(number, won, replays, animals)
        embed.set_footer(text=f"{PREFIX}fight : le prochain combat · {PREFIX}fight 1-3 : en rejouer un · {PREFIX}zones <numéro>")
        await ctx.send(embed=embed)

    @commands.command(name="fight", aliases=["combat"], hidden=True)
    async def fight(self, ctx: commands.Context, *, target: str = ""):
        """`target`: a level like 3-7, the next one by default."""
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            level = zones.parse_level(target)
            if target and level is None:
                await ctx.send(f"Combats : de `{PREFIX}fight 1-1` à `{PREFIX}fight {zones.code(zones.LAST_LEVEL)}`.")
                return
            team = await teams.fighting_team(session, gid, ctx.author.id)
            if not team:
                await session.rollback()
                await ctx.send(f"Ton équipe est vide : `{PREFIX}team add <animal>`.")
                return
            if level is None:
                won, _ = await zones.progress(session, gid, ctx.author.id)
                level = min(won + 1, zones.LAST_LEVEL)
            outcome = await zones.fight(session, gid, ctx.author.id, team, level)
        if outcome is None:
            await ctx.send(f"Le combat {zones.code(level)} est encore verrouillé : gagne d'abord les précédents (`{PREFIX}zones`).")
            return
        await show_fight(ctx, outcome)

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
        await send_pages(ctx, item_pages(owned, holders, ctx.author))

    @items.command(name="equip", aliases=["equiper", "équiper"])
    async def items_equip(self, ctx: commands.Context, item: str, *, animal: str):
        item_id = _item_id(item)
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            if item_id is None:
                await ctx.send(f"Donne le numéro de l'item, par exemple `{PREFIX}items equip #3 {animal}`.")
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
            holder = f"**{target.name}** {format_appeal(rescue.appeal)}"
            if await equip(session, gid, ctx.author.id, item_id, rescue.id):
                await session.commit()
                message = f"{label} équipé sur {holder}."
            else:
                worn = (await equipped_on(session, [rescue.id])).get(rescue.id, [])
                if any(i.kind == found.kind and i.id != found.id for i in worn):
                    message = f"{holder} porte déjà cet item."
                elif len(worn) >= ITEMS_PER_ANIMAL:
                    message = (
                        f"{holder} porte déjà {ITEMS_PER_ANIMAL} items : "
                        f"retires-en un avec `{PREFIX}items unequip <#n>`."
                    )
                else:  # traded away since it was looked up
                    message = f"{holder} n'est plus dans ta réserve."
        # Out of the session: the write lock is released before sending.
        await ctx.send(message)

    @items.command(name="unequip", aliases=["retirer", "remove", "desequiper"])
    async def items_remove(self, ctx: commands.Context, item: str):
        item_id = _item_id(item)
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            done = item_id is not None and await unequip(session, gid, ctx.author.id, item_id)
            await session.commit()
        await ctx.send(f"Item `#{item_id}` remis dans le sac." if done else f"Aucun item `{item}` équipé à toi.")


def _item_id(text: str) -> int | None:
    text = text.lstrip("#")
    return int(text) if text.isdigit() else None


async def setup(bot: commands.Bot):
    await bot.add_cog(Fights(bot))
