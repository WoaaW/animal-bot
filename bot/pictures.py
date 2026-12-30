"""Pictures kept on the bot's disk instead of the web: world 2's creatures
(bot/bestiary.py), whose drawings may be used in the game but not given away.

Their `Animal.image_url` is "attachment://<file>": Discord then shows the file
sent along with the message in the embed. Rather than having every command
carry files next to its embeds, `install` wraps the functions through which
discord.py builds every message, so an embed with such a URL works anywhere
like one with a web address:

- the files its embeds name are attached (each once);
- editing a message to embeds without any takes the former file away, or
  Discord would show it on its own below;
- a missing file (bot/data/pictures not copied to this machine) takes the
  picture off, with a warning, instead of failing the message;
- calls carrying their own files are left alone.

discord.py is pinned (constraints.txt); tests/test_pictures.py checks that
these functions are still where `install` looks for them."""

import functools
import importlib
import io
import logging
from pathlib import Path

import discord
from discord.utils import MISSING

log = logging.getLogger(__name__)

FOLDER = Path(__file__).parent / "data" / "pictures"  # git-ignored
LOCAL = "attachment://"
# Embeds read back from a sent message have the file's address at Discord.
UPLOADED = ("https://cdn.discordapp.com/attachments/", "https://media.discordapp.net/attachments/")
# Where discord.py uses the functions building messages.
BUILDERS = {
    "handle_message_parameters": (
        "discord.abc", "discord.channel", "discord.message", "discord.interactions", "discord.webhook.async_",
    ),
    "interaction_message_response_params": ("discord.interactions",),
}


@functools.lru_cache(maxsize=64)
def _read(name: str) -> bytes | None:
    # Path(name).name: never out of the folder.
    try:
        return (FOLDER / Path(name).name).read_bytes()
    except OSError:
        log.warning("Picture %s is missing from %s (python -m scripts.prepare_pictures)", name, FOLDER)
        return None


def _is_local(url: str | None) -> bool:
    return bool(url) and url.startswith(LOCAL)


def attach(embeds: list[discord.Embed]) -> tuple[list[discord.Embed], list[discord.File]]:
    """The embeds, without the pictures that can't be read, and the files to
    send with them."""
    files: dict[str, discord.File] = {}
    ready = []
    for embed in embeds:
        for part, change in (("image", "set_image"), ("thumbnail", "set_thumbnail")):
            url = getattr(embed, part).url
            if not _is_local(url):
                continue
            name = url.removeprefix(LOCAL)
            if name in files:
                continue
            if (data := _read(name)) is None:
                embed = getattr(embed.copy(), change)(url=None)
            else:
                files[name] = discord.File(io.BytesIO(data), filename=name)
        ready.append(embed)
    return ready, list(files.values())


def _with_pictures(build):
    @functools.wraps(build)
    def wrapper(*args, **kwargs):
        own_files = any(kwargs.get(k, MISSING) not in (MISSING, None) for k in ("file", "files", "attachments"))
        single, several = kwargs.get("embed", MISSING), kwargs.get("embeds", MISSING)
        if own_files or (single is MISSING and several is MISSING):
            return build(*args, **kwargs)
        # None or an empty list: an edit taking the embeds away.
        embeds, files = attach([e for e in ([single] if single is not MISSING else several or []) if e is not None])
        if single is not MISSING:
            kwargs["embed"] = embeds[0] if embeds else None
        else:
            kwargs["embeds"] = embeds
        if "attachments" not in kwargs:  # a new message: only edits are given it
            if files:
                kwargs["files"] = files
        elif files or not any(
            (getattr(e, part).url or "").startswith(UPLOADED) for e in embeds for part in ("image", "thumbnail")
        ):
            kwargs["attachments"] = files
        return build(*args, **kwargs)

    wrapper.with_pictures = True
    return wrapper


def install() -> None:
    """Once, before the bot starts. Doing it again changes nothing."""
    for function, modules in BUILDERS.items():
        for name in modules:
            module = importlib.import_module(name)
            build = getattr(module, function)
            if not getattr(build, "with_pictures", False):
                setattr(module, function, _with_pictures(build))
