"""Items (worlds past the first): dropped by the raid boss (bot/raids.py),
kept in a player's bag and equipped on their copies, ITEMS_PER_ANIMAL per
copy at most. What they do isn't decided yet: for now they only exist.

An item has a kind (ITEMS) and a rarity, the boss's that dropped it."""

import random
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.orm import aliased

from .models import Item

ITEMS_PER_ANIMAL = 2


@dataclass(frozen=True)
class ItemKind:
    key: str
    label: str
    emoji: str


ITEMS = (
    ItemKind("croc", "Croc", "🦷"),
    ItemKind("griffe", "Griffe", "🪝"),
    ItemKind("carapace", "Éclat de carapace", "🛡️"),
    ItemKind("ambre", "Ambre", "🟠"),
    ItemKind("os", "Os gravé", "🦴"),
    ItemKind("plume", "Plume fossile", "🪶"),
    ItemKind("silex", "Silex taillé", "🪨"),
    ItemKind("ammonite", "Ammonite", "🐚"),
)
ITEM = {k.key: k for k in ITEMS}


def random_kind(rng: random.Random | None = None) -> str:
    return (rng or random).choice(ITEMS).key


async def give_item(session, scope: int, user_id: int, rarity: str) -> Item:
    """A new item of a random kind in the player's bag. Doesn't commit."""
    item = Item(guild_id=scope, user_id=user_id, kind=random_kind(), rarity=rarity)
    session.add(item)
    await session.flush()
    return item


async def equip(session, scope: int, user_id: int, item_id: int, rescue_id: int) -> bool:
    """Equip one of the player's items on one of their copies, moving it
    from wherever it was; False if the copy already holds ITEMS_PER_ANIMAL
    (checked inside the UPDATE, with an aliased subquery, or SQLAlchemy
    correlates it away). Doesn't commit."""
    other = aliased(Item)
    held = (
        select(func.count()).select_from(other)
        .where(other.rescue_id == rescue_id, other.id != item_id)
        .scalar_subquery()
    )
    result = await session.execute(
        update(Item)
        .where(Item.id == item_id, Item.guild_id == scope, Item.user_id == user_id, held < ITEMS_PER_ANIMAL)
        .values(rescue_id=rescue_id)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def unequip(session, scope: int, user_id: int, item_id: int) -> bool:
    """Put an equipped item back in the bag. Doesn't commit."""
    result = await session.execute(
        update(Item)
        .where(Item.id == item_id, Item.guild_id == scope, Item.user_id == user_id, Item.rescue_id.is_not(None))
        .values(rescue_id=None)
        .execution_options(synchronize_session=False)
    )
    return result.rowcount == 1


async def items_of(session, scope: int, user_id: int) -> list[Item]:
    return list(
        (
            await session.execute(
                select(Item).where(Item.guild_id == scope, Item.user_id == user_id).order_by(Item.id)
            )
        ).scalars()
    )


async def equipped_on(session, rescue_ids: list[int]) -> dict[int, list[Item]]:
    """The items equipped on each of these copies."""
    if not rescue_ids:
        return {}
    rows = (await session.execute(select(Item).where(Item.rescue_id.in_(rescue_ids)).order_by(Item.id))).scalars()
    found: dict[int, list[Item]] = {}
    for item in rows:
        found.setdefault(item.rescue_id, []).append(item)
    return found


def unequip_rescue(rescue_id):
    """The UPDATE putting back in the bag every item a copy holds (a trade)."""
    return (
        update(Item).where(Item.rescue_id == rescue_id).values(rescue_id=None)
        .execution_options(synchronize_session=False)
    )


def format_item(item: Item, rarity_label: dict[str, str]) -> str:
    kind = ITEM.get(item.kind)
    name = f"{kind.emoji} {kind.label}" if kind else item.kind
    return f"`#{item.id}` {name} · {rarity_label.get(item.rarity, item.rarity)}"

