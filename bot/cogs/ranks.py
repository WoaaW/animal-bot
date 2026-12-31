"""!rank: a creature's rank (bot/ranks.py), prefix-only, hidden, silent
outside a world with combat stats, like the fights' commands."""
from collections import Counter

import discord
from discord.ext import commands
from sqlalchemy import select

from .. import worlds
from ..adventures import format_mastery
from ..abilities import POWERS
from ..bestiary import ability_of
from ..config import PREFIX
from ..db import SessionLocal
from ..models import Animal
from ..ranks import RankPlan, progress_text, raise_rank, rank_plans
from ..stats import (
    MAX_RANK, RANK_ABILITY, RANK_BONUS, RANK_COSTS, RANKED_STATS, STAT, format_value, has_stats, power, power_emoji,
    profile_of, rank_of, stat_of,
)
from .rolls import _fold, color_of, format_appeal, paginate_sections, send_pages

CHANGED = "Ta réserve a changé depuis : rien n'a été fait."


def rank_embed(plan: RankPlan, notice: str = "") -> discord.Embed:
    """What the next rank costs and brings."""
    animal, copy, rank = plan.animal, plan.target, plan.rank
    after = rank + 1 if plan.need else rank

    def change(before: str, then: str) -> str:
        return before if before == then else f"{before} → **{then}**"

    embed = discord.Embed(
        title=f"🎖️ {animal.name} · rang {rank}" + (f" → {after}" if plan.need else ""),
        description=(f"{notice}\n\n" if notice else "")
        + f"{format_appeal(copy.appeal)} · {power_emoji()} "
        + change(str(power(copy, animal)), str(power(copy, animal, after))) + f"\n{progress_text(plan, command=False)}",
        color=color_of(animal),
    )
    if animal.image_url:
        embed.set_thumbnail(url=animal.image_url)
    embed.add_field(name="Stats", inline=False, value=" · ".join(
        f"{STAT[k].emoji} " + change(*(format_value(STAT[k], stat_of(copy, animal, k, r)) for r in (rank, after)))
        for k in RANKED_STATS
    ))
    if (ability := ability_of(animal)) and animal.scientific_name in POWERS:
        cls = POWERS[animal.scientific_name]
        step, then = RANK_ABILITY[rank - 1], RANK_ABILITY[after - 1]
        text = f"✨ **{ability.label}** : {cls.effect(then)}"
        if step != then:
            text += f"\n*Elle grandit : {cls.progress(step, then)}*"
        elif plan.need:
            text += f"\n*Elle grandira au rang {next(r for r in range(after, MAX_RANK + 1) if RANK_ABILITY[r - 1] > step)}.*"
        embed.add_field(name="Capacité", value=text[:1024], inline=False)
    # Only a creature's best copy counts for the mastery.
    if plan.need and rank == plan.best:
        embed.add_field(name="Maîtrise", inline=False, value=f"🧭 {format_mastery(1)} de butin d'aventure de plus, même si elle reste ici.")
    if plan.ready:
        groups = Counter((r.appeal, rank_of(r, animal)) for r in plan.spent)
        embed.add_field(name=f"Sacrifiés ({len(plan.spent)})", inline=False, value="\n".join(
            f"{format_appeal(appeal)}" + (f" ×{count}" if count > 1 else "") + (f" · rang {r}, transmis" if r > 1 else "")
            for (appeal, r), count in sorted(groups.items())
        ))
    hints = []
    if any(r.absorbed for r in plan.kept):
        hints.append("Un autre exemplaire a déjà des rangs, mais il est protégé (équipe, aventure ou item équipé) : "
                     "libère-le pour les transmettre à celui-ci.")
    elif plan.need and not plan.ready and plan.kept:
        hints.append("Ton équipe, les créatures en aventure et les exemplaires équipés ne sont jamais sacrifiés.")
    if plan.better:
        hints.append("Tu en as un avec une meilleure aura : ses rangs te serviraient plus longtemps.")
    if hints:
        embed.add_field(name="À savoir", value="\n".join(hints), inline=False)
    return embed


def rank_pages(plans: list[RankPlan], member: discord.abc.User) -> list[discord.Embed]:
    """!rank alone: the creatures ready, then those on their way."""
    def line(plan: RankPlan) -> str:
        return f"{profile_of(plan.animal).emoji} **{plan.animal.name}** · rang {plan.rank}" + (
            f" · {plan.count}" if plan.need else "")

    sections = [
        ("__**Prêts à monter**__", [line(p) for p in plans if p.ready]),
        ("__**En chemin**__", [line(p) for p in plans if p.need and not p.ready and (p.have or p.rank > 1)]),
        (f"__**Rang {MAX_RANK}**__", [line(p) for p in plans if not p.need]),
    ]
    sections = [(f"{name} ({len(lines)})", lines) for name, lines in sections if lines]
    pages = paginate_sections(
        f"🎖️ Rangs de {member.display_name}",
        sections or [("__**En chemin**__", ["*Aucune créature en plusieurs exemplaires pour l'instant.*"])],
        discord.Color.dark_gold(),
    )
    common, rare = RANK_COSTS["common"], RANK_COSTS["legendary"]
    pages[0].add_field(name="Comment ça marche", inline=False, value=(
        f"Sacrifie des exemplaires d'une créature pour monter le meilleur, jusqu'au rang {MAX_RANK} : "
        f"{', '.join(map(str, common))} exemplaires (légendaire et mythique : {', '.join(map(str, rare))}). "
        f"Chaque rang donne +{int(RANK_BONUS * 100)} % de PV, d'Attaque et de Défense, et sa capacité grandit aux rangs "
        f"{' et '.join(str(r) for r in range(2, MAX_RANK + 1) if RANK_ABILITY[r - 1] > RANK_ABILITY[r - 2])}.\n"
        f"**Maîtrise** : chaque rang gagné par une créature (son meilleur exemplaire) donne aussi {format_mastery(1)} de butin "
        f"d'aventure. Tu en es à **{format_mastery(sum(p.best - 1 for p in plans))}**."
    ))
    for page in pages:
        page.set_footer(text=f"{page.footer.text} · {PREFIX}rank <créature>" if page.footer.text else f"{PREFIX}rank <créature>")
    return pages


class RankView(discord.ui.View):
    """The button raising the rank, again and again while there are copies."""

    def __init__(self, owner_id: int, scope: int, plan: RankPlan):
        super().__init__(timeout=180)
        self.owner_id, self.scope, self.plan = owner_id, scope, plan
        self.message: discord.Message | None = None
        self._sync()

    def _sync(self) -> None:
        self.up.disabled = not self.plan.ready
        self.up.label = f"Monter au rang {self.plan.rank + 1}" if self.plan.need else "Rang maximum"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("Cette créature n'est pas à toi.", ephemeral=True)
            return False
        if interaction.guild_id is None or await worlds.scope(interaction.guild_id, self.owner_id) != self.scope:
            await interaction.response.send_message("Cette créature vit dans un autre monde.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Monter", emoji="🎖️", style=discord.ButtonStyle.success)
    async def up(self, interaction: discord.Interaction, button: discord.ui.Button):
        plan = self.plan
        await interaction.response.defer()
        async with SessionLocal() as session:
            done = await raise_rank(session, self.scope, self.owner_id, plan.animal.id, plan.target.id, plan.seen)
            if done is None:
                await session.rollback()
            else:
                await session.commit()
            found = await rank_plans(session, self.scope, self.owner_id, plan.animal.id, plan.target.id)
        if not found:  # traded away
            button.disabled = True
            self.stop()
            await interaction.edit_original_response(content="Cet exemplaire n'est plus dans ta réserve.", embed=None, view=None)
            return
        self.plan = found[0]
        self._sync()
        notice = f"🎉 **{plan.animal.name} passe au rang {self.plan.rank} !**" if done else CHANGED
        await interaction.edit_original_response(embed=rank_embed(self.plan, notice), view=self)

    async def on_timeout(self) -> None:
        self.up.disabled = True
        if self.message is not None:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class Ranks(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.command(name="rank", aliases=["ranks", "rang", "rangs"], hidden=True)
    async def rank(self, ctx: commands.Context, *, animal: str = ""):
        """`!rank Kitsune`, or `!rank Kitsune #12` for a given copy."""
        if ctx.guild is None:
            return
        words = animal.split()
        target = int(words.pop()[1:]) if words and words[-1].startswith("#") and words[-1][1:].isdigit() else None
        needle = _fold(" ".join(words))
        plan = None
        async with SessionLocal() as session:
            gid = await worlds.player_scope(session, ctx.guild.id, ctx.author.id)
            world = await worlds.world_of(session, gid)
            if not has_stats(world):
                return
            plans, found = [], None
            if needle:
                pool = await session.scalars(select(Animal).where(worlds.animals_of(world)))
                found = next((a for a in pool if _fold(a.name) == needle), None)
                if found is not None:
                    plan = next(iter(await rank_plans(session, gid, ctx.author.id, found.id, target)), None)
            else:
                plans = await rank_plans(session, gid, ctx.author.id)
        if not needle:
            await send_pages(ctx, rank_pages(plans, ctx.author))
        elif found is None:
            await ctx.send(f"Aucune créature ne s'appelle « {' '.join(words)} ».", allowed_mentions=discord.AllowedMentions.none())
        elif found.rarity not in RANK_COSTS:
            await ctx.send("Les signes du zodiaque n'ont pas de rang : ils sont déjà au sommet.")
        elif plan is None:
            await ctx.send(f"Tu n'as pas {'cet exemplaire de' if target else 'de'} **{found.name}** dans ta réserve.")
        else:
            view = RankView(ctx.author.id, gid, plan)
            view.message = await ctx.send(embed=rank_embed(plan), view=view)


async def setup(bot: commands.Bot):
    await bot.add_cog(Ranks(bot))
