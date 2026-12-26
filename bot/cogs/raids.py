"""Raids and teams (bot/raids.py, bot/combat.py, bot/items.py), in worlds
past the first: !team, !raid, !items.

Prefix-only and silent in the first world, like !world: a slash command
would show up in everyone's list, and worlds are a secret."""

import asyncio

import discord
from discord.ext import commands
from sqlalchemy import select

from .. import raids, teams, worlds
from ..combat import (
    BACK, FRONT, MAX_BACK, RAID_ROUNDS, ROW_LABEL, TRAIT, team_slots, team_traits, working_items,
)
from ..config import PREFIX, RAID_ANIMATION
from ..db import SessionLocal
from ..economy import CURRENCY_NAME
from ..items import ITEM, ITEMS_BY_RARITY, ITEMS_PER_ANIMAL, equip, equipped_on, format_item, item_name, items_of, unequip
from ..models import Animal, Item, Rescue
from ..stats import format_stats, has_stats, power, profile_of
from .raid_display import STYLES, Scene, bar as _bar, find_style, tactical_replay_pages
from .detail_view import DetailView
from .rolls import (
    RARITY_COLOR, RARITY_LABEL, _fold, format_appeal, format_number, paginate_sections, send_pages,
)

ITEMS_PER_PAGE = 12  # !items: lines, section headers included, each item taking two on screen
MAX_IDS_SHOWN = 5    # numbers listed for identical items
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
    for rarity in reversed(raids.ITEM_RARITIES):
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
        value=f"Le boss du jour (`{PREFIX}raid`) en fait tomber. {ITEMS_PER_ANIMAL} items au plus par animal, "
              "jamais deux fois le même, et un seul item mythique fonctionne par équipe.",
        inline=False,
    )
    usage = f"{PREFIX}items equip <#n> <animal> · {PREFIX}items unequip <#n>"
    for page in pages:
        page.set_footer(text=f"{page.footer.text} · {usage}" if page.footer.text else usage)
    return pages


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


def equipment_report(result, color) -> discord.Embed:
    """Measured item effects, grouped by kind; no counterfactual simulation."""
    embed = discord.Embed(
        title="🎒 Contribution des équipements",
        description="Effets effectivement mesurés pendant ce combat. Les bonus passifs de statistiques ne sont pas isolés ; les dégâts bonus peuvent être inclus dans d'autres dégâts affichés.",
        color=color,
    )
    lines = []
    for key, metrics in result.item_stats.items():
        kind = ITEM.get(key)
        name = f"{kind.emoji} **{kind.label}**" if kind else key
        values = " · ".join(f"{format_number(value)} {label}" for label, value in metrics.items())
        lines.append(f"{name} : {values}")
    if not lines:
        embed.add_field(name="Bilan", value="Aucun effet mesurable déclenché. Les bonus passifs restent appliqués.", inline=False)
    else:
        chunk = []
        for line in lines:
            if chunk and len("\n".join(chunk + [line])) > 950:
                embed.add_field(name="Effets mesurés", value="\n".join(chunk), inline=False)
                chunk = []
            chunk.append(line)
        if chunk:
            embed.add_field(name="Effets mesurés", value="\n".join(chunk), inline=False)
    return embed


class TacticalReplayView(discord.ui.View):
    """Review the same fight, without a new simulation or a new channel message."""

    def __init__(self, owner_id, result, scene, final):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.result = result
        self.scene = scene
        self.final = final
        self.pages = None
        self.index = -1
        self.message = None
        self.lock = asyncio.Lock()
        self._sync()

    def _sync(self):
        self.replay.disabled = self.index >= 0
        self.previous.disabled = self.index <= 0
        self.next.disabled = self.index < 0 or self.index >= len(self.pages or []) - 1
        self.finish.disabled = self.index == -1
        self.equipment.disabled = self.index == -2

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Ce n'est pas ton combat.", ephemeral=True)
            return False
        return True

    async def _show(self, interaction, action):
        await interaction.response.defer()
        async with self.lock:
            if self.is_finished():
                return
            if action == "replay":
                if self.pages is None:
                    self.pages = tactical_replay_pages(self.result, self.scene)
                self.index = 0 if self.pages else -1
            elif action == "result":
                self.index = -1
            elif action == "equipment":
                self.index = -2
            elif self.index >= 0 and self.pages:
                self.index = max(0, min(len(self.pages) - 1, self.index + action))
            self._sync()
            if self.index >= 0:
                embed = self.pages[self.index].copy()
                embed.set_footer(text=f"{embed.footer.text} · Relecture {self.index + 1}/{len(self.pages)}")
            elif self.index == -2:
                embed = equipment_report(self.result, self.scene.color)
            else:
                embed = self.final
            await interaction.edit_original_response(embed=embed, view=self,
                                                     allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Revoir le combat", emoji="🔎", style=discord.ButtonStyle.primary)
    async def replay(self, interaction, button):
        await self._show(interaction, "replay")

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        await self._show(interaction, -1)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def next(self, interaction, button):
        await self._show(interaction, 1)

    @discord.ui.button(label="Résultat", style=discord.ButtonStyle.secondary)
    async def finish(self, interaction, button):
        await self._show(interaction, "result")

    @discord.ui.button(label="Équipements", emoji="🎒", style=discord.ButtonStyle.secondary)
    async def equipment(self, interaction, button):
        await self._show(interaction, "equipment")

    async def on_timeout(self):
        async with self.lock:
            if self.message is not None:
                try:
                    await self.message.edit(embed=self.final, view=None)
                except discord.HTTPException:
                    pass
            self.pages = None
            self.result = None
            self.scene = None


async def play_fight(ctx: commands.Context, outcome: raids.AttackOutcome, style=None) -> None:
    """Animate an attack in the channel, then show its result and loot (for
    !raid attack and !camp). `style`: RAID_ANIMATION's by default."""
    style = style or find_style(RAID_ANIMATION) or STYLES["a"]
    loot = [format_item(i, RARITY_LABEL) for i in outcome.items]
    rarity = outcome.animal.rarity
    result = outcome.result
    fallen = outcome.hp_before == 0
    color = RARITY_COLOR.get(rarity, discord.Color.dark_red())
    scene = Scene(
        title=f"⚔️ {ctx.author.display_name} attaque {result.boss.name}",
        color=color,
        footer=_traits_line(result.traits),
        team_hp=result.initial_team_hp or [f.max_hp for f in result.team],
        enemy_hp=[outcome.hp_before],
        note="Le boss est déjà tombé aujourd'hui : ton attaque compte quand même pour le butin."
             if fallen else "L'attaque commence !",
    )
    frames = style.frames(result, scene)
    view = SkipView(ctx.author.id)
    message = await ctx.send(embed=frames[0], view=view)
    for embed in frames[1:]:
        try:
            await asyncio.wait_for(view.skipped.wait(), timeout=style.seconds)
            break
        except asyncio.TimeoutError:
            pass
        try:
            await message.edit(embed=embed)
        except discord.HTTPException:
            break
    view.stop()
    last = result.rounds[-1] if result.rounds else None
    team_hp = last.team_hp if last else scene.team_hp
    enemy_hp = last.enemy_hp if last else scene.enemy_hp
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
    final = style.final(result, scene, team_hp, enemy_hp, outcome_lines,
                        discord.Color.gold() if outcome.killed else color)
    replay = TacticalReplayView(ctx.author.id, result, scene, final) if style.key == "t" and result.rounds else None
    try:
        await message.edit(embed=final, view=replay)
        if replay is not None:
            replay.message = message
    except discord.HTTPException:
        replacement = await ctx.send(embed=final, view=replay)
        if replay is not None:
            replay.message = replacement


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
                    f"{profile_of(a).emoji} **{a.name}** {format_appeal(r.appeal)} · 💪 {power(r, a)}"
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
                value="Le boss frappe l'avant d'abord, l'arrière seulement quand l'avant est tombé. "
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
            f"(`{PREFIX}team`), {RAID_ROUNDS} tours au plus. Chaque attaque rapporte des {CURRENCY_NAME} "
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
            text=("Tu as déjà attaqué aujourd'hui." if mine else f"{PREFIX}raid attack pour lancer ton équipe.")
            + f" · {PREFIX}raid loot : la chance de chaque item"
        )
        if animal.image_url:
            embed.set_image(url=animal.image_url)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # style: the animation (bot/cogs/raid_display.py), to compare them.
    @raid.command(name="attack", aliases=["attaquer", "attaque"])
    async def raid_attack(self, ctx: commands.Context, style: str | None = None):
        chosen = find_style(style) if style else None  # None: the default one
        if style and chosen is None:
            await ctx.send("Animations : " + ", ".join(f"`{s.key}` ({s.label})" for s in STYLES.values()) + ".")
            return
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            # First: it may commit (the day's first look), which would release
            # the lock fighting_team keeps until the attack is over.
            if await raids.todays_raid(session, gid) is None:
                return
            team = await teams.fighting_team(session, gid, ctx.author.id)
            if not team:
                await session.rollback()
                await ctx.send(f"Ton équipe est vide : `{PREFIX}team add <animal>`.")
                return
            outcome = await raids.attack(session, gid, ctx.author.id, team)
            if outcome is None:
                await ctx.send(f"Tu as déjà attaqué le boss aujourd'hui. Nouveau boss <t:{raids.next_reset()}:R>.")
                return
        await play_fight(ctx, outcome, chosen)

    @raid.command(name="loot", aliases=["butin", "drops"])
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
    await bot.add_cog(Raids(bot))
