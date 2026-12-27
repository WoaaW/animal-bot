"""The private-to-its-owner controls of the prehistoric camp (prefix !camp).

Navigation edits one message. Only rolls (their usual public rescue cards) and
fights (their account) post in the channel.
Every write delegates to the existing game services, not to the UI's snapshots.
"""
import asyncio
import math

import discord
from discord.ext import commands
from sqlalchemy import func, select

from .. import teams, worlds, zones
from ..combat import BACK, FRONT, ROW_LABEL, TRAIT, team_slots, team_traits, working_items
from ..config import PREFIX
from ..db import SessionLocal
from ..economy import CURRENCY_NAME, collect_reserve, get_reserve_status, get_status
from ..emojis import plain
from ..items import ITEM, ITEM_RARITIES, equip, equipped_on, item_name, item_option, items_of, unequip
from ..item_synergies import active_affinities, families_of, suggestions
from ..models import Animal, Item, Rescue
from ..stats import STATS, format_value, has_stats, power, power_emoji, profile_of
from .fights import _members, _traits_line, result_lines, show_fight, zone_embed
from .world_guide import guide_embed
from .rolls import RARITY_COLOR, RARITY_LABEL, _fold, format_appeal, format_number

PAGE_SIZE = 8
COLOR = discord.Color.dark_green()


def page_slice(rows, index, size=PAGE_SIZE):
    """Clamp the page after inventory changes; an empty list has one page."""
    count = max(1, math.ceil(len(rows) / size))
    index = min(max(0, index), count - 1)
    return rows[index * size:(index + 1) * size], index, count


def copy_line(rescue, animal):
    trait = TRAIT.get(animal.trait)
    return (
        f"{profile_of(animal).emoji} **{animal.name}** {format_appeal(rescue.appeal)}"
        f" · {RARITY_LABEL[animal.rarity]} · {power_emoji()} {power(rescue, animal)}"
        + (f" · {trait.emoji} {trait.label}" if trait else "")
        + (f" · {ROW_LABEL[rescue.team]}" if rescue.team in ROW_LABEL else "")
    )


def trait_gains(team, copy, held) -> dict[str, str]:
    """What adding `copy` to `team` would do to its traits, by the fight's own
    rules (species, engraved bones, mythics): trait → "✨ active Vif"."""
    def levels(members):
        working = working_items([tuple(i.kind for i in held.get(r.id, [])) for r, _ in members])
        effective = {r.id: [i for i in held.get(r.id, []) if i.kind in kinds]
                     for (r, _), kinds in zip(members, working)}
        return team_traits(_members(members, effective))

    before, after = levels(team), levels([*team, copy])
    gains = {}
    for key, level in after.items():
        old = before.get(key, 0)
        if level > old:
            verb = "✨ active" if not old else "⏫ double" if level == 2 * old else "⏫ renforce"
            gains[key] = f"{verb} {TRAIT[key].label}"
    return gains


def copy_option(rescue, animal, gains=None):
    """A copy in a select menu: its trait as the icon and first below the
    name (phones cut the end), with what it would bring to the team."""
    gains = dict(gains or {})
    trait = TRAIT.get(animal.trait)
    profile = profile_of(animal)
    first = gains.pop(trait.key, trait.label) if trait else None
    details = [first, *gains.values(), profile.label, RARITY_LABEL[animal.rarity], f"Puissance {power(rescue, animal)}"]
    return discord.SelectOption(label=f"{animal.name} {format_appeal(rescue.appeal)}"[:100], value=str(rescue.id),
                                emoji=(trait or profile).emoji, description=" · ".join(filter(None, details))[:100])


def animal_card(rescue, animal, held, expanded=False):
    """One exact copy, with raw statistics only on demand."""
    profile = profile_of(animal)
    trait = TRAIT.get(animal.trait)
    embed = discord.Embed(
        title=animal.name,
        description=f"{RARITY_LABEL[animal.rarity]} · {format_appeal(rescue.appeal)}\n"
                    f"{profile.emoji} {profile.label} · {power_emoji()} {power(rescue, animal)}",
        color=RARITY_COLOR[animal.rarity],
    )
    if animal.image_url:
        embed.set_thumbnail(url=animal.image_url)
    embed.add_field(name="Équipe", value=ROW_LABEL.get(rescue.team, "Hors équipe"), inline=True)
    embed.add_field(name="Trait", value=f"{trait.emoji} {trait.label}" if trait else "Aucun", inline=True)
    embed.add_field(name="Équipements", value="\n".join(item_name(i) for i in held) or "Aucun", inline=False)
    if expanded:
        for stat in STATS:
            embed.add_field(name=f"{stat.emoji} {stat.label}", value=format_value(stat, getattr(rescue, stat.key)), inline=True)
        if trait:
            embed.add_field(name="Effet du trait", value=trait.description, inline=False)
        effects = [f"**{item_name(i)}** : {ITEM[i.kind].description}" for i in held if i.kind in ITEM]
        if effects:
            embed.add_field(name="Effets des équipements", value="\n".join(effects)[:1024], inline=False)
    embed.set_footer(text=f"Exemplaire #{rescue.id} · La puissance est relative à la rareté.")
    return embed


class SearchModal(discord.ui.Modal, title="Filtrer la liste"):
    query = discord.ui.TextInput(label="Nom ou mot-clé", placeholder="Nom, trait, rareté…", required=False, max_length=100)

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


class CampView(discord.ui.View):
    def __init__(self, ctx: commands.Context, scope: int, world: int):
        super().__init__(timeout=300)
        self.ctx = ctx
        self.owner_id = ctx.author.id
        self.guild_id = ctx.guild.id
        self.scope = scope
        self.world = world
        self.page = "home"
        self.index = 0
        self.selected = None
        self.zone = None  # the zone shown; None for the player's own
        self.origin = "team"
        self.expanded = False
        self.notice = ""
        self.query = ""
        self.revision = 0
        self.message = None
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

    def choose(self, options, action, placeholder):
        if not options:
            return
        menu = discord.ui.Select(placeholder=placeholder, options=options, row=2)
        revision = self.revision

        async def callback(interaction):
            value = int(menu.values[0])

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
            ("items", "Sac", "🎒"), ("collection", "Animaux", "📖"),
        ):
            self.button(label, lambda p=page: self.go(p), row=0, emoji=emoji,
                        style=discord.ButtonStyle.primary if page == self.page else discord.ButtonStyle.secondary,
                        disabled=page == self.page)

    def pagination(self, count):
        async def move(delta):
            self.index += delta

        if count > 1:
            self.button("Précédent", lambda: move(-1), row=3, disabled=self.index == 0)
            self.button("Suivant", lambda: move(1), row=3, disabled=self.index >= count - 1)

    async def owned(self, session, rescue_id=None):
        stmt = (
            select(Rescue, Animal).join(Animal, Animal.id == Rescue.animal_id)
            .where(Rescue.guild_id == self.scope, Rescue.user_id == self.owner_id,
                   Animal.world == self.world)
            .order_by(Animal.name, Rescue.appeal.desc(), Rescue.id)
        )
        if rescue_id is not None:
            stmt = stmt.where(Rescue.id == rescue_id)
        return [(r, a) for r, a in (await session.execute(stmt)).all()]

    async def open_animal(self, rescue_id):
        self.origin = self.page
        self.page = "animal"
        self.selected, self.expanded = rescue_id, False

    async def open_item(self, item_id):
        self.page, self.selected, self.expanded = "item", item_id, False

    async def toggle_details(self):
        self.expanded = not self.expanded

    async def home(self, session):
        status = await get_status(session, self.scope, self.owner_id)
        reserve = await get_reserve_status(session, self.scope, self.owner_id)
        count = await session.scalar(
            select(func.count(func.distinct(Rescue.animal_id))).join(Animal, Animal.id == Rescue.animal_id)
            .where(Rescue.guild_id == self.scope, Rescue.user_id == self.owner_id,
                   Animal.world == self.world, ~Animal.boss)
        )
        total = await session.scalar(select(func.count(Animal.id)).where(Animal.world == self.world, ~Animal.boss))
        won, replays = await zones.progress(session, self.scope, self.owner_id)
        team = await teams.team_of(session, self.scope, self.owner_id)
        following = zones.code(won + 1) if won < zones.LAST_LEVEL else None
        ready = (
            "🐾 forme ton équipe" if not team
            else f"prochain **{following}**" if following else "toutes les zones vaincues 👑"
        ) + f" · {replays}/{zones.REPLAY_WINS} rejoués avec butin"
        rolls = f"{status.rolls_left}/{status.max_rolls}" + (f" (+{status.bonus_rolls} bonus)" if status.bonus_rolls else "")
        embed = discord.Embed(title=f"🏕️ {worlds.WORLD[self.world].name} — Campement",
                              description=f"Bienvenue, **{self.ctx.author.display_name}** !", color=COLOR)
        embed.add_field(name=CURRENCY_NAME, value=format_number(status.points), inline=True)
        embed.add_field(name="Collection", value=f"{count}/{total} espèces", inline=True)
        embed.add_field(name="Tes activités", value=f"🎲 Rolls : **{rolls}**\n"
                        f"👐 Claims : {status.claims}/{status.max_claims}"
                        + (f" (+{status.bonus_claims} bonus)" if status.bonus_claims else "")
                        + f"\n⚔️ Combats : {ready}\n🌿 Totems : {format_number(reserve.pending)} {CURRENCY_NAME} à récolter",
                        inline=False)
        self.button("Roll ×1", self.roll, emoji="🎲", style=discord.ButtonStyle.primary,
                    disabled=status.rolls_left <= 0 and status.bonus_rolls <= 0)
        self.button("Récolter", self.collect, emoji="🌿", style=discord.ButtonStyle.success,
                    disabled=reserve.pending <= 0)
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

    async def collect(self):
        async with SessionLocal() as session:
            paid = await collect_reserve(session, self.scope, self.owner_id)
            await session.commit()
        self.notice = f"🌿 +{format_number(paid)} {CURRENCY_NAME} récoltées."

    async def team_page(self, session):
        team = await teams.team_of(session, self.scope, self.owner_id)
        size = await teams.team_size(session, self.scope, self.owner_id)
        held = await equipped_on(session, [r.id for r, _ in team])
        kinds = [tuple(i.kind for i in held.get(r.id, [])) for r, _ in team]
        used = team_slots(kinds)
        kept = teams.fitting(team, held, size)
        shown, self.index, count = page_slice(team, self.index)
        lines = [copy_line(r, a) for r, a in shown]
        embed = discord.Embed(title=f"🐾 Ton équipe · {used}/{size} places",
                              description="\n".join(lines) or "Ton équipe est vide. Choisis un animal à ajouter.", color=COLOR)
        # Match the actual fighting team and its working mythic, not idle items.
        active = working_items([tuple(i.kind for i in held.get(r.id, [])) for r, _ in kept])
        effective = {r.id: [i for i in held.get(r.id, []) if i.kind in kinds]
                     for (r, _), kinds in zip(kept, active)}
        embed.add_field(name="Synergies actives", value=_traits_line(team_traits(_members(kept, effective)))[:1024], inline=False)
        affinities = active_affinities([(r.id, kinds) for (r, _), kinds in zip(kept, active)])
        if affinities:
            counts = {}
            for rule in affinities:
                counts[rule.family] = counts.get(rule.family, 0) + 1
            embed.add_field(name="Combinaisons d'équipements possibles",
                            value="\n".join(f"{family} · {count} combinaison(s)" for family, count in counts.items()),
                            inline=False)
        if len(kept) != len(team):
            embed.add_field(name="Attention", value="Certains animaux ne tiennent pas dans l'équipe de combat.", inline=False)
        embed.set_footer(text=f"Page {self.index + 1}/{count} · Sélectionne un animal pour voir ses détails.")
        self.button("Ajouter un animal", lambda: self.go("collection"), emoji="➕")
        self.choose([copy_option(r, a) for r, a in shown], self.open_animal, "Choisir un combattant")
        self.pagination(count)
        return embed

    async def collection(self, session):
        rows = await self.owned(session)
        if self.query:
            needle = _fold(self.query)
            rows = [(r, a) for r, a in rows if needle in _fold(
                f"{a.name} {a.scientific_name} {RARITY_LABEL[a.rarity]} "
                f"{TRAIT[a.trait].label if a.trait in TRAIT else ''} #{r.id}")]
        shown, self.index, count = page_slice(rows, self.index)
        empty = "Aucun animal trouvé." if self.query else "Sauve un animal avec un roll pour commencer."
        embed = discord.Embed(title=f"📖 Tes animaux · {len(rows)} exemplaires",
                              description="\n".join(copy_line(r, a) for r, a in shown) or empty, color=COLOR)
        self.search_button()
        embed.set_footer(text=f"Page {self.index + 1}/{count} · Les doublons sont affichés séparément.")
        team = await teams.team_of(session, self.scope, self.owner_id)
        size = await teams.team_size(session, self.scope, self.owner_id)
        held = await equipped_on(session, [r.id for r, _ in [*team, *shown]])
        kept = teams.fitting(team, held, size)
        self.choose([copy_option(r, a, None if r.team else trait_gains(kept, (r, a), held)) for r, a in shown],
                    self.open_animal, "Inspecter un animal")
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
        embed = animal_card(r, a, held, self.expanded)
        if self.expanded and held:
            loadouts, names = await self.equipment_context(session)
            active = next((kinds for copy_id, kinds in loadouts if copy_id == r.id), ())
            matches = list(dict.fromkeys(line for kind in active for line in suggestions(kind, loadouts, names)))
            if matches:
                embed.add_field(name="Combinaisons à explorer", value="\n".join(matches[:4])[:1024], inline=False)
        return embed

    async def equipment_context(self, session):
        """Actual fighting team and its working equipment, not benched copies."""
        team = await teams.team_of(session, self.scope, self.owner_id)
        size = await teams.team_size(session, self.scope, self.owner_id)
        held = await equipped_on(session, [r.id for r, _ in team])
        kept = teams.fitting(team, held, size)
        active = working_items([tuple(i.kind for i in held.get(r.id, [])) for r, _ in kept])
        return ([(r.id, kinds) for (r, _), kinds in zip(kept, active)],
                {r.id: a.name for r, a in kept})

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
                    "unknown": "Cet animal n'est plus dans ta réserve.",
                    "full": "Ton équipe est complète.",
                    "back_full": "La rangée arrière est complète.",
                    "already": "Cet animal est déjà à cette place.",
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
                self.notice = "Cet animal n'est plus dans ton équipe."

    async def items(self, session):
        owned = await items_of(session, self.scope, self.owner_id)
        rank = {r: i for i, r in enumerate(ITEM_RARITIES)}
        owned.sort(key=lambda i: (i.rescue_id is None, -rank.get(i.rarity, 0), i.id))
        if self.query:
            needle = _fold(self.query)
            owned = [i for i in owned if needle in _fold(f"{plain(item_name(i))} {RARITY_LABEL[i.rarity]} #{i.id}")]
        shown, self.index, count = page_slice(owned, self.index)
        self.search_button()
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

    async def selected_item(self, session):
        item = await session.get(Item, self.selected) if self.selected is not None else None
        return item if item and item.guild_id == self.scope and item.user_id == self.owner_id else None

    async def item(self, session):
        item = await self.selected_item(session)
        if item is None:
            await self.go("items")
            self.notice = "Cet objet n'est plus dans ton inventaire."
            return None
        kind = ITEM.get(item.kind)
        holder = await self.owned(session, item.rescue_id) if item.rescue_id is not None else []
        embed = discord.Embed(title=item_name(item), description=f"**{RARITY_LABEL[item.rarity]}**\n"
                              + (kind.description if kind else "Effet inconnu."), color=RARITY_COLOR[item.rarity])
        embed.add_field(name="Équipé sur", value=holder[0][1].name if holder else "Personne", inline=False)
        families = families_of(item.kind)
        if families:
            embed.add_field(name="Orientations", value=" · ".join(families), inline=False)
        loadouts, names = await self.equipment_context(session)
        matches = suggestions(item.kind, loadouts, names)
        if matches:
            embed.add_field(name="À combiner avec ton équipe",
                            value="\n".join(matches[:3])[:1024], inline=False)
            if self.expanded and len(matches) > 3:
                embed.add_field(name="Autres pistes", value="\n".join(matches[3:])[:1024], inline=False)
            if len(matches) > 3:
                self.button("Vue simple" if self.expanded else "Plus de synergies", self.toggle_details)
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
                self.notice = "Impossible : animal indisponible, déjà deux objets ou objet du même type."

    async def remove_item(self):
        async with SessionLocal() as session:
            done = await unequip(session, self.scope, self.owner_id, self.selected)
            await session.commit()
        self.notice = "✅ Objet remis dans le sac." if done else "Cet objet n'est plus équipé."

    async def zones_page(self, session):
        won, replays = await zones.progress(session, self.scope, self.owner_id)
        animals = await zones.zone_animals(session)
        following = min(won + 1, zones.LAST_LEVEL)
        if self.zone is None:  # where the player is
            self.zone = zones.place(following)[0]
        embed = zone_embed(self.zone, won, replays, animals)
        first = zones.level_of(self.zone, 1)
        if won + 1 >= first:
            self.button(f"Combat {zones.code(following)}", lambda: self.open_fight(following), emoji="⚔️",
                        style=discord.ButtonStyle.danger)
            self.choose([
                discord.SelectOption(label=f"{zones.code(n)} · {zones.enemies_text(n, animals)}"[:100], value=str(n),
                                     emoji="✅" if n <= won else "⚔️")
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
        won, replays = await zones.progress(session, self.scope, self.owner_id)
        animals = await zones.zone_animals(session)
        team = await teams.team_of(session, self.scope, self.owner_id)
        zone = zones.zone_of(level)
        enemies = zones.enemies_of(level, animals)
        embed = discord.Embed(
            title=f"{zone.emoji} Combat {zones.code(level)}" + (" · Boss" if zones.is_boss(level) else ""),
            description="\n".join(
                f"{'👑 ' if e.boss else ''}{e.emoji} **{e.name}** · {format_number(e.max_hp)} PV" for e in enemies
            ), color=COLOR)
        main = next((e for e in enemies if e.boss), enemies[0])
        if main.image:
            embed.set_thumbnail(url=main.image)
        embed.add_field(name="Ton équipe", value=" · ".join(a.name for _, a in team)[:1024] or "Vide : forme-la d'abord.",
                        inline=False)
        if len(enemies) > 1:
            embed.set_footer(text="Ton équipe attaque les ennemis dans cet ordre.")
        self.button("Combattre", self.fight, style=discord.ButtonStyle.danger, emoji="⚔️",
                    disabled=not team or level > won + 1)
        if level <= won and level < zones.LAST_LEVEL:
            self.button(f"Combat {zones.code(level + 1)}", lambda: self.open_fight(level + 1), emoji="➡️")
        self.button("Retour", self.back_to_zones)
        reward = (
            f"{format_number(zone.berries * (zones.BOSS_BERRIES if zones.is_boss(level) else 1))} {CURRENCY_NAME} et "
            + (f"{zones.BOSS_ITEMS} items" if zones.is_boss(level) else "1 item")
            if level > won else
            f"{format_number(zone.berries * zones.REPLAY_BERRIES_PCT // 100)} {CURRENCY_NAME} et 1 item "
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
            outcome = await zones.fight(session, self.scope, self.owner_id, team, self.selected)
        if outcome is None:
            self.notice = "Ce combat est encore verrouillé."
            return
        try:
            await show_fight(self.ctx, outcome)
        except discord.HTTPException:
            pass  # the fight counts: its result is in the menu anyway
        self.notice = "\n".join(result_lines(outcome))

    async def render(self):
        # Each render invalidates callbacks from the preceding screen.
        self.revision += 1
        self.clear_items()
        self.nav()
        async with SessionLocal() as session:
            handler = {
                "home": self.home, "team": self.team_page, "collection": self.collection,
                "animal": self.animal, "items": self.items, "item": self.item,
                "equip": self.equip_page, "zones": self.zones_page, "fight": self.fight_page, "guide": self.guide,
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
        if ctx.guild is None:
            return
        async with SessionLocal() as session:
            scope = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
            world = await worlds.world_of(session, scope)
            if world not in worlds.WORLD or not has_stats(world):
                return
        view = CampView(ctx, scope, world)
        view.message = await ctx.send(embed=await view.render(), view=view,
                                      allowed_mentions=discord.AllowedMentions.none())


async def setup(bot):
    await bot.add_cog(Camp())
