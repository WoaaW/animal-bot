import discord
from discord import app_commands
from discord.ext import commands

from ..species_collections import COLLECTION_TARGET, DIFFICULTY, Collection, collections_of, progress, rescued_species, total_bonus
from .. import worlds
from ..db import SessionLocal
from ..models import Animal
from ..milestones import Milestone
from .rolls import MENU_COLOR, find_group, group_choices


def _bar(count: int, collection: Collection) -> str:
    # Same look as the shop's bars; in a code span so the stars stay stars.
    # The bar stops at the target, but the count goes past it (7/5): extra
    # species still matter, they keep the collection if one is traded away.
    done = min(count, collection.target)
    return f"`|{'*' * done}{'-' * (collection.target - done)}|` {count}/{collection.target}"


class Collections(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_command(
        name="collections",
        description="Tes collections : réunis des familles d'animaux pour augmenter le revenu de tes totems.",
    )
    @app_commands.describe(group="Voir les espèces d'une collection ou d'un milestone")
    async def collections(self, ctx: commands.Context, *, group: str | None = None):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        world = await worlds.player_world(ctx.guild.id, ctx.author.id)
        collection = None
        if group is not None:
            collection = find_group(group, world)
            if collection is None:
                await ctx.send(f"Aucune collection ni aucun milestone ne s'appelle « {group} ».")
                return
        await ctx.defer()
        if isinstance(collection, Milestone):
            # A milestone: the same page as /milestones <groupe>.
            await self.bot.get_cog("Milestones").send_group(ctx, collection)
            return
        async with SessionLocal() as session:
            species = await rescued_species(session, gid, ctx.author.id)
        if collection is None:
            await ctx.send(embed=self._overview(ctx.author, species, world))
            return
        # Same list and cards as /animals <groupe>, with the player's progress
        # and the collection's reward above.
        difficulty, bonus = DIFFICULTY[collection.difficulty]
        content = (
            f"**{collection.label}** {_bar(progress(species, collection), collection)} · "
            f"{difficulty}, +{bonus} % de revenu des totems"
        )
        await self.bot.get_cog("Rolls").send_animal_list(ctx, None, collection, content=content)

    @staticmethod
    def _overview(member: discord.abc.User, species: list[Animal], world: int) -> discord.Embed:
        embed = discord.Embed(
            title=f"Collections de {member.display_name} · +{total_bonus(species)} % de revenu des totems",
            description=(
                f"Sauve {COLLECTION_TARGET} espèces différentes d'un groupe pour compléter sa collection. "
                "Les espèces d'un groupe : `/collections <groupe>`."
                if world == 1 else
                "Chaque famille réunit des créatures de plusieurs contrées : sauves-en assez de différentes "
                "pour compléter sa collection. Les créatures d'une famille : `/collections <famille>`."
            ),
            color=MENU_COLOR,
        )
        # One field per difficulty, easiest first (at most a handful of lines
        # each, well under the 1024-char field limit).
        for key, (label, bonus) in DIFFICULTY.items():
            lines = []
            for collection in collections_of(world):
                if collection.difficulty != key:
                    continue
                count = progress(species, collection)
                mark = "✓" if count >= collection.target else "·"
                lines.append(f"{mark} **{collection.label}** {_bar(count, collection)}")
            if lines:
                embed.add_field(name=f"{label} · +{bonus} % chacun", value="\n".join(lines), inline=False)
        return embed

    @collections.autocomplete("group")
    async def group_autocomplete(self, interaction: discord.Interaction, current: str):
        return await group_choices(interaction, current)


async def setup(bot: commands.Bot):
    await bot.add_cog(Collections(bot))
