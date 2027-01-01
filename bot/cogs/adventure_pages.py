"""The adventure's page of !camp, also opened by !adventure: prepare a group,
follow it, answer the event of its return, rescue the creature it met. The
rules and every write are in bot/adventures.py; this only shows them, on the
menu's single message (bot/cogs/camp.py)."""
import discord

from .. import adventures
from ..bestiary import HABITATS, ZONES, ability_of
from ..db import SessionLocal
from ..economy import currency, get_status, milestone_bonus, completed_milestones
from ..emojis import plain
from ..models import Animal
from ..stats import power, power_emoji, power_value, profile_of
from ..zones import progress
from .portal import announce_rescue
from .rolls import color_of, format_appeal, format_number, format_wait, label_of, rescue_animal

COLOR = discord.Color.dark_green()
CHANGED = "Ça avait changé entre-temps : rien n'a été fait."
CHOICES = 25  # options a select menu holds
CREATURES_MENU = "Créatures précédentes", "Créatures suivantes"  # turning a menu's page


def place_name(land: int) -> str:
    place = ZONES[HABITATS[land]]
    return f"{place.emoji} {place.label}"


def bring(animal: Animal, appeal: int, land: int) -> str:
    """What a creature brings an hour in that land."""
    amount = adventures.share(animal, appeal, land) / 100
    return f"{amount:.1f}".removesuffix(".0").replace(".", ",")


class AdventurePages:
    """Mixed into CampView, which has the buttons, menus and navigation."""

    # What the player is preparing: the land (an index, None until chosen),
    # the hours, and the copies' ids, None for the best ones, `spare_team`
    # leaving the fight team out of them.
    land: int | None = None
    hours: int = 12
    group: list[int] | None = None
    spare_team: bool = False
    planning: bool = False  # past the last adventure's result
    recalling: bool = False  # asked to recall, not confirmed yet
    settled: int | None = None  # the adventure whose event was answered here

    async def open_adventure(self):
        await self.go("adventure")
        self.planning = self.recalling = False
        self.settled = None

    async def adventure(self, session):
        row = await adventures.current(session, self.scope, self.owner_id)
        where = adventures.state(row)
        if where == "away":
            return await self._under_way(session, row)
        if where == "back":
            return await self._event(session, row)
        # The last one's result, until the player moves on; a creature met
        # stays there to be rescued.
        if row is not None and not self.planning and (self.settled == row.number or adventures.met(row)):
            return await self._result(session, row)
        return await self._plan(session, row)

    # ---------------------------------------------------------------- before

    async def _plan(self, session, row):
        status = await get_status(session, self.scope, self.owner_id)
        won = (await progress(session, self.scope, self.owner_id)).won
        copies = await adventures.copies_of(session, self.scope, self.owner_id)
        size, lands = status.max_reserve, adventures.lands_open(won)
        if not copies:
            return discord.Embed(title="🧭 Partir en aventure", color=COLOR,
                                 description="Sauve d'abord une créature avec un roll : elle pourra partir.")
        spare = [(r, a) for r, a in copies if not r.team]
        if self.spare_team and not spare:
            self.spare_team = False
        choice = spare if self.spare_team else copies
        if self.land is None or self.land >= lands:
            self.land = adventures.best_land(choice, won, size)
        land = self.land
        if self.group is not None:
            # Those traded or sacrificed since are gone.
            owned = {r.id: (r, a) for r, a in copies}
            group = [owned[i] for i in self.group if i in owned][:size]
        else:
            group = adventures.best_group(choice, land, size)
        ids = [r.id for r, _ in group]
        in_team = [a.name for r, a in group if r.team]

        async def pick_land(value):
            self.land, self.index = value, 0

        async def pick_hours(value):
            self.hours = value

        async def swap_best():
            self.spare_team, self.group = bool(in_team) and bool(spare), None

        async def leave():
            await self._leave(land, self.hours, ids)

        for hours in adventures.DURATIONS:
            self.button(f"{hours} h", lambda h=hours: pick_hours(h), disabled=hours == self.hours,
                        style=discord.ButtonStyle.primary if hours == self.hours else discord.ButtonStyle.secondary)
        self.button("Sans mon équipe" if in_team and spare else "Meilleur groupe", swap_best, emoji="✨",
                    disabled=not in_team and self.group is None and not self.spare_team)
        self.button("Partir", leave, emoji="🧭", style=discord.ButtonStyle.success, disabled=not group)
        self.choose([
            discord.SelectOption(
                label=ZONES[HABITATS[i]].label, value=str(i), emoji=ZONES[HABITATS[i]].emoji, default=i == land,
                description=f"+{adventures.LAND_BONUS * i} % de butin · puissance conseillée {adventures.ADVISED[i]}")
            for i in range(lands)
        ], pick_land, "Choisir une contrée")

        # Those bringing the most first; a page of the menu holds 25.
        rows = adventures.best_group(copies, land, len(copies))
        pages = max(1, -(-len(rows) // CHOICES))
        self.index = min(max(0, self.index), pages - 1)
        shown = rows[self.index * CHOICES:(self.index + 1) * CHOICES]
        here = {r.id for r, _ in shown}

        async def pick_group(values):
            chosen = values + [i for i in ids if i not in here]
            if len(chosen) > size:
                self.notice = f"Un groupe a {size} place{'s' if size > 1 else ''} au plus."
            self.group = chosen[:size]

        self.choose([
            discord.SelectOption(
                label=f"{a.name} · {bring(a, r.appeal, land)}/h"[:100], value=str(r.id), emoji=profile_of(a).emoji,
                default=r.id in ids,
                description=" · ".join(filter(None, (
                    "🏠 chez elle" if adventures.at_home(a, land) else None, "🐾 équipe" if r.team else None,
                    f"{plain(power_emoji())} {power(r, a)}", f"{r.appeal} ★", label_of(a))))[:100])
            for r, a in shown
        ], pick_group, f"Composer le groupe (jusqu'à {size})", row=3, most=size)
        self.pagination(pages, row=4, menu=CREATURES_MENU)

        milestones = milestone_bonus(len(await completed_milestones(session, self.scope, self.owner_id)))
        ranks = adventures.mastery(copies)
        pay = adventures.loot(group, land, self.hours, milestones, ranks)
        strength = adventures.group_power(group)
        money = currency(self.world)
        embed = discord.Embed(title="🧭 Partir en aventure", color=COLOR, description=(
            f"**{place_name(land)}** · {self.hours} h\n"
            f"Puissance du groupe : {power_emoji()} **{strength}** (conseillée : {adventures.ADVISED[land]})\n"
            f"Tes bonus de butin : Maîtrise **{adventures.format_mastery(ranks)}** ({ranks} rang{'s' * (ranks > 1)} gagné{'s' * (ranks > 1)})"
            + (f", milestones **+{milestones} %**" if milestones else "")))
        embed.add_field(name=f"Ton groupe · {len(group)}/{size}", inline=False, value="\n".join(
            self._member(r, a, land) for r, a in group) or "Choisis au moins une créature dans le menu.")
        if group:
            chances = [adventures.chance(strength, land, d) for d in adventures.DIFFICULTIES]
            embed.add_field(name="Au retour", inline=False, value=(
                f"Butin : **{format_number(pay)}** {money}, plus un événement au choix :\n"
                f"• prudence : +{adventures.SAFE_BONUS} %, à coup sûr\n"
                f"• risque : +{adventures.RISKY_BONUS} % ou pas de bonus, {min(chances)} à {max(chances)} % de chances selon l'événement\n"
                f"Rencontre : {adventures.ENCOUNTERS[self.hours]} % de chances de croiser une créature de la contrée, "
                "rare ou mieux, à sauver avec un claim."))
        warnings = []
        if in_team:
            warnings.append(f"**{', '.join(in_team)}** {'est' if len(in_team) == 1 else 'sont'} dans ton équipe : "
                            "elle ne pourra pas combattre avant le retour.")
        if adventures.met(row):
            warnings.append("Une créature attend encore que tu la sauves : elle s'en ira si tu repars.")
        if warnings:
            embed.add_field(name="⚠️ À savoir", value="\n".join(warnings), inline=False)
        if lands < len(HABITATS):
            embed.set_footer(text=f"Prochaine contrée : {ZONES[HABITATS[lands]].label}, une fois la zone {lands} vaincue.")
        return embed

    @staticmethod
    def _member(rescue, animal, land) -> str:
        return (f"{profile_of(animal).emoji} **{animal.name}** · {power_emoji()} {power(rescue, animal)} · "
                f"{bring(animal, rescue.appeal, land)}/h"
                + (" · 🏠 chez elle" if adventures.at_home(animal, land) else "") + (" · 🐾 équipe" if rescue.team else ""))

    async def _leave(self, land, hours, ids):
        async with SessionLocal() as session:
            done = await adventures.depart(session, self.scope, self.owner_id, land, hours, ids)
            if done.failure is None:
                await session.commit()
            else:
                await session.rollback()
        if done.failure is None:
            self.group, self.planning, self.spare_team = None, False, False
            self.notice = f"🧭 En route ! Retour <t:{done.adventure.ends_at}:R>."
        else:
            self.notice = {
                "busy": "Un groupe est déjà parti, ou son retour t'attend.",
                "land": "Cette contrée n'est pas encore ouverte.",
                "gone": "Une créature du groupe n'est plus dans ta réserve.",
                "full": f"Un groupe a {done.size} places au plus.",
            }[done.failure]

    # ---------------------------------------------------------------- during

    async def _under_way(self, session, row):
        group = await adventures.copies_of(session, self.scope, self.owner_id, adventures.group_ids(row))
        land = HABITATS.index(row.land)
        embed = discord.Embed(title=f"🧭 En aventure · {place_name(land)}", color=COLOR, description=(
            f"Retour <t:{row.ends_at}:R> (<t:{row.ends_at}:t>), après {row.hours} h de route.\n"
            f"Butin : **{format_number(row.pay)}** {currency(self.world)}, plus l'événement du retour."))
        embed.add_field(name="Le groupe", value="\n".join(self._member(r, a, land) for r, a in group) or "—", inline=False)
        if any(r.team for r, _ in group):
            embed.add_field(name="⚠️ À savoir", inline=False,
                            value="Ton équipe ne peut pas combattre tant qu'un de ses membres est en route.")

        async def ask(value):
            self.recalling = value

        async def confirm():
            self.recalling = False
            async with SessionLocal() as writing:
                done = await adventures.recall(writing, self.scope, self.owner_id, row.number)
                await writing.commit()
            self.notice = "Le groupe est rentré, les mains vides." if done else CHANGED

        if self.recalling:
            embed.add_field(name="Rappeler le groupe ?", value="Il rentre tout de suite, mais sans butin ni rencontre.", inline=False)
            self.button("Oui, sans butin", confirm, style=discord.ButtonStyle.danger)
            self.button("Non", lambda: ask(False))
        else:
            self.button("Actualiser", self.refresh, emoji="🔄")
            self.button("Rappeler le groupe", lambda: ask(True), emoji="↩️")
        return embed

    # ---------------------------------------------------------------- after

    async def _event(self, session, row):
        tale = adventures.TALES[row.land][row.tale]
        money, risk = currency(self.world), adventures.risk_of(row)
        safe, risky = (adventures.with_bonus(row.pay, p) for p in (adventures.SAFE_BONUS, adventures.RISKY_BONUS))
        embed = discord.Embed(
            title=f"🧭 Le groupe est revenu · {place_name(HABITATS.index(row.land))}", color=COLOR,
            description=f"*{tale.text.format(hero=f'**{row.hero}**')}*")
        embed.add_field(name=f"🛡️ {tale.safe}", value=f"**{format_number(safe)}** {money}, à coup sûr.", inline=False)
        embed.add_field(name=f"🎲 {tale.risky}", inline=False, value=(
            f"**{format_number(risky)}** {money} à **{risk} %** de chances, sinon {format_number(row.pay)}.\n"
            f"-# Événement {adventures.DIFFICULTIES[row.difficulty]} · puissance du groupe : {row.power}"))

        async def answer(choice):
            async with SessionLocal() as writing:
                done = await adventures.settle(writing, self.scope, self.owner_id, row.number, choice)
                await writing.commit()
            if done is None:
                self.notice = CHANGED
            else:
                self.settled, self.planning = done.number, False

        self.button(tale.safe, lambda: answer(False), emoji="🛡️", style=discord.ButtonStyle.primary)
        self.button(tale.risky, lambda: answer(True), emoji="🎲", style=discord.ButtonStyle.danger)
        return embed

    async def _result(self, session, row):
        tale, money = adventures.TALES[row.land][row.tale], currency(self.world)
        land = HABITATS.index(row.land)
        text = {"safe": f"« {tale.safe} » : le groupe a joué la prudence.", "won": f"✅ {tale.won}", "lost": f"❌ {tale.lost}"}
        embed = discord.Embed(title=f"🧭 Retour d'aventure · {place_name(land)}", color=COLOR,
                              description=f"{text.get(row.choice, '')}\n\nButin récolté : **+{format_number(row.paid)}** {money}")
        animal = await session.get(Animal, row.encounter_id) if adventures.met(row) else None
        if animal is not None:
            status = await get_status(session, self.scope, self.owner_id)
            claims = status.claims + status.bonus_claims
            ability = ability_of(animal)
            embed.color = color_of(animal)
            embed.add_field(name="🐾 Une rencontre !", inline=False, value=(
                f"**{animal.name}** · {label_of(animal)} · {format_appeal(row.encounter_appeal)}\n"
                f"{power_emoji()} {power_value(animal, row.encounter_appeal)}" + (f" · ✨ {ability.label}" if ability else "")
                + "\nLa sauver coûte un claim. " + (
                    "Elle attend ici jusqu'à ta prochaine aventure." if claims
                    else f"Tu n'en as pas : le prochain arrive dans {format_wait(status.next_claim_in)}, elle t'attend jusque-là.")))
            if animal.image_url:
                embed.set_image(url=animal.image_url)

            async def save():
                await self._save(row.number)

            self.button("Sauver (1 claim)", save, style=discord.ButtonStyle.success, disabled=not claims, emoji="🐾")

        copies = {r.id for r, _ in await adventures.copies_of(session, self.scope, self.owner_id, adventures.group_ids(row))}
        again = [i for i in adventures.group_ids(row) if i in copies]

        async def leave():
            await self._leave(land, row.hours, again)

        async def plan():
            self.planning, self.group, self.land, self.hours = True, None, None, row.hours

        self.button("Renvoyer le même groupe", leave, emoji="🔁", disabled=not again)
        self.button("Nouvelle aventure", plan, emoji="🧭", style=discord.ButtonStyle.primary)
        return embed

    async def _save(self, number):
        """Rescue the creature met, like a roll's: same claim, same announcement."""
        async with SessionLocal() as session:
            found = await adventures.take_encounter(session, self.scope, self.owner_id, number)
            if found is None or found[0] is None:
                await session.rollback()
                self.notice = CHANGED
                return
            animal, appeal = found
            saved = await rescue_animal(session, self.guild_id, self.scope, self.ctx.author, animal, appeal, " en aventure")
            if saved is None:
                await session.rollback()
                self.notice = "Tu n'as pas de claim disponible."
                return
        self.settled = number
        self.notice = f"🐾 {animal.name} rejoint ta réserve !"
        try:
            await announce_rescue(self.ctx.send, *saved)
        except discord.HTTPException:
            pass  # rescued all the same, and the menu says so
