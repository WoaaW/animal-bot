"""The private-to-its-owner controls of world 2's camp (prefix !camp), whose
adventure page (adventure_pages.py) !adventure opens directly.

Navigation edits one message. Only rolls (their usual public rescue cards) and
fights (their account) post in the channel.
Every write delegates to the existing game services, not to the UI's snapshots.
"""
import asyncio
import math

import discord
from discord.ext import commands
from sqlalchemy import func, select

from .. import adventures, teams, worlds, zones
from ..bestiary import ability_of, ability_text
from ..combat import BACK, FRONT, ROW_LABEL, team_slots
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import currency, get_status
from ..emojis import plain
from ..items import ITEM, ITEM_RARITIES, ITEMS_PER_ANIMAL, equip, equipped_on, item_effect, item_name, item_option, items_of, unequip
from ..models import Animal, Item, Rescue
from ..ranks import progress_text, raise_rank, rank_plans
from ..stats import STATS, ability_level, format_value, has_stats, power, power_emoji, profile_of, rank_of, stat_of
from .adventure_pages import CREATURES_MENU, AdventurePages
from .fight_display import by_row
from .fights import boss_line, catalogue_pages, closed_text, result_lines, show_fight, tries_text, zone_embed
from .ranks import CHANGED, rank_embed
from .world_guide import guide_embed
from .rolls import RARITY_COLOR, RARITY_LABEL, _fold, color_of, credit_of, format_appeal, format_number, label_of, species_of

PAGE_SIZE = 8
CHOICES = 25  # options a select menu holds
COLOR = discord.Color.dark_green()


def page_slice(rows, index, size=PAGE_SIZE):
    """Clamp the page after inventory changes; an empty list has one page."""
    count = max(1, math.ceil(len(rows) / size))
    index = min(max(0, index), count - 1)
    return rows[index * size:(index + 1) * size], index, count


def copy_line(rescue, animal):
    ability = ability_of(animal)
    return (
        f"{profile_of(animal).emoji} **{animal.name}** · {power_emoji()} {power(rescue, animal)}"
        f" · {label_of(animal)}"
        + (f" · ✨ {ability.label}" if ability else "")
        + (f" · rang {rank}" if (rank := rank_of(rescue, animal)) > 1 else "")
        + (f" · {ROW_LABEL[rescue.team]}" if rescue.team in ROW_LABEL else "")
        + (" · 🧭 en aventure" if adventures.is_away(rescue) else "")
    )


def copy_option(rescue, animal):
    """A copy in a select menu: its profile as the icon, its ability first
    below the name (phones cut the end)."""
    profile, ability = profile_of(animal), ability_of(animal)
    rank = rank_of(rescue, animal)
    details = [f"Rang {rank}" if rank > 1 else None, ability and ability.label, profile.label, label_of(animal)]
    return discord.SelectOption(label=f"{animal.name} · {plain(power_emoji())} {power(rescue, animal)}"[:100], value=str(rescue.id),
                                emoji=profile.emoji, description=" · ".join(filter(None, details))[:100])


def pick_page(ticked, others, index):
    """A menu where what's in place is ticked: `ticked` on every page, so that
    validating never drops one that isn't shown, then a part of the others."""
    shown, index, count = page_slice(others, index, CHOICES - len(ticked))
    return [*ticked, *shown], index, count


def animal_card(rescue, animal, held, expanded=False, plan=None):
    """One exact copy, with raw statistics only on demand."""
    profile = profile_of(animal)
    embed = discord.Embed(
        title=animal.name,
        description=f"*{species_of(animal)}* · {label_of(animal)} · {format_appeal(rescue.appeal)}\n"
                    f"{profile.emoji} {profile.label} · {power_emoji()} {power(rescue, animal)}",
        color=color_of(animal),
    )
    if animal.image_url:
        embed.set_thumbnail(url=animal.image_url)
    embed.add_field(name="Équipe", value=ROW_LABEL.get(rescue.team, "Hors équipe")
                    + (f"\n🧭 En aventure, retour <t:{rescue.away_until}:R>" if adventures.is_away(rescue) else ""), inline=True)
    if plan:
        embed.add_field(name="Rang", value=progress_text(plan, command=False), inline=True)
    if ability := ability_of(animal):
        embed.add_field(name="Capacité", value=ability_text(ability, ability_level(rescue, animal)), inline=False)
    embed.add_field(name="Équipements", value="\n".join(item_name(i) for i in held) or "Aucun", inline=False)
    if expanded:
        for stat in STATS:
            embed.add_field(name=f"{stat.emoji} {stat.label}", value=format_value(stat, stat_of(rescue, animal, stat.key)), inline=True)
        effects = [f"**{item_name(i)}** : {item_effect(i)}" for i in held if i.kind in ITEM]
        if effects:
            embed.add_field(name="Effets des équipements", value="\n".join(effects)[:1024], inline=False)
    embed.set_footer(text=" · ".join(filter(None, (f"Exemplaire #{rescue.id}", credit_of(animal)))))
    return embed


class SearchModal(discord.ui.Modal, title="Filtrer la liste"):
    query = discord.ui.TextInput(label="Nom ou mot-clé", placeholder="Nom, capacité, famille, rareté…", required=False, max_length=100)

    def __init__(self, view):
        super().__init__(timeout=180)
        self.camp = view
        self.revision = view.revision
        self.query.default = view.query

    async def on_submit(self, interaction):
        async def apply():
            self.camp.query = str(self.query.value).strip()
            self.camp.index = 0

        await self.camp.run(interaction, self.revision, apply, modal=True)


class CampView(AdventurePages, discord.ui.View):
    def __init__(self, ctx: commands.Context, scope: int, world: int):
        super().__init__(timeout=300)
        self.ctx = ctx
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.scope = scope
        self.world = world
        self.page = "home"
        self.index = 0
        self.item_index = 0  # the page of an animal's items menu
        self.selected = None
        self.zone = None  # the zone shown; None for the player's own
        self.origin = "team"
        self.expanded = False
        self.notice = ""
        self.query = ""
        self.revision = 0
        self.message = None
        self.watched = self.revealing = None  # the fight being shown, and what tells its end here
        self.lock = asyncio.Lock()

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
            await interaction.response.send_message(
                f"Ce campement n'est pas à toi. Ouvre le tien avec {PREFIX}camp.", ephemeral=True
            )
            return False
        return True

    async def run(self, interaction, revision, action, *, modal=False):
        # A double click on an old screen must never spend a second roll.
        await interaction.response.defer(ephemeral=modal, thinking=modal)
        async with self.lock:
            if interaction.user.id != self.owner_id or interaction.guild_id != self.guild_id:
                await interaction.followup.send("Ce campement n'est pas à toi.", ephemeral=True)
                return
            if self.is_finished() or revision != self.revision:
                await interaction.followup.send("Ce menu avait changé : rien n'a été fait.", ephemeral=True)
                # Draw it again: if its last update never reached Discord, the
                # screen still has the old buttons and would stay stuck.
                if not self.is_finished():
                    await self.show(interaction, modal)
                return
            if await worlds.scope(self.guild_id, self.owner_id) != self.scope:
                await interaction.followup.send("Ce campement appartient à un autre monde.", ephemeral=True)
                return
            self.notice = ""
            await action()
            await self.show(interaction, modal)

    async def show(self, interaction, modal):
        embed = await self.render()
        if modal:
            await self.message.edit(embed=embed, view=self, allowed_mentions=discord.AllowedMentions.none())
            await interaction.delete_original_response()
        else:
            await interaction.edit_original_response(embed=embed, view=self, allowed_mentions=discord.AllowedMentions.none())

    def button(self, label, action, *, row=1, style=discord.ButtonStyle.secondary, disabled=False, emoji=None):
        button = discord.ui.Button(label=label, row=row, style=style, disabled=disabled, emoji=emoji)
        revision = self.revision

        async def callback(interaction):
            await self.run(interaction, revision, action)

        button.callback = callback
        self.add_item(button)

    def choose(self, options, action, placeholder, *, row=2, most=None):
        """A menu for one option; with `most`, for up to that many, and
        `action` then gets the list (empty if all are unticked)."""
        if not options:
            return
        menu = discord.ui.Select(placeholder=placeholder, options=options, row=row)
        if most is not None:
            menu.min_values, menu.max_values = 0, min(most, len(options))
        revision = self.revision

        async def callback(interaction):
            value = int(menu.values[0]) if most is None else [int(v) for v in menu.values]

            async def selected():
                await action(value)

            await self.run(interaction, revision, selected)

        menu.callback = callback
        self.add_item(menu)

    async def go(self, page):
        self.page, self.index, self.expanded = page, 0, False
        self.selected = self.zone = None
        self.query = ""

    def search_button(self):
        button = discord.ui.Button(label="Rechercher", emoji="🔎", row=1, style=discord.ButtonStyle.secondary)
        revision = self.revision

        async def callback(interaction):
            if revision != self.revision or self.is_finished():
                # Refused and redrawn by run (a modal can't open after that).
                await self.run(interaction, revision, self.refresh)
                return
            await interaction.response.send_modal(SearchModal(self))

        button.callback = callback
        self.add_item(button)
        if self.query:
            self.button("Effacer le filtre", self.clear_filter, row=1)

    async def clear_filter(self):
        self.query, self.index = "", 0

    async def back_to_origin(self):
        self.page, self.selected, self.expanded = self.origin, None, False

    def nav(self):
        for page, label, emoji in (
            ("home", "Camp", "🏕️"), ("zones", "Zones", "🗺️"), ("team", "Équipe", "🐾"),
            ("items", "Sac", "🎒"), ("collection", "Bestiaire", "📖"),
        ):
            self.button(label, lambda p=page: self.go(p), row=0, emoji=emoji,
                        style=discord.ButtonStyle.primary if page == self.page else discord.ButtonStyle.secondary,
                        disabled=page == self.page)

    def pagination(self, count, row=3, name="index", menu=None):
        """The buttons turning the page. `menu`: their labels when they only
        turn a select menu's: closed, it looks the same on every page, so they
        say what they turn, with the page between them."""
        index = getattr(self, name)
        before, after = menu or ("Précédent", "Suivant")

        async def move(delta):
            setattr(self, name, index + delta)

        if count > 1:
            self.button(before, lambda: move(-1), row=row, disabled=index == 0, emoji="◀️" if menu else None)
            if menu:
                self.button(f"Menu : page {index + 1}/{count}", self.refresh, row=row, disabled=True)
            self.button(after, lambda: move(1), row=row, disabled=index >= count - 1, emoji="▶️" if menu else None)

    async def owned(self, session, rescue_id=None):
        stmt = (
            select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
            .where(Rescue.guild_id == self.scope, Rescue.user_id == self.owner_id,
                   Animal.world == self.world)
        )
        if rescue_id is not None:
            stmt = stmt.where(Rescue.id == rescue_id)
        rows = [(r, a) for r, a in (await session.execute(stmt)).all()]
        return sorted(rows, key=lambda ra: (-power(*ra), ra[1].name, ra[0].id))

    async def open_animal(self, rescue_id):
        self.origin = self.page
        self.page = "animal"
        self.selected, self.expanded, self.item_index = rescue_id, False, 0

    async def open_item(self, item_id):
        self.page, self.selected, self.expanded = "item", item_id, False

    async def toggle_details(self):
        self.expanded = not self.expanded

    async def home(self, session):
        status = await get_status(session, self.scope, self.owner_id)
        adventure = await adventures.current(session, self.scope, self.owner_id)
        count = await session.scalar(
            select(func.count(func.distinct(Rescue.animal_id))).join(Animal, Animal.id == Rescue.animal_id)
            .where(Rescue.guild_id == self.scope, Rescue.user_id == self.owner_id,
                   Animal.world == self.world, ~Animal.boss)
        )
        total = await session.scalar(select(func.count(Animal.id)).where(Animal.world == self.world, ~Animal.boss))
        won, replays, tries = await zones.progress(session, self.scope, self.owner_id)
        team = await teams.team_of(session, self.scope, self.owner_id)
        following = zones.code(won + 1) if won < zones.LAST_LEVEL else None
        ready = (
            "🐾 forme ton équipe" if not team
            else f"prochain **{following}** ({tries_text(tries)})" if following else "toutes les zones vaincues 👑"
        ) + f" · {replays}/{zones.REPLAY_WINS} rejoués avec butin"
        rolls = f"{status.rolls_left}/{status.max_rolls}" + (f" (+{status.bonus_rolls} bonus)" if status.bonus_rolls else "")
        embed = discord.Embed(title=f"🏕️ {worlds.WORLD[self.world].name} — Campement",
                              description=f"Bienvenue, **{self.ctx.author.display_name}** !", color=COLOR)
        embed.add_field(name=currency(self.world), value=format_number(status.points), inline=True)
        embed.add_field(name="Créatures", value=f"{count}/{total} espèces", inline=True)
        embed.add_field(name="Tes activités", value=f"🎲 Rolls : **{rolls}**\n"
                        f"👐 Claims : {status.claims}/{status.max_claims}"
                        + (f" (+{status.bonus_claims} bonus)" if status.bonus_claims else "")
                        + f"\n⚔️ Combats : {ready}\n🧭 Aventure : {adventures.summary(adventure)}",
                        inline=False)
        self.button("Roll ×1", self.roll, emoji="🎲", style=discord.ButtonStyle.primary,
                    disabled=status.rolls_left <= 0 and status.bonus_rolls <= 0)
        self.button("Aventure", self.open_adventure, emoji="🧭",
                    style=discord.ButtonStyle.secondary if adventures.state(adventure) == "away" else discord.ButtonStyle.success)
        self.button("Actualiser", self.refresh, emoji="🔄")
        if guide_embed(self.world) is not None:
            self.button("Guide", lambda: self.go("guide"), emoji="📜")
        return embed

    async def guide(self, session):
        self.button("Retour", lambda: self.go("home"))
        return guide_embed(self.world)

    async def refresh(self):
        pass

    async def roll(self):
        # Keep normal rescue cards public, including wishes, claims and protection.
        cog = self.ctx.bot.get_cog("Rolls")
        if cog is None:
            self.notice = "Les rolls sont momentanément indisponibles."
            return
        await cog._roll(self.ctx, count=1, expected_scope=self.scope)
        self.notice = "Le résultat est dans le salon."

    async def team_page(self, session):
        team = await teams.team_of(session, self.scope, self.owner_id)
        size = await teams.team_size(session, self.scope, self.owner_id)
        held = await equipped_on(session, [r.id for r, _ in team])
        kinds = [tuple(i.kind for i in held.get(r.id, [])) for r, _ in team]
        used = team_slots(kinds)
        kept = teams.fitting(team, held, size)
        embed = discord.Embed(title=f"🐾 Ton équipe · {used}/{size} places", color=COLOR, description="\n".join(
            copy_line(r, a) for r, a in team) or "Ton équipe est vide : compose-la dans le menu ci-dessous.")
        if len(kept) != len(team):
            embed.add_field(name="Attention", value="Certaines créatures ne tiennent pas dans l'équipe de combat.", inline=False)
        if twice := teams.repeated_warning(team):
            embed.add_field(name="Attention", value=twice, inline=False)
        if any(adventures.is_away(r) for r, _ in team):
            embed.add_field(name="Attention", value="Pas de combat tant qu'un membre de l'équipe est en aventure.", inline=False)
        self.search_button()
        self.choose([copy_option(r, a) for r, a in team], self.open_animal, "Voir un combattant : items, rang, placement")

        # Everyone the player has, the team ticked. Copies exactly alike take
        # one line: once one is in the team, the next one shows up.
        members = {r.id for r, _ in team}
        rows = [(r, a) for r, a in await self.owned(session) if r.id not in members]
        if self.query:
            rows = self.matching(rows, self.query)
        worn = await equipped_on(session, [r.id for r, _ in rows])
        alike = {}
        for r, a in rows:
            alike.setdefault((a.id, r.appeal, r.absorbed, adventures.is_away(r), *(i.id for i in worn.get(r.id, []))), []).append((r, a))
        others = [same[0] for same in alike.values()]
        counts = {same[0][0].id: len(same) for same in alike.values()}
        shown, self.index, count = pick_page(team, others, self.index)
        options = []
        for r, a in shown:
            option = copy_option(r, a)
            option.default = r.id in members
            state = ROW_LABEL.get(r.team), "🧭 en aventure" if adventures.is_away(r) else None
            option.description = " · ".join(filter(None, (*state, option.description)))[:100]
            if counts.get(r.id, 1) > 1:
                option.label = f"{option.label[:94]} · ×{counts[r.id]}"
            options.append(option)
        self.choose(options, self.compose_team, f"Composer l'équipe (jusqu'à {size})", row=3, most=max(size, len(team)))
        self.pagination(count, row=4, menu=CREATURES_MENU)
        embed.set_footer(text=(f"Menu filtré sur « {self.query} » · " if self.query else "")
                         + "Coche ou décoche tes combattants dans le dernier menu.")
        return embed

    async def compose_team(self, ids):
        async with SessionLocal() as session:
            failure = await teams.set_team(session, self.scope, self.owner_id, ids)
            if failure is None:
                await session.commit()
                self.notice = "✅ Équipe mise à jour." if ids else "✅ Équipe vidée."
            else:
                await session.rollback()
                self.notice = {
                    "unknown": "Une de ces créatures n'est plus dans ta réserve.",
                    "full": "Ça ne tient pas dans ton équipe : retire d'abord quelqu'un. Un porteur de "
                            f"{ITEM['carbonifere'].label} prend deux places.",
                }[failure]

    @staticmethod
    def matching(rows, query):
        """The copies whose name, family, ability, rarity or number hold the search."""
        needle = _fold(query)
        return [(r, a) for r, a in rows if needle in _fold(
            f"{a.name} {species_of(a)} {label_of(a)} "
            f"{ability.label if (ability := ability_of(a)) else ''} #{r.id}")]

    async def collection(self, session):
        rows = await self.owned(session)
        if self.query:
            rows = self.matching(rows, self.query)
        shown, self.index, count = page_slice(rows, self.index)
        empty = "Aucune créature trouvée." if self.query else "Sauve une créature avec un roll pour commencer."
        embed = discord.Embed(title=f"📖 Ton bestiaire · {len(rows)} exemplaires",
                              description="\n".join(copy_line(r, a) for r, a in shown) or empty, color=COLOR)
        self.search_button()
        self.button("Rangs", lambda: self.go("ranks"), emoji="🎖️")
        embed.set_footer(text=f"Page {self.index + 1}/{count} · Du plus puissant au moins puissant.")
        self.choose([copy_option(r, a) for r, a in shown], self.open_animal, "Inspecter une créature")
        self.pagination(count)
        return embed

    async def animal(self, session):
        rows = await self.owned(session, self.selected)
        if not rows:
            await self.back_to_origin()
            self.notice = "Cet exemplaire n'est plus dans ta réserve."
            return None
        r, a = rows[0]
        held = (await equipped_on(session, [r.id])).get(r.id, [])
        self.button("Retour", self.back_to_origin, row=1)
        self.button("Vue simple" if self.expanded else "Statistiques", self.toggle_details, row=1, emoji="📊")
        if not r.team:
            self.button("Ajouter à l'équipe", lambda: self.change_team(None), row=1, style=discord.ButtonStyle.success)
        else:
            self.button("Déplacer à l'arrière" if r.team == FRONT else "Déplacer à l'avant",
                        lambda: self.change_team(BACK if r.team == FRONT else FRONT), row=1)
            self.button("Retirer", self.remove_animal, row=1, style=discord.ButtonStyle.danger)
        plan = await self.rank_plan(session, a.id)
        if plan and plan.need:
            self.button(f"Rang {plan.rank + 1} · {plan.count}", self.open_rank, row=1, emoji="🎖️",
                        style=discord.ButtonStyle.success if plan.ready else discord.ButtonStyle.secondary)
        await self.items_menu(session, held)
        return animal_card(r, a, held, self.expanded, plan)

    async def items_menu(self, session, held):
        """Every item of the player, those the animal holds ticked, then the
        bag's, the rarest first, then those others hold. The same item in
        several copies takes one line."""
        rarity = {r: i for i, r in enumerate(ITEM_RARITIES)}
        owned = sorted(await items_of(session, self.scope, self.owner_id),
                       key=lambda i: (i.rescue_id is not None, -rarity.get(i.rarity, 0), item_option(i)[0], i.id))
        mine = {(i.kind, i.ability) for i in held}
        alike = {}
        for item in owned:
            if (item.kind, item.ability) not in mine:
                alike.setdefault((item.kind, item.ability), []).append(item)
        others = [same[0] for same in alike.values()]
        holders = dict((await session.execute(
            select(Rescue.id, Animal.name).join(Animal, Animal.id == Rescue.animal_id)
            .where(Rescue.id.in_({i.rescue_id for i in others if i.rescue_id}))
        )).tuples().all())
        shown, self.item_index, count = pick_page(held, others, self.item_index)
        options = []
        for item in shown:
            label, icon = item_option(item)
            spare = sum(i.rescue_id is None for i in alike.get((item.kind, item.ability), []))
            details = f"Porté par {holders[item.rescue_id]}" if item.rescue_id in holders else None, RARITY_LABEL[item.rarity], plain(item_effect(item))
            text = " · ".join(filter(None, details))
            options.append(discord.SelectOption(
                label=f"{label[:94]}" + (f" · ×{spare}" if spare > 1 else ""), value=str(item.id), emoji=icon,
                description=text if len(text) <= 100 else text[:99] + "…", default=item in held))
        self.choose(options, self.dress, f"Choisir ses items (jusqu'à {ITEMS_PER_ANIMAL})", most=ITEMS_PER_ANIMAL)
        self.pagination(count, name="item_index", menu=("Items précédents", "Items suivants"))

    async def dress(self, ids):
        async with SessionLocal() as session:
            failure = await teams.set_items(session, self.scope, self.owner_id, self.selected, ids)
            if failure is None:
                await session.commit()
                team = await teams.team_of(session, self.scope, self.owner_id)
                held = await equipped_on(session, [r.id for r, _ in team])
                size = await teams.team_size(session, self.scope, self.owner_id)
                self.notice = "✅ Items mis à jour." if ids else "✅ Items remis dans le sac."
                if len(teams.fitting(team, held, size)) != len(team):
                    self.notice += f"\n⚠️ {ITEM['carbonifere'].label} prend deux places : ton équipe ne tient plus en entier."
            else:
                await session.rollback()
                self.notice = {
                    "unknown": "Cette créature ou un de ces items n'est plus à toi.",
                    "twice": "Une créature ne peut pas porter deux fois le même item.",
                    "full": f"Une créature porte {ITEMS_PER_ANIMAL} items au plus.",
                }[failure]

    async def rank_plan(self, session, animal_id):
        """Where the copy shown is with its rank (bot/ranks.py)."""
        return next(iter(await rank_plans(session, self.scope, self.owner_id, animal_id, self.selected)), None)

    async def open_rank(self):
        self.page = "rank"

    async def rank(self, session):
        rows = await self.owned(session, self.selected)
        plan = await self.rank_plan(session, rows[0][1].id) if rows else None
        if plan is None:
            await self.back_to_origin()
            self.notice = "Cet exemplaire n'est plus dans ta réserve."
            return None

        async def confirm():
            async with SessionLocal() as writing:
                done = await raise_rank(writing, self.scope, self.owner_id, plan.animal.id, plan.target.id, plan.seen)
                if done is None:
                    await writing.rollback()
                    self.notice = CHANGED
                else:
                    await writing.commit()
                    self.notice = f"🎉 {plan.animal.name} passe au rang {done.rank + 1} !"

        self.button("Retour", self.back_to_origin if self.origin == "ranks" else self.back_to_animal, row=1)
        if plan.need:
            self.button(f"Monter au rang {plan.rank + 1}", confirm, row=1, emoji="🎖️",
                        style=discord.ButtonStyle.success, disabled=not plan.ready)
        return rank_embed(plan)

    async def back_to_animal(self):
        self.page = "animal"

    async def ranks(self, session):
        """The creatures whose rank moves: those ready first."""
        plans = await rank_plans(session, self.scope, self.owner_id)
        mastery = sum(p.best - 1 for p in plans)
        plans = [p for p in plans if p.have or p.rank > 1]
        shown, self.index, count = page_slice(plans, self.index)
        embed = discord.Embed(title=f"🎖️ Rangs · {sum(p.ready for p in plans)} prêt{'s' * (sum(p.ready for p in plans) > 1)} à monter", description="\n".join(
            f"{'✅' if p.ready else '▫️'} **{p.animal.name}** · rang {p.rank}" + (f" · {p.count}" if p.need else " (max)")
            for p in shown
        ) or "Sauve plusieurs exemplaires d'une créature : tu pourras les sacrifier pour monter le meilleur.", color=COLOR)
        embed.add_field(name="🧭 Maîtrise", inline=False, value=(
            f"**{adventures.format_mastery(mastery)}** de butin d'aventure, "
            f"{adventures.format_mastery(1)} par rang gagné par une créature."))
        embed.set_footer(text=f"Page {self.index + 1}/{count} · Sélectionne une créature pour voir ce que son rang apporte.")

        async def pick(rescue_id):
            self.origin, self.page, self.selected = "ranks", "rank", rescue_id

        self.button("Retour", lambda: self.go("collection"))
        self.choose([
            discord.SelectOption(
                label=p.animal.name[:100], value=str(p.target.id), emoji=profile_of(p.animal).emoji,
                description=f"Rang {p.rank}" + (f" · {p.count}" if p.need else " (max)"))
            for p in shown
        ], pick, "Choisir une créature")
        self.pagination(count)
        return embed

    async def change_team(self, row):
        async with SessionLocal() as session:
            change = await teams.add_to_team(session, self.scope, self.owner_id, lambda a: True, row,
                                             copy_id=self.selected)
            if change.failure is None:
                await session.commit()
                self.notice = f"✅ {change.animal.name} : {ROW_LABEL[change.row]}."
            else:
                await session.rollback()
                self.notice = {
                    "unknown": "Cette créature n'est plus dans ta réserve.",
                    "full": "Ton équipe est complète.",
                    "back_full": "La rangée arrière est complète.",
                    "already": "Cette créature est déjà à cette place.",
                }.get(change.failure, "Impossible de modifier l'équipe.")

    async def remove_animal(self):
        async with SessionLocal() as session:
            removed = await teams.remove_from_team(session, self.scope, self.owner_id, lambda a: True,
                                                   copy_id=self.selected)
            if removed is not None:
                await session.commit()
                self.notice = f"✅ {removed.name} a quitté l'équipe."
            else:
                await session.rollback()
                self.notice = "Cette créature n'est plus dans ton équipe."

    async def items(self, session):
        owned = await items_of(session, self.scope, self.owner_id)
        rank = {r: i for i, r in enumerate(ITEM_RARITIES)}
        owned.sort(key=lambda i: (i.rescue_id is None, -rank.get(i.rarity, 0), i.id))
        if self.query:
            needle = _fold(self.query)
            owned = [i for i in owned if needle in _fold(f"{plain(item_name(i))} {RARITY_LABEL[i.rarity]} #{i.id}")]
        shown, self.index, count = page_slice(owned, self.index)
        self.search_button()
        self.button("Tous les items", lambda: self.go("catalogue"), emoji="📜")
        worn = sum(i.rescue_id is not None for i in owned)
        embed = discord.Embed(title=f"🎒 Ton inventaire · {len(owned)} objets",
                              description="\n".join(
                                  f"{item_name(i)} · {RARITY_LABEL[i.rarity]}" + (" · Équipé" if i.rescue_id else "")
                                  for i in shown
                              ) or ("Aucun objet trouvé." if self.query else "Gagne des combats pour trouver des équipements."), color=COLOR)
        embed.add_field(name="Équipés / dans le sac", value=f"{worn} / {len(owned) - worn}")
        embed.set_footer(text=f"Page {self.index + 1}/{count} · Sélectionne un objet pour voir son effet.")
        options = []
        for i in shown:
            label, icon = item_option(i)
            options.append(discord.SelectOption(
                label=label, emoji=icon, value=str(i.id),
                description=f"#{i.id} · {RARITY_LABEL[i.rarity]}" + (" · Équipé" if i.rescue_id else "")))
        self.choose(options, self.open_item, "Inspecter un équipement")
        self.pagination(count)
        return embed

    async def catalogue(self, session):
        """Every item of the game, those the player has ticked."""
        pages = catalogue_pages(await items_of(session, self.scope, self.owner_id))
        self.index = min(max(0, self.index), len(pages) - 1)
        self.button("Retour au sac", lambda: self.go("items"))
        self.pagination(len(pages))
        return pages[self.index]

    async def selected_item(self, session):
        item = await session.get(Item, self.selected) if self.selected is not None else None
        return item if item and item.guild_id == self.scope and item.user_id == self.owner_id else None

    async def item(self, session):
        item = await self.selected_item(session)
        if item is None:
            await self.go("items")
            self.notice = "Cet objet n'est plus dans ton inventaire."
            return None
        holder = await self.owned(session, item.rescue_id) if item.rescue_id is not None else []
        embed = discord.Embed(title=item_name(item), description=f"**{RARITY_LABEL[item.rarity]}**\n"
                              + (item_effect(item) or "Effet inconnu."), color=RARITY_COLOR[item.rarity])
        embed.add_field(name="Équipé sur", value=holder[0][1].name if holder else "Personne", inline=False)
        self.button("Retour", self.back_to_items)
        self.button("Équiper sur un combattant", self.pick_holder, style=discord.ButtonStyle.primary)
        if item.rescue_id is not None:
            self.button("Retirer l'objet", self.remove_item)
        return embed

    async def back_to_items(self):
        self.page, self.selected, self.expanded = "items", None, False

    async def pick_holder(self):
        self.page, self.index = "equip", 0

    async def equip_page(self, session):
        item = await self.selected_item(session)
        if item is None:
            await self.go("items")
            return None
        rows = await teams.team_of(session, self.scope, self.owner_id)
        shown, self.index, count = page_slice(rows, self.index)
        embed = discord.Embed(title=f"Équiper : {item_name(item)}",
                              description="\n".join(copy_line(r, a) for r, a in shown) or "Ton équipe est vide.", color=COLOR)
        embed.set_footer(text=f"Page {self.index + 1}/{count}")
        self.choose([copy_option(r, a) for r, a in shown], self.equip_item, "Choisir un combattant")
        self.button("Retour", self.back_to_item)
        self.pagination(count)
        return embed

    async def back_to_item(self):
        self.page, self.index = "item", 0

    async def equip_item(self, rescue_id):
        async with SessionLocal() as session:
            await teams.lock(session, self.scope, self.owner_id)
            active = await session.scalar(select(Rescue.id).where(
                Rescue.id == rescue_id, Rescue.guild_id == self.scope, Rescue.user_id == self.owner_id, Rescue.team > 0
            ))
            if active is not None and await equip(session, self.scope, self.owner_id, self.selected, rescue_id):
                await session.commit()
                self.notice = "✅ Équipement appliqué."
                await self.back_to_item()
            else:
                await session.rollback()
                self.notice = "Impossible : créature indisponible, déjà deux objets ou objet du même type."

    async def remove_item(self):
        async with SessionLocal() as session:
            done = await unequip(session, self.scope, self.owner_id, self.selected)
            await session.commit()
        self.notice = "✅ Objet remis dans le sac." if done else "Cet objet n'est plus équipé."

    async def zones_page(self, session):
        state = await zones.progress(session, self.scope, self.owner_id)
        won = state.won
        animals = await zones.zone_animals(session)
        following = min(won + 1, zones.LAST_LEVEL)
        if self.zone is None:  # where the player is
            self.zone = zones.place(following)[0]
        embed = zone_embed(self.zone, state, animals)
        first = zones.level_of(self.zone, 1)
        if won + 1 >= first:
            self.button(f"Combat {zones.code(following)}", lambda: self.open_fight(following), emoji="⚔️",
                        style=discord.ButtonStyle.danger)
            self.choose([
                discord.SelectOption(label=f"{zones.code(n)} · {zones.enemies_text(n, animals)}"[:100], value=str(n),
                                     emoji="✅" if n <= won else "⚔️" if state.tries else "⏳")
                for n in range(first, min(first + zones.FIGHTS_PER_ZONE, won + 2, zones.LAST_LEVEL + 1))
            ], self.open_fight, "Choisir un combat")

        async def move(delta):
            self.zone += delta

        self.button("Zone précédente", lambda: move(-1), row=3, disabled=self.zone == 1)
        self.button("Zone suivante", lambda: move(1), row=3, disabled=self.zone == len(zones.ZONES))
        return embed

    async def open_fight(self, level):
        self.page, self.selected = "fight", level

    async def back_to_zones(self):
        self.page, self.zone, self.selected = "zones", zones.place(self.selected)[0], None

    async def fight_page(self, session):
        level = self.selected
        state = await zones.progress(session, self.scope, self.owner_id)
        won, replays, tries = state
        animals = await zones.zone_animals(session)
        team = await teams.team_of(session, self.scope, self.owner_id)
        zone = zones.zone_of(level)
        enemies = zones.enemies_of(level, animals)
        embed = discord.Embed(
            title=f"{zone.emoji} Combat {zones.code(level)}" + (" · Boss" if zones.is_boss(level) else ""),
            description="\n".join(by_row(enemies, {
                id(e): f"{'👑 ' if e.boss else ''}{e.emoji} **{e.name}** · {format_number(e.max_hp)} PV" for e in enemies
            })), color=COLOR)
        main = next((e for e in enemies if e.boss), enemies[0])
        if main.image:
            embed.set_thumbnail(url=main.image)
        if main.boss:
            embed.add_field(name="Sa capacité", value=boss_line(main.abilities), inline=False)
        embed.add_field(name="Ton équipe", value=" · ".join(a.name for _, a in team)[:1024] or "Vide : forme-la d'abord.",
                        inline=False)
        if len(enemies) > 1:
            embed.set_footer(text="Ton équipe attaque au hasard, l'avant d'abord." if any(e.row == BACK for e in enemies)
                             else "Ton équipe attaque au hasard.")
        away = [(r, a) for r, a in team if adventures.is_away(r)]
        if away:
            embed.add_field(name="Pas de combat pour l'instant", value=adventures.away_text(away, f"{PREFIX}adventure"), inline=False)
        if level == won + 1:
            embed.add_field(name="🎯 Essais", value=tries_text(tries) if tries else closed_text(level, state), inline=False)
        self.button("Combattre", self.fight, style=discord.ButtonStyle.danger, emoji="⚔️",
                    disabled=not team or bool(away) or not state.is_open(level))
        if level <= won and level < zones.LAST_LEVEL:
            self.button(f"Combat {zones.code(level + 1)}", lambda: self.open_fight(level + 1), emoji="➡️")
        self.button("Retour", self.back_to_zones)
        reward = (
            f"{format_number(zone.berries * (zones.BOSS_BERRIES if zones.is_boss(level) else 1))} {currency(self.world)} et "
            + (f"{zones.BOSS_ITEMS} items" if zones.is_boss(level) else "1 item")
            if level > won else
            f"{format_number(zone.berries * zones.REPLAY_BERRIES_PCT // 100)} {currency(self.world)} et 1 item "
            f"(encore {replays}/{zones.REPLAY_WINS} aujourd'hui)"
        )
        embed.add_field(name="🎁 Si tu gagnes", value=reward, inline=False)
        return embed

    async def fight(self):
        async with SessionLocal() as session:
            team = await teams.fighting_team(session, self.scope, self.owner_id)
            if not team:
                await session.rollback()
                self.notice = "Ton équipe est vide ou ne tient pas dans ses places."
                return
            if away := await adventures.away_team(session, self.scope, self.owner_id):
                self.notice = adventures.away_text(away, f"{PREFIX}adventure")  # before the rollback forgets them
                await session.rollback()
                return
            state = await zones.progress(session, self.scope, self.owner_id)
            outcome = await zones.fight(session, self.scope, self.owner_id, team, self.selected)
        if outcome is None:
            self.notice = closed_text(self.selected, state)
            return
        result = "\n".join(result_lines(outcome))
        try:
            self.watched = await show_fight(self.ctx, outcome)
        except discord.HTTPException:
            self.watched = None  # the fight counts: its result is in the menu anyway
        if self.watched is None:
            self.notice = result
            return
        self.page = "watching"  # the menu doesn't tell the end of a fight being shown
        self.revealing = asyncio.create_task(self.reveal(self.watched, result))

    async def watching(self, session):
        return discord.Embed(
            title=f"{zones.zone_of(self.selected).emoji} Combat {zones.code(self.selected)}", color=COLOR,
            description="⚔️ Ton combat se joue dans le salon. Le résultat s'affichera aussi ici à la fin.")

    async def reveal(self, watched, result):
        """The fight's end in the menu, unless its player has gone elsewhere."""
        await watched
        async with self.lock:
            if self.page != "watching" or self.watched is not watched or self.is_finished():
                return
            self.page, self.notice = "fight", result
            try:
                embed = await self.render()
                await self.message.edit(embed=embed, view=self, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass  # the next click draws the menu again

    async def render(self):
        # Each render invalidates callbacks from the preceding screen.
        self.revision += 1
        self.clear_items()
        self.nav()
        async with SessionLocal() as session:
            handler = {
                "home": self.home, "team": self.team_page, "collection": self.collection,
                "animal": self.animal, "items": self.items, "item": self.item, "catalogue": self.catalogue,
                "equip": self.equip_page, "rank": self.rank, "ranks": self.ranks, "zones": self.zones_page, "fight": self.fight_page, "guide": self.guide,
                "watching": self.watching,
                "adventure": self.adventure,
            }[self.page]
            embed = await handler(session)
        if embed is None:
            return await self.render()
        if self.notice:
            embed.add_field(name="Dernière action", value=self.notice[:1024], inline=False)
        return embed

    async def on_timeout(self):
        async with self.lock:
            for child in self.children:
                child.disabled = True
            if self.message is not None:
                try:
                    await self.message.edit(view=self)
                except discord.HTTPException:
                    pass


class Camp(commands.Cog):
    @commands.command(name="camp", aliases=["campement"], hidden=True)
    async def camp(self, ctx):
        await self._open(ctx, "home")

    @commands.command(name="adventure", aliases=["aventure", "adventures", "aventures", "adv"], hidden=True)
    async def adventure(self, ctx):
        await self._open(ctx, "adventure")

    async def _open(self, ctx, page):
        if ctx.guild is None:
            return
        async with SessionLocal() as session:
            scope = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
            world = await worlds.world_of(session, scope)
            if world not in worlds.WORLD or not has_stats(world):
                return
        view = CampView(ctx, scope, world)
        view.page = page
        view.message = await ctx.send(embed=await view.render(), view=view,
                                      allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Camp())
