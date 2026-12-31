from collections import defaultdict

import discord
from discord.ext import commands
from sqlalchemy import select

from .. import milestones, worlds
from ..db import SessionLocal
from ..dinosaurs import DINO_TIER, dino_bonus, is_active
from ..economy import CURRENCY_WORD, animal_score, currency, currency_word, milestone_bonus, reserve_income, reserve_rate
from ..models import PlayerState, Rescue
from ..species_collections import collections_of, completed, total_bonus
from .rolls import MENU_COLOR, format_number, format_rate

# Players shown per ranking.
TOP_SIZE = 10
MEDALS = ["🥇", "🥈", "🥉"]


def _ranking(values: dict[int, float], fmt, author_id: int) -> str:
    """Best first, players at 0 left out. The invoker gets their own rank
    below if they're not in the top."""
    ranked = sorted(((v, u) for u, v in values.items() if v > 0), reverse=True)
    if not ranked:
        return "Personne pour l'instant."
    lines = []
    for i, (value, user_id) in enumerate(ranked[:TOP_SIZE]):
        place = MEDALS[i] if i < len(MEDALS) else f"`#{i + 1}`"
        lines.append(f"{place} <@{user_id}> · **{fmt(value)}**")
    rank = next((i for i, (_, u) in enumerate(ranked) if u == author_id), None)
    if rank is not None and rank >= TOP_SIZE:
        lines.append(f"…\n`#{rank + 1}` <@{author_id}> · **{fmt(ranked[rank][0])}**")
    return "\n".join(lines)


class TopView(discord.ui.View):
    """One button per ranking; the shown one is highlighted. Only the
    invoker switches, since the message is public."""

    def __init__(self, pages: list[tuple[str, discord.Embed]], owner_id: int):
        super().__init__(timeout=180)
        self.owner_id = owner_id
        self.message: discord.Message | None = None
        self.buttons = []
        for label, embed in pages:
            button = discord.ui.Button(label=label)
            button.callback = self._switch(embed, button)
            self.add_item(button)
            self.buttons.append(button)
        self._highlight(self.buttons[0])

    def _highlight(self, current: discord.ui.Button) -> None:
        for button in self.buttons:
            button.style = discord.ButtonStyle.primary if button is current else discord.ButtonStyle.secondary
            button.disabled = button is current

    def _switch(self, embed: discord.Embed, button: discord.ui.Button):
        async def callback(interaction: discord.Interaction) -> None:
            self._highlight(button)
            await interaction.response.edit_message(embed=embed, view=self)

        return callback

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Lance `/top` toi-même pour changer de classement !", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        for button in self.buttons:
            button.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class Top(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(name="top", description=f"Les classements du serveur : score, revenu des totems, collections, {CURRENCY_WORD} récoltées.")
    async def top(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        # One query for every rescue of the guild; everything else is computed
        # here, the same way /profile and /totem compute it for one player.
        async with SessionLocal() as session:
            pool = await worlds.pool(session, gid)
            world = await worlds.world_of(session, gid)
            rows = (
                await session.execute(
                    select(
                        Rescue.user_id, Rescue.animal_id, Rescue.appeal, Rescue.in_reserve, Rescue.traded_at,
                        Rescue.absorbed_score,
                    ).where(Rescue.guild_id == gid)
                )
            ).all()
            earned = dict(
                (
                    await session.execute(
                        select(PlayerState.user_id, PlayerState.total_earned).where(
                            PlayerState.guild_id == gid
                        )
                    )
                ).all()
            )
        animals = {a.id: a for a in pool}

        score: dict[int, int] = defaultdict(int)
        base: dict[int, int] = defaultdict(int)
        others: dict[int, int] = defaultdict(int)  # income of non-totem copies, for the herd
        species: dict[int, set[int]] = defaultdict(set)
        dino_species: dict[int, set[int]] = defaultdict(set)  # active ones (is_active)
        for user_id, animal_id, appeal, in_reserve, traded_at, absorbed_score in rows:
            animal = animals[animal_id]
            score[user_id] += animal_score(animal.rarity, appeal) + absorbed_score
            species[user_id].add(animal_id)
            if animal.rarity == DINO_TIER and is_active(traded_at):
                dino_species[user_id].add(animal_id)
            if in_reserve:
                base[user_id] += reserve_income(animal.rarity, appeal)
            else:
                others[user_id] += reserve_income(animal.rarity, appeal)

        income: dict[int, float] = {}
        collections: dict[int, int] = {}
        for user_id, ids in species.items():
            owned = [animals[i] for i in ids]
            collections[user_id] = len(completed(owned))
            dinos = dino_bonus([animals[i] for i in dino_species[user_id]])
            herd = others[user_id] * dinos.herd_pct
            if base[user_id] or herd:
                reached = milestones.completed(owned, pool)
                income[user_id] = reserve_rate(
                    base[user_id], total_bonus(owned) + dinos.income_pct, milestone_bonus(len(reached)), herd
                )

        # One page per ranking. Mentions inside embeds show names without pinging.
        rankings = [
            ("Score", "Score", _ranking(score, format_number, ctx.author.id)),
            # Past world 1, adventures replace the totems: no steady income.
            *([("Revenu", f"Revenu des totems ({currency(world)}/h)", _ranking(income, format_rate, ctx.author.id))]
              if world == 1 else []),
            *([(
                "Collections",
                f"Collections complétées (sur {len(collections_of(world))})",
                _ranking(collections, str, ctx.author.id),
            )] if collections_of(world) else []),  # none past the first world
            (currency_word(world).capitalize(), f"{currency(world)} récoltées en tout", _ranking(earned, format_number, ctx.author.id)),
        ]
        pages = [
            (
                button,
                discord.Embed(
                    title=f"Top {title} · {ctx.guild.name}", description=text, color=MENU_COLOR
                ),
            )
            for button, title, text in rankings
        ]
        view = TopView(pages, ctx.author.id)
        view.message = await ctx.send(embed=pages[0][1], view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Top(bot))
