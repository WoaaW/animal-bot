import re

import discord
from discord import app_commands
from discord.ext import commands
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.sqlite import insert

from .. import worlds
from ..db import SessionLocal
from ..models import Animal, CollectionWish, Rescue, Wish
from ..species_collections import Collection, collections_of, progress, rescued_species
from .rolls import MENU_COLOR, RARITY_ORDER, _fold, label_of, paginate, send_pages, species_of

# Wishlist size per player and guild. A long list would ping on most rolls.
MAX_WISHES = 10
# Prefix of collections in /wish add|remove (autocomplete and typed text), so
# they read apart from animals.
COLLECTION_PREFIX = "Collection : "


async def _wished_collection(guild_id: int, user_id: int) -> Collection | None:
    """The player's wished collection (one at most), if it still exists."""
    async with SessionLocal() as session:
        label = await session.scalar(
            select(CollectionWish.collection).where(
                CollectionWish.guild_id == guild_id, CollectionWish.user_id == user_id
            )
        )
        world = await worlds.world_of(session, guild_id)
    # A label no longer among the world's collections (renamed) is ignored.
    return next((c for c in collections_of(world) if c.label == label), None)


def _parse_collection(query: str, world: int) -> Collection | None:
    """The collection of `world` that `query` names, with or without COLLECTION_PREFIX."""
    # Typed by hand, the colon may come with or without spaces.
    needle = re.sub(r"^collection\s*:\s*", "", _fold(query).strip())
    return next((c for c in collections_of(world) if _fold(c.label) == needle), None)


async def _wishlist(guild_id: int, user_id: int) -> list[Animal]:
    async with SessionLocal() as session:
        stmt = (
            select(Animal)
            .join(Wish, Wish.animal_id == Animal.id)
            .where(Wish.guild_id == guild_id, Wish.user_id == user_id)
        )
        animals = list((await session.execute(stmt)).scalars())
    animals.sort(key=lambda a: (RARITY_ORDER[a.rarity], _fold(a.name)))
    return animals


def _find(animals: list[Animal], query: str) -> Animal | None:
    # Autocomplete sends the exact name, but typed names are matched case-
    # and accent-insensitively, like /info.
    needle = _fold(query)
    return next((a for a in animals if _fold(a.name) == needle), None)


def _choices(names: list[str], current: str) -> list[app_commands.Choice[str]]:
    needle = _fold(current)
    # Discord caps autocomplete at 25 choices.
    return [app_commands.Choice(name=n, value=n) for n in names if needle in _fold(n)][:25]


class Wishes(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.hybrid_group(
        name="wish",
        fallback="list",
        description="Ta wishlist : tu es mentionné quand quelqu'un d'autre roll un de ces animaux.",
    )
    async def wish(self, ctx: commands.Context):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        animals = await _wishlist(gid, ctx.author.id)
        collection = await _wished_collection(gid, ctx.author.id)
        async with SessionLocal() as session:
            owned = set(
                (
                    await session.execute(
                        select(Rescue.animal_id).where(
                            Rescue.guild_id == gid, Rescue.user_id == ctx.author.id
                        )
                    )
                ).scalars()
            )
            species = await rescued_species(session, gid, ctx.author.id) if collection else []
        # 🏠 like /animals: already in the player's reserve.
        lines = [
            f"**{a.name}** — *{species_of(a)}* ({label_of(a)}){' · 🏠' if a.id in owned else ''}"
            for a in animals
        ]
        if not lines:
            lines = [f"Vide ! Ajoute {worlds.kind_in(gid).one} avec `/wish add`."]
        title = f"Wishlist de {ctx.author.display_name} ({len(animals)}/{MAX_WISHES})"
        content = None
        if collection is not None:
            count = progress(species, collection)
            content = f"Collection souhaitée : **{collection.label}** ({count}/{collection.target})"
        await send_pages(ctx, paginate(title, lines, MENU_COLOR), content=content)

    @wish.command(name="add", description="Ajoute un animal ou une collection à ta wishlist.")
    @app_commands.describe(animal="L'animal ou la collection à souhaiter")
    async def wish_add(self, ctx: commands.Context, *, animal: str):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        world = await worlds.player_world(ctx.guild.id, ctx.author.id)
        collection = _parse_collection(animal, world)
        if collection is not None:
            await self._add_collection(ctx, collection)
            return

        async with SessionLocal() as session:
            # The zones' bosses (bot/zones.py) are never rolled: nothing to wish for.
            found = _find([a for a in await worlds.pool(session, gid) if not a.boss], animal)
            if found is None:
                what = worlds.capital(worlds.KINDS[world].none) + (" ni aucune collection" if collections_of(world) else "")
                await ctx.send(f"{what} ne s'appelle « {animal} ».")
                return
            # Count then insert: two simultaneous adds could overshoot the cap
            # by one, which is harmless (nothing is spent).
            count = await session.scalar(
                select(func.count()).where(Wish.guild_id == gid, Wish.user_id == ctx.author.id)
            )
            if count >= MAX_WISHES:
                await ctx.send(
                    f"Ta wishlist est pleine ({MAX_WISHES} {worlds.KINDS[world].many} max) ! Retires-en un{worlds.KINDS[world].e} avec `/wish remove`.",
                )
                return
            result = await session.execute(
                insert(Wish)
                .values(guild_id=gid, user_id=ctx.author.id, animal_id=found.id)
                .on_conflict_do_nothing()
            )
            await session.commit()

        if result.rowcount == 0:
            await ctx.send(f"**{found.name}** est déjà dans ta wishlist.")
            return
        await ctx.send(
            f"Ajouté à ta wishlist : **{found.name}** ({count + 1}/{MAX_WISHES}). "
            "Tu seras mentionné quand quelqu'un d'autre le roll.",
        )

    async def _add_collection(self, ctx: commands.Context, collection: Collection) -> None:
        # One collection per player: a new one replaces the old.
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        previous = await _wished_collection(gid, ctx.author.id)
        if previous == collection:
            await ctx.send(f"Tu souhaites déjà la collection **{collection.label}**.")
            return
        async with SessionLocal() as session:
            await session.execute(
                delete(CollectionWish).where(
                    CollectionWish.guild_id == gid, CollectionWish.user_id == ctx.author.id
                )
            )
            await session.execute(
                insert(CollectionWish)
                .values(guild_id=gid, user_id=ctx.author.id, collection=collection.label)
                .on_conflict_do_nothing()
            )
            await session.commit()
        replaced = f" (à la place de **{previous.label}**)" if previous else ""
        await ctx.send(
            f"Collection souhaitée : **{collection.label}**{replaced}. "
            "Tu seras mentionné quand quelqu'un d'autre roll une de ses espèces que tu n'as pas encore.",
        )

    @wish.command(name="remove", description="Retire un animal ou ta collection de ta wishlist.")
    @app_commands.describe(animal="L'animal ou la collection à retirer")
    async def wish_remove(self, ctx: commands.Context, *, animal: str):
        if ctx.guild is None:
            await ctx.send("Utilise cette commande dans un serveur.")
            return
        gid = await worlds.scope(ctx.guild.id, ctx.author.id)
        await ctx.defer()

        collection = _parse_collection(animal, await worlds.player_world(ctx.guild.id, ctx.author.id))
        if collection is not None:
            if await _wished_collection(gid, ctx.author.id) != collection:
                await ctx.send(f"Tu ne souhaites pas la collection **{collection.label}**.")
                return
            async with SessionLocal() as session:
                await session.execute(
                    delete(CollectionWish).where(
                        CollectionWish.guild_id == gid, CollectionWish.user_id == ctx.author.id
                    )
                )
                await session.commit()
            await ctx.send(f"Collection retirée de ta wishlist : **{collection.label}**.")
            return

        found = _find(await _wishlist(gid, ctx.author.id), animal)
        if found is None:
            await ctx.send(f"Il n'y a aucun « {animal} » dans ta wishlist.")
            return
        async with SessionLocal() as session:
            await session.execute(
                delete(Wish).where(
                    Wish.guild_id == gid, Wish.user_id == ctx.author.id, Wish.animal_id == found.id
                )
            )
            await session.commit()
        await ctx.send(f"Retiré de ta wishlist : **{found.name}**.")

    @wish_add.autocomplete("animal")
    async def wish_add_autocomplete(self, interaction: discord.Interaction, current: str):
        async with SessionLocal() as session:
            gid = await worlds.player_scope(session, interaction.guild.id, interaction.user.id) if interaction.guild else None
            names = sorted(a.name for a in await worlds.pool(session, gid) if not a.boss)
            world = await worlds.world_of(session, gid) if gid is not None else 1
        # Collections first, so they show up even before typing.
        return _choices([f"{COLLECTION_PREFIX}{c.label}" for c in collections_of(world)] + list(names), current)

    @wish_remove.autocomplete("animal")
    async def wish_remove_autocomplete(self, interaction: discord.Interaction, current: str):
        if interaction.guild is None:
            return []
        gid = await worlds.scope(interaction.guild.id, interaction.user.id)
        names = [a.name for a in await _wishlist(gid, interaction.user.id)]
        collection = await _wished_collection(gid, interaction.user.id)
        if collection is not None:
            names.insert(0, f"{COLLECTION_PREFIX}{collection.label}")
        return _choices(names, current)


async def setup(bot: commands.Bot):
    await bot.add_cog(Wishes(bot))
