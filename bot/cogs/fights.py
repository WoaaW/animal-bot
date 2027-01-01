"""Fights and teams (bot/zones.py, bot/combat.py, bot/items.py), in worlds
past the first: !team, !zones, !fight, !items.

Prefix-only and silent in the first world, like !world: a slash command
would show up in everyone's list, even those with no second world."""

import asyncio
import io
import logging
from collections import Counter

import discord
from discord.ext import commands
from sqlalchemy import select

from .. import adventures, fight_gif, teams, worlds, zones
from ..bestiary import ABILITIES, HABITATS, ability_of, ability_text
from ..combat import (
    BACK, FRONT, MAX_BACK, MAX_ROUNDS, ROW_LABEL, team_slots, working_items,
)
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import currency
from ..items import (
    ITEM, ITEM_RARITIES, ITEMS_BY_RARITY, ITEMS_PER_ANIMAL, equip, equipped_on, format_item, item_effect, item_name, items_of, unequip,
)
from ..models import Animal, Item, Rescue
from ..stats import ability_level, format_stats, has_stats, power, power_emoji, profile_of, rank_of
from .fight_display import Scene, round_pages, summary_embed
from .detail_view import DetailView
from .rolls import (
    RARITY_COLOR, RARITY_LABEL, _fold, format_appeal, format_number, paginate_sections, send_pages,
)

log = logging.getLogger(__name__)

ITEMS_PER_PAGE = 12  # !items: lines, section headers included, each item taking two on screen
MAX_IDS_SHOWN = 5    # numbers listed for identical items
ZONE_COLOR = discord.Color.dark_green()
LOADING_SECONDS = 2  # given to the players' Discord to load a GIF, before its result is told
ROW_WORDS = {"avant": FRONT, "front": FRONT, "arriere": BACK, "back": BACK}


def _chance(pct: float) -> str:
    """"45 %", "2,7 %", "0,35 %"."""
    decimals = 0 if pct >= 10 else 1 if pct >= 1 else 2
    return f"{pct:.{decimals}f} %".replace(".", ",")


def _odds_line(odds: dict[str, float]) -> str:
    return " · ".join(f"{RARITY_LABEL[r]} {_chance(p)}" for r, p in odds.items())


def item_pages(owned: list[Item], holders: dict[int, str], member: discord.abc.User) -> list[discord.Embed]:
    """!items' pages: what's equipped, by holder (`holders`: rescue id →
    name), then the bag, rarest first, identical items on one line."""
    def entry(item: Item, ids: str, count: int = 1, holder: str = "") -> str:
        return (
            f"{ids} {item_name(item)}" + (f" ×{count}" if count > 1 else "") + holder
            + (f"\n  *{item_effect(item)}*" if item_effect(item) else "")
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
            bag.setdefault(item.rarity, {}).setdefault((item.kind, item.ability), []).append(item)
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
        value=f"Chaque combat gagné (`{PREFIX}zones`) en donne. {ITEMS_PER_ANIMAL} items au plus par créature, "
              "jamais deux fois le même, et un seul item mythique fonctionne par équipe.",
        inline=False,
    )
    usage = f"{PREFIX}items equip <#n> <créature> · {PREFIX}items unequip <#n> · {PREFIX}items all"
    for page in pages:
        page.set_footer(text=f"{page.footer.text} · {usage}" if page.footer.text else usage)
    return pages


def catalogue_pages(owned: list[Item]) -> list[discord.Embed]:
    """Every item of the game with its effect, a page per rarity from the most
    common, those `owned` ticked (!items all, and !camp's bag)."""
    counts = Counter(i.kind for i in owned)
    title = f"📜 Tous les items · {len(counts.keys() & ITEM.keys())}/{len(ITEM)} trouvés"
    pages = []
    for rarity in ITEM_RARITIES:
        kinds = ITEMS_BY_RARITY[rarity]
        found = [n for n, zone in enumerate(zones.ZONES, 1) if zone.drops.get(rarity)]
        where = f"zones {found[0]} {'à' if len(found) > 2 else 'et'} {found[-1]}" if len(found) > 1 else f"zone {found[0]}"
        header = (f"__**{RARITY_LABEL[rarity].capitalize()}**__ "
                  f"({sum(k.key in counts for k in kinds)}/{len(kinds)}) · butin des {where}")
        lines = [
            f"{'✅' if counts[k.key] else '▫️'} {k.emoji} **{k.label}**" + (f" ×{counts[k.key]}" if counts[k.key] > 1 else "")
            + f"\n  *{k.description}*"
            for k in kinds
        ]
        pages += paginate_sections(title, [(header, lines)], RARITY_COLOR[rarity], ITEMS_PER_PAGE)
    for number, page in enumerate(pages, 1):
        page.set_footer(text=f"Page {number}/{len(pages)} · ✅ : tu l'as déjà")
    return pages


# The fights being shown: asyncio only keeps weak references to tasks.
_playing: set[asyncio.Task] = set()


def _background(coroutine) -> asyncio.Task:
    task = asyncio.create_task(coroutine)
    _playing.add(task)
    task.add_done_callback(_playing.discard)
    return task


class FightView(discord.ui.View):
    """A fight's rounds, one page each, and a button for its summary.

    With `data` (fight_gif.script) the fight is first seen: its GIF, without a
    word of how it ends, then the GIF's last image above the pages, which
    start on `opening`. 🔁 plays it again."""

    def __init__(self, owner_id: int, pages: list[discord.Embed], summary: discord.Embed,
                 data: dict | None = None, opening: discord.Embed | None = None):
        super().__init__(timeout=900)
        self.owner_id, self.pages, self.summary = owner_id, pages, summary
        self.data, self.opening = data, opening
        self.seen = False  # its GIF has been shown
        self.playing = False
        self.skipped = asyncio.Event()
        self.index = 0
        self.whole = not pages  # showing the summary
        self.message = None
        self._sync()

    @property
    def embed(self) -> discord.Embed:
        return self.summary if self.whole else self.pages[self.index]

    def curtain(self, text: str) -> discord.Embed:
        """What's under the GIF until it ends."""
        return discord.Embed(title=self.opening.title, color=ZONE_COLOR, description=text)

    def _sync(self):
        self.clear_items()
        if self.playing:
            self.add_item(self.skip)
            return
        self.previous.disabled = self.next.disabled = self.whole or len(self.pages) < 2
        self.toggle.label, self.toggle.emoji = ("Tour par tour", "📜") if self.whole else ("Récap global", "📊")
        self.toggle.disabled = not self.pages
        for button in (self.previous, self.next, self.toggle, *([self.replay] if self.seen else [])):
            self.add_item(button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Ce n'est pas ton combat.", ephemeral=True)
            return False
        return True

    def _files(self, message: discord.Message) -> dict:
        """What an edit needs to leave the GIF's last image there (see
        bot/pictures.py)."""
        return {"attachments": list(message.attachments)} if self.seen else {}

    async def play(self) -> bool:
        """Show the GIF, then its last image and the page open, once it has
        ended (from that first time on the pages lose the boss's picture, the
        message's only file being that image). False when it can't be made."""
        if (movie := await fight_gif.make(self.data)) is None:
            return False
        if not self.skipped.is_set():
            self.playing = True
            self._sync()
            self.message = await self.message.edit(
                embed=self.curtain("⚔️ Combat en cours…"), view=self,
                attachments=[discord.File(io.BytesIO(movie.gif), filename="combat.gif")])
            try:
                await asyncio.wait_for(self.skipped.wait(), movie.seconds + LOADING_SECONDS)
            except (TimeoutError, asyncio.TimeoutError):
                pass
        if not self.seen:
            for page in (*self.pages, self.summary):
                page.set_thumbnail(url=None)
            self.pages.insert(0, self.opening)
            self.seen = True
        self.playing = False
        self._sync()
        self.message = await self.message.edit(
            embed=self.embed, view=self, attachments=[discord.File(io.BytesIO(movie.end), filename="combat.png")])
        return True

    async def tell(self):
        """The page open, without a GIF: whatever went wrong (the drawing,
        Discord, the network), the fight counts and its player must see its
        end."""
        self.playing = False
        self._sync()
        try:
            await self.message.edit(embed=self.embed, view=self, **self._files(self.message))
        except Exception:
            log.exception("A fight's end could not be shown")

    async def first_time(self):
        try:
            if await self.play():
                return
        except Exception:
            log.exception("A fight's GIF could not be shown")
        await self.tell()

    async def again(self, interaction: discord.Interaction):
        try:
            if await self.play():
                return
        except Exception:
            log.exception("A fight's GIF could not be shown again")
        await self.tell()
        try:
            await interaction.followup.send("Le combat n'a pas pu être rejoué. Réessaie dans un instant.", ephemeral=True)
        except discord.HTTPException:
            pass

    async def _show(self, interaction: discord.Interaction, turn: int = 0, toggle: bool = False):
        if self.playing:  # clicked just before the GIF started again
            await interaction.response.defer()
            return
        self.index = (self.index + turn) % len(self.pages)
        self.whole ^= toggle
        self._sync()
        await interaction.response.edit_message(embed=self.embed, view=self, **self._files(interaction.message))

    @discord.ui.button(emoji="◀️", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, turn=-1)

    @discord.ui.button(emoji="▶️", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, turn=1)

    @discord.ui.button(label="Récap global", emoji="📊", style=discord.ButtonStyle.primary)
    async def toggle(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._show(interaction, toggle=True)

    @discord.ui.button(label="Revoir", emoji="🔁", style=discord.ButtonStyle.secondary)
    async def replay(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.playing:  # a double click
            await interaction.response.defer()
            return
        self.playing = True
        self.skipped.clear()
        self._sync()
        try:
            await interaction.response.edit_message(
                embed=self.curtain("🔁 Le combat recommence…"), view=self, **self._files(interaction.message))
        finally:  # drawn again rather than kept: a GIF weighs up to 4 MB
            _background(self.again(interaction))

    @discord.ui.button(label="Voir le résultat", emoji="⏭️", style=discord.ButtonStyle.secondary)
    async def skip(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.skipped.set()  # `play` does the rest
        await interaction.response.defer()

    async def on_timeout(self):
        if self.message is not None:
            try:
                await self.message.edit(embed=self.summary, view=None, **self._files(self.message))  # what's worth keeping
            except discord.HTTPException:
                pass


async def show_fight(ctx: commands.Context, outcome: zones.FightOutcome) -> asyncio.Task | None:
    """Post a fight already played (for !fight and !camp): a word at once, then
    its GIF, then its result and its account. The task returned does it and
    ends once the result is there; None when there can't be a GIF: the
    account is then posted at once, on its first round."""
    result, level = outcome.result, outcome.level
    lines = result_lines(outcome)
    scene = Scene(
        title=f"{zones.zone_of(level).emoji} {ctx.author.display_name} · Combat {zones.code(level)}",
        color=discord.Color.gold() if result.won else discord.Color.dark_grey(),
        note=boss_line(result.boss.abilities, "-# 👑 ") if result.boss.boss else "",
        result=lines,
        headline=2 if outcome.items else 1,  # with the loot
    )
    data = None
    if result.rounds and fight_gif.available():
        data = fight_gif.script(result, HABITATS[zones.place(level)[0] - 1])
    opening = discord.Embed(title=scene.title, color=scene.color, description="\n".join([*lines, *filter(None, [scene.note])]))
    opening.set_footer(text="▶️ : le détail tour par tour")
    view = FightView(ctx.author.id, round_pages(result, scene), summary_embed(result, scene), data, opening)
    if data is None:
        view.message = await ctx.send(embed=view.embed, view=view)
        return None
    view.message = await ctx.send(embed=view.curtain("⚔️ Le combat commence…"))
    return _background(view.first_time())


def boss_line(abilities: tuple[str, ...], start: str = "") -> str:
    """A boss's ability, the only one the enemies use; "" without any."""
    ability = ABILITIES.get(abilities[0]) if abilities else None
    return f"{start}{ability_text(ability)}" if ability else ""


def tries_text(tries: int) -> str:
    """Today's tries left on a player's next fight, in a few words."""
    if not tries:
        return f"rouvre <t:{zones.tomorrow()}:R>"
    return f"{tries}/{zones.DAILY_TRIES} essai{'s' if tries > 1 else ''} aujourd'hui"


def after_defeat(tries: int | None) -> str:
    """`tries` left today on that fight; None for one already won."""
    if tries is None:
        return "Perdre un combat déjà gagné ne coûte rien."
    if not tries:
        return (f"⏳ C'était ton dernier essai du jour sur ce combat : il rouvre <t:{zones.tomorrow()}:R>. "
                "D'ici là, renforce ton équipe ou rejoue un combat déjà gagné.")
    return (f"Encore **{tries} essai{'s' if tries > 1 else ''}** aujourd'hui sur ce combat : "
            "change ton équipe ou tes items avant d'y retourner.")


def closed_text(level: int, state: zones.Progress) -> str:
    """Why a fight of the list can't be launched."""
    if level > state.won + 1:
        return f"Le combat {zones.code(level)} est encore verrouillé : gagne d'abord les précédents."
    return (f"⏳ Tes {zones.DAILY_TRIES} essais du jour sur le combat {zones.code(level)} sont passés : "
            f"il rouvre <t:{zones.tomorrow()}:R>. D'ici là, renforce ton équipe ou rejoue un combat déjà gagné.")


def result_lines(outcome: zones.FightOutcome) -> list[str]:
    """What a fight's end tells: the result, what it pays and what comes next."""
    result, level = outcome.result, outcome.level
    if not result.won:
        left = sum(hp for hp in result.rounds[-1].enemy_hp if hp > 0) if result.rounds else 1
        share = max(1, round(100 * left / sum(e.max_hp for e in result.enemies if not e.absent)))
        why = (
            "Toutes tes créatures sont tombées." if not any(f.alive for f in result.team)
            else f"Les {MAX_ROUNDS} tours sont passés."
        )
        return [f"💀 **Défaite.** {why} Il restait {share} % des PV adverses.", after_defeat(outcome.tries_left)]
    lines = [f"🏆 **Victoire !** Combat {zones.code(level)} " + ("remporté." if outcome.first else "regagné.")]
    if outcome.items:
        loot = " · ".join(format_item(i, RARITY_LABEL) for i in outcome.items)
        lines.append(f"🎁 **+{format_number(outcome.berries)}** {currency(2)} · {loot}")
    if not outcome.first:
        lines.append(
            f"Victoires rejouées avec butin restantes aujourd'hui : {outcome.replays_left}/{zones.REPLAY_WINS}."
            if outcome.items else
            f"Pas de butin : tes {zones.REPLAY_WINS} victoires rejouées du jour sont passées."
        )
    elif level == zones.LAST_LEVEL:
        lines.append("👑 **Tu as vaincu toutes les zones !**")
    elif zones.is_boss(level):
        following = zones.zone_of(level + 1)
        lines.append(f"🗺️ Nouvelle zone : {following.emoji} **{following.name}** !")
    return lines


def zone_embed(number: int, state: zones.Progress, animals: dict[str, Animal]) -> discord.Embed:
    """A zone's fights for a player at `state`."""
    won = state.won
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
        mark = "✅" if level <= won else "🔒" if level > won + 1 else "⚔️" if state.tries else "⏳"
        text = f"{mark} `{zones.code(level)}` {zones.enemies_text(level, animals)}"
        lines.append(f"**{text}** · {tries_text(state.tries)}" if level == won + 1 else text)
    embed = discord.Embed(title=f"{zone.emoji} {title} · {zone.name}", description="\n".join(lines), color=ZONE_COLOR)
    embed.add_field(
        name="🎁 Butin",
        value=f"1re victoire : **{format_number(zone.berries)}** {currency(2)} et 1 item "
              f"(boss : {format_number(zone.berries * zones.BOSS_BERRIES)} et {zones.BOSS_ITEMS} items)\n"
              f"Combat rejoué : {format_number(zone.berries * zones.REPLAY_BERRIES_PCT // 100)} et 1 item, "
              f"encore {state.replays}/{zones.REPLAY_WINS} fois aujourd'hui\n"
              f"{_odds_line(zone.drops)}",
        inline=False,
    )
    boss = animals.get(zone.boss)
    if boss is not None:
        embed.insert_field_at(0, name=f"👑 {boss.name}", value=boss_line((boss.scientific_name,)), inline=False)
        if boss.image_url:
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
                ability = ability_of(a)
                lines.append(
                    f"{profile_of(a).emoji} **{a.name}** · {power_emoji()} {power(r, a)}"
                    + (f" · rang {rank}" if (rank := rank_of(r, a)) > 1 else "")
                    + (" · 🧭 en aventure" if adventures.is_away(r) else "")
                    + (f" · {format_appeal(r.appeal)}" if detailed else "")
                    + (f" · ✨ {ability.label}" if ability and not detailed else "")
                    + (f"\n  {format_stats(r, a)}" if detailed else "")
                    + (f"\n  {ability_text(ability, ability_level(r, a))}" if ability and detailed else "")
                    + ("".join(f"\n  {format_item(i, RARITY_LABEL)}" for i in held.get(r.id, [])) if detailed else "")
                )
        kept = teams.fitting(team, held, size)
        description = "\n".join(lines)
        limit = 3500 if detailed else 1800
        if len(description) > limit:
            description = description[:limit - 50] + f"\n… Tous les exemplaires dans {PREFIX}camp."
        embed = discord.Embed(
            title=f"⚔️ Équipe de {member.display_name} · {used}/{size} places",
            description=description, color=discord.Color.dark_red(),
        )
        warnings = []
        if idle_mythics:
            warnings.append("Un seul item mythique fonctionne par équipe : le premier (avant d'abord).")
        if twice := teams.repeated_warning(team):
            warnings.append(twice)
        if len(kept) != len(team):
            warnings.append("Certaines créatures ne tiennent pas dans l’équipe de combat.")
        if any(adventures.is_away(r) for r, _ in team):
            warnings.append("Pas de combat tant qu'un membre de l'équipe est en aventure.")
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
            text=f"{PREFIX}team add <créature> [avant|arrière] · {PREFIX}team remove <créature> · "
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
                f"Ton équipe est complète ({change.size} place{'s' if change.size > 1 else ''}, plus dans `{PREFIX}shop`). "
                f"Retire d'abord une créature avec `{PREFIX}team remove`."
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
            state = await zones.progress(session, gid, ctx.author.id)
            animals = await zones.zone_animals(session)
        if number is None:
            number = zones.place(min(state.won + 1, zones.LAST_LEVEL))[0]
        if not 1 <= number <= len(zones.ZONES):
            await ctx.send(f"Il y a {len(zones.ZONES)} zones : `{PREFIX}zones 1` à `{PREFIX}zones {len(zones.ZONES)}`.")
            return
        embed = zone_embed(number, state, animals)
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
                await ctx.send(f"Ton équipe est vide : `{PREFIX}team add <créature>`.")
                return
            if away := await adventures.away_team(session, gid, ctx.author.id):
                refusal = adventures.away_text(away, f"{PREFIX}adventure")  # before the rollback forgets them
                await session.rollback()
                await ctx.send(refusal)
                return
            state = await zones.progress(session, gid, ctx.author.id)
            if level is None:
                level = min(state.won + 1, zones.LAST_LEVEL)
            outcome = await zones.fight(session, gid, ctx.author.id, team, level)
        if outcome is None:
            await ctx.send(f"{closed_text(level, state)} (`{PREFIX}zones`)")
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

    @items.command(name="all", aliases=["tous", "tout", "liste", "catalogue"])
    async def items_all(self, ctx: commands.Context):
        async with SessionLocal() as session:
            gid = await self._scope(session, ctx)
            if gid is None:
                return
            owned = await items_of(session, gid, ctx.author.id)
        await send_pages(ctx, catalogue_pages(owned))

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
