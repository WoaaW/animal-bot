import discord
from discord import app_commands
from discord.ext import commands

from .. import worlds
from ..db import SessionLocal
from ..economy import MILESTONE_POINTS_BONUS, currency
from ..milestones import Milestone, milestones_of, progress
from ..models import Animal
from ..species_collections import rescued_species
from .rolls import MENU_COLOR, _fold

BAR_WIDTH = 20


def _bar(count: int, total: int) -> str:
    # Same look as the shop's bars, on a fixed width since groups are huge.
    done = count * BAR_WIDTH // total if total else 0
    percent = count * 100 // total if total else 0
    return f"`|{'*' * done}{'-' * (BAR_WIDTH - done)}|` {count}/{total} ({percent} %)"


class Milestones(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(
        name="milestones",
        description="Tes milestones : sauve toutes les espèces d'un grand groupe d'animaux.",
    )
    @app_commands.describe(group="Voir les espèces d'un groupe")
    async def milestones(self, ctx: commands.Context, *, group: str | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        world = await worlds.player_world(ctx.guild.id, ctx.author.id)
        milestone = None
        if group is not None:
            needle = _fold(group)
            milestone = next((m for m in milestones_of(world) if _fold(m.label) == needle), None)
            if milestone is None:
                await ctx.send(f"Aucun milestone ne s'appelle « {group} ».")
                return
        await ctx.defer()
        if milestone is not None:
            await self.send_group(ctx, milestone)
            return
        async with SessionLocal() as session:
            species = await rescued_species(session, gid, ctx.author.id)
            animals = await worlds.pool(session, gid)
        await ctx.send(embed=self._overview(ctx.author, species, animals, world))

    async def send_group(self, ctx: commands.Context, milestone: Milestone) -> None:
        """Same list and cards as /animals and /collections <groupe>, with the
        player's progress above. Also what /collections <milestone> shows."""
        async with SessionLocal() as session:
            gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
            species = await rescued_species(session, gid, ctx.author.id)
            animals = await worlds.pool(session, gid)
        total = sum(milestone.includes(a) for a in animals)
        content = f"{milestone.badge} **{milestone.label}** {_bar(progress(species, milestone), total)}"
        await self.bot.get_cog("Rolls").send_animal_list(ctx, None, milestone, content=content)

    @staticmethod
    def _overview(member: discord.abc.User, species: list[Animal], animals: list[Animal], world: int) -> discord.Embed:
        lines = []
        for milestone in milestones_of(world):
            count = progress(species, milestone)
            total = sum(milestone.includes(a) for a in animals)
            mark = "✓" if total and count >= total else "·"
            lines.append(f"{mark} {milestone.badge} **{milestone.label}**\n{_bar(count, total)}")
        whole, shown = (
            ("espèces d'un groupe", "Les espèces d'un groupe : `/milestones <groupe>`") if world == 1 else
            ("créatures d'une contrée", "Les créatures d'une contrée : `/milestones <contrée>`")
        )
        return discord.Embed(
            title=f"Milestones de {member.display_name}",
            description=(
                f"Sauve toutes les {whole} pour compléter son milestone : "
                f"tu gagnes son badge et +{MILESTONE_POINTS_BONUS} % de {currency(world)} "
                f"(rolls et {'totems' if world == 1 else 'aventures'}) tant que tu gardes toutes ses espèces. "
                f"{shown}.\n\n"
                + "\n".join(lines)
            ),
            color=MENU_COLOR,
        )

    @milestones.autocomplete("group")
    async def group_autocomplete(self, interaction: discord.Interaction, current: str):
        needle = _fold(current)
        world = await worlds.player_world(interaction.guild.id, interaction.user.id) if interaction.guild else 1
        return [
            app_commands.Choice(name=m.label, value=m.label)
            for m in milestones_of(world)
            if needle in _fold(m.label)
        ][:25]


async def setup(bot: commands.Bot):
    await bot.add_cog(Milestones(bot))
