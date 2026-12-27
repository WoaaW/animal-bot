"""The game's own emojis: images of FOLDER, uploaded as the bot's application
emojis (usable on every server, 2 000 at most) when it starts. Each Discord
application, live or test, gets its own copies, found again by name.

An image is named after what it stands for, a key of `known_keys`
(trait_vif.png); whatever has no image keeps its standard emoji. The uploaded
name ends with a hash of the file, so a changed image is uploaded again; the
former one stays at Discord, since older messages still show it.

Custom emojis are drawn in messages and in embeds' titles, descriptions and
fields, but not in footers, authors, code blocks, select labels nor
autocomplete: pass such texts through `plain`."""

import hashlib
import logging
import re
from pathlib import Path

import discord

FOLDER = Path(__file__).parent / "data" / "emojis"
SUFFIXES = (".png", ".gif", ".webp", ".jpg", ".jpeg")
MAX_BYTES = 256 * 1024  # Discord's limit
log = logging.getLogger("bot")

_custom: dict[str, str] = {}  # key → "<:name:id>"
_standard: dict[str, str] = {}  # "<:name:id>" → the standard emoji it replaces


def get(key: str, standard: str) -> str:
    """The custom emoji of `key` if there is one, else `standard`."""
    markup = _custom.get(key)
    if markup is None:
        return standard
    _standard[markup] = standard
    return markup


def plain(text: str) -> str:
    """`text` with standard emojis only."""
    return re.sub(r"<a?:\w+:\d+>", lambda m: _standard.get(m[0], ""), text)


def known_keys() -> list[str]:
    from .combat import TRAITS
    from .items import ITEMS
    from .stats import PROFILE

    return ([f"trait_{t.key}" for t in TRAITS] + [f"profile_{p.key}" for p in PROFILE.values()]
            + [f"item_{i.key}" for i in ITEMS] + ["stat_puissance_patte"])


async def sync(client: discord.Client, folder: Path = FOLDER) -> None:
    """Upload the images Discord doesn't have yet and use them all. Nothing
    here may stop the bot: what fails keeps its standard emoji."""
    images = sorted(p for p in folder.glob("*") if p.suffix.lower() in SUFFIXES)
    if not images:
        return
    known = set(known_keys())
    try:
        existing = {e.name: e for e in await client.fetch_application_emojis()}
    except Exception as exc:
        log.warning("Emojis personnalisés indisponibles : %s", exc)
        return
    uploaded = 0
    for path in images:
        key = path.stem.lower()
        if key not in known:
            log.warning("Emoji %s ignoré : nom inconnu (voir %s)", path.name, folder / "README.md")
            continue
        try:
            data = path.read_bytes()
            if len(data) > MAX_BYTES:
                log.warning("Emoji %s ignoré : %d Ko, 256 au plus", path.name, len(data) // 1024)
                continue
            name = f"{key}_{hashlib.sha256(data).hexdigest()[:6]}"
            emoji = existing.get(name)
            if emoji is None:
                emoji = await client.create_application_emoji(name=name, image=data)
                uploaded += 1
            _custom[key] = str(emoji)
        except Exception as exc:
            log.warning("Emoji %s refusé : %s", path.name, exc)
    log.info("Emojis personnalisés : %d utilisés, dont %d envoyés à l'instant", len(_custom), uploaded)
