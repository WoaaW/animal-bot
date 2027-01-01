"""Per-player preferences (/settings, bot/cogs/settings.py), stored in
PlayerSettings. Each setting lists its choices as (value, French label),
the first being the default."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from .models import PlayerSettings

NOTIFY_CHOICES = (("ping", "Ping dans le salon"), ("dm", "Message privé"), ("off", "Désactivé"))


@dataclass(frozen=True)
class Setting:
    key: str  # PlayerSettings column
    label: str
    emoji: str
    help: str
    choices: tuple[tuple[str | int, str], ...]

    @property
    def default(self):
        return self.choices[0][0]

    def label_of(self, value) -> str:
        return next((label for v, label in self.choices if v == value), str(value))


SETTINGS = (
    Setting(
        "wish_notify", "Wishes", "⭐",
        "Quand quelqu'un d'autre roll une espèce de ta wishlist.",
        NOTIFY_CHOICES,
    ),
    Setting(
        "collection_notify", "Collection souhaitée", "📚",
        "Quand quelqu'un d'autre roll une espèce qui manque à ta collection souhaitée.",
        NOTIFY_CHOICES,
    ),
    Setting(
        "default_rolls", "Rolls par défaut", "🎲",
        "Combien de rolls fait `/rc` sans nombre.",
        tuple((n, f"{n} roll{'s' if n > 1 else ''}") for n in range(1, 6)),
    ),
    Setting(
        "multi_display", "Affichage des multi-rolls", "🗂️",
        "Comment `/rc 5` affiche ses résultats.",
        (
            ("compact", "Fiches courtes, l'une après l'autre"),
            ("full", "Fiches complètes, l'une après l'autre"),
            ("table", "Tableau avec un bouton par roll"),
        ),
    ),
    Setting(
        "gifts", "Cadeaux reçus", "🎁",
        "Quand on te fait un cadeau, sans rien demander en échange.",
        (("ask", "Me demander"), ("accept", "Accepter automatiquement"), ("refuse", "Refuser")),
    ),
    Setting(
        "wish_autoremove", "Wish sauvé", "🧹",
        "Quand tu sauves une espèce de ta wishlist.",
        (("on", "La retirer de ma wishlist"), ("off", "La garder dans ma wishlist")),
    ),
)
SETTING_BY_KEY = {s.key: s for s in SETTINGS}
DEFAULTS = {s.key: s.default for s in SETTINGS}


async def get_settings(session: AsyncSession, guild_id: int, user_id: int) -> dict:
    """The player's settings, defaults filled in."""
    return (await settings_of(session, guild_id, [user_id]))[user_id]


async def settings_of(session: AsyncSession, guild_id: int, user_ids) -> dict[int, dict]:
    """Settings of several players at once (e.g. every wisher of a roll)."""
    user_ids = list(set(user_ids))
    found = {}
    if user_ids:
        rows = (
            await session.execute(
                select(PlayerSettings).where(
                    PlayerSettings.guild_id == guild_id, PlayerSettings.user_id.in_(user_ids)
                )
            )
        ).scalars()
        found = {row.user_id: {key: getattr(row, key) for key in DEFAULTS} for row in rows}
    return {u: found.get(u, dict(DEFAULTS)) for u in user_ids}


async def set_setting(session: AsyncSession, guild_id: int, user_id: int, key: str, value) -> None:
    """Change one setting (upsert). Refuses unknown keys or values. Doesn't commit."""
    setting = SETTING_BY_KEY[key]
    if value not in {v for v, _ in setting.choices}:
        raise ValueError(f"{value!r} n'est pas un choix de {key}")
    await session.execute(
        insert(PlayerSettings)
        .values(guild_id=guild_id, user_id=user_id, **{key: value})
        .on_conflict_do_update(index_elements=["guild_id", "user_id"], set_={key: value})
    )
