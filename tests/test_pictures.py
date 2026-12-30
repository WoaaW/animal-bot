"""Pictures sent from the bot's disk (bot/pictures.py), through discord.py's
own functions: what each kind of message would send to Discord."""
import asyncio
import importlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import support  # noqa: F401  first: it sets the environment

import discord
from discord.http import handle_message_parameters
from discord.webhook.async_ import async_context

from bot import pictures

CDN = "https://cdn.discordapp.com/attachments/1/2/cat.jpg"


def card(name=None, thumbnail=None):
    embed = discord.Embed(title="Card")
    if name:
        embed.set_image(url=name if "://" in name else f"attachment://{name}")
    if thumbnail:
        embed.set_thumbnail(url=f"attachment://{thumbnail}")
    return embed


def sent(params):
    """(payload, names of the files sent) of discord.py's parameters."""
    payload = params.payload
    if params.multipart:
        payload = json.loads(params.multipart[0]["value"])
    return payload, [f.filename for f in params.files or ()]


class PicturesTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name in ("cat.jpg", "dog.jpg"):
            (Path(folder.name) / name).write_bytes(name.encode())
        patcher = patch.object(pictures, "FOLDER", Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        pictures._read.cache_clear()
        self.addCleanup(pictures._read.cache_clear)
        self.build = pictures._with_pictures(handle_message_parameters)

    def test_a_new_message_carries_its_pictures(self):
        payload, files = sent(self.build(content="x", embed=card("cat.jpg")))
        self.assertEqual(files, ["cat.jpg"])
        self.assertEqual(payload["embeds"][0]["image"]["url"], "attachment://cat.jpg")

    def test_each_file_once(self):
        _, files = sent(self.build(embeds=[card("cat.jpg", "dog.jpg"), card("cat.jpg"), card()]))
        self.assertEqual(files, ["cat.jpg", "dog.jpg"])

    def test_messages_without_pictures_are_unchanged(self):
        for kwargs in ({"content": "x"}, {"embed": card()}, {"embed": card("https://a.org/b.jpg")}, {"embeds": []}):
            self.assertEqual(sent(self.build(**kwargs)), sent(handle_message_parameters(**kwargs)))

    def test_editing_replaces_or_removes_the_former_file(self):
        missing = discord.utils.MISSING
        payload, files = sent(self.build(embed=card("dog.jpg"), attachments=missing))
        self.assertEqual((files, [a["filename"] for a in payload["attachments"]]), (["dog.jpg"], ["dog.jpg"]))
        for embed in (card(), card("https://a.org/b.jpg"), None):
            payload, files = sent(self.build(embed=embed, attachments=missing))
            self.assertEqual((files, payload["attachments"]), ([], []))
        # Only the buttons change: the embed and its picture stay.
        payload, _ = sent(self.build(view=None, embed=missing, attachments=missing))
        self.assertNotIn("attachments", payload)
        # An embed read back from the message still needs its file.
        payload, _ = sent(self.build(embed=card(CDN), attachments=missing))
        self.assertNotIn("attachments", payload)

    def test_a_missing_file_only_loses_the_picture(self):
        embed = card("cow.jpg", "cat.jpg")
        with self.assertLogs(pictures.log, "WARNING"):
            payload, files = sent(self.build(embed=embed))
        self.assertEqual(files, ["cat.jpg"])
        self.assertNotIn("image", payload["embeds"][0])
        self.assertEqual(embed.image.url, "attachment://cow.jpg")  # the caller's own is left as it was

    def test_never_out_of_the_folder(self):
        with self.assertLogs(pictures.log, "WARNING"):
            self.assertEqual(sent(self.build(embed=card("../../bot.db")))[1], [])

    def test_own_files_are_left_alone(self):
        own = discord.File(io.BytesIO(b"x"), filename="portal.gif")
        payload, files = sent(self.build(embed=card("portal.gif"), file=own))
        self.assertEqual(files, ["portal.gif"])

    def test_sending_twice_sends_the_whole_file_twice(self):
        for _ in range(2):
            with self.build(embed=card("cat.jpg")) as params:
                self.assertEqual(params.files[0].fp.read(), b"cat.jpg")


class InstallTests(unittest.TestCase):
    """The functions wrapped are those discord.py really calls."""

    def setUp(self):
        for function, modules in pictures.BUILDERS.items():
            for name in modules:
                module = importlib.import_module(name)
                patcher = patch.object(module, function, getattr(module, function))
                patcher.start()
                self.addCleanup(patcher.stop)
        patcher = patch.object(pictures, "_read", lambda name: b"picture")
        patcher.start()
        self.addCleanup(patcher.stop)
        pictures.install()
        pictures.install()  # nothing more the second time

    def test_wrapped_once(self):
        build = importlib.import_module("discord.abc").handle_message_parameters
        self.assertFalse(getattr(build.__wrapped__, "with_pictures", False))

    def test_every_module_using_a_builder_is_known(self):
        root = Path(discord.__file__).parent
        for function, modules in pictures.BUILDERS.items():
            users = {
                "discord." + ".".join(p.relative_to(root).with_suffix("").parts)
                for p in root.rglob("*.py")
                if any(f"{function}(" in line and "def " not in line for line in p.read_text().splitlines())
            }
            # The bot never uses the blocking webhooks.
            self.assertEqual(users - {"discord.webhook.sync"}, set(modules), function)

    def test_channel_send(self):
        async def run():
            http = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("stop")))
            state = SimpleNamespace(http=http, allowed_mentions=None)
            channel = discord.PartialMessageable(state=state, id=1)
            with self.assertRaisesRegex(RuntimeError, "stop"):
                await channel.send(embed=card("cat.jpg"))
            return http.send_message.await_args.kwargs["params"]

        self.assertEqual(sent(asyncio.run(run()))[1], ["cat.jpg"])

    def interaction(self):
        state = SimpleNamespace(
            http=SimpleNamespace(proxy=None, proxy_auth=None), allowed_mentions=None,
            prevent_view_updates_for=lambda _: None,
        )
        return SimpleNamespace(id=1, token="t", _state=state, _session=None, message=SimpleNamespace(id=2),
                               type=discord.InteractionType.component)

    def test_interactions(self):
        async def run(name, **kwargs):
            adapter = SimpleNamespace(create_interaction_response=AsyncMock(side_effect=RuntimeError("stop")))
            token = async_context.set(adapter)
            try:
                with self.assertRaisesRegex(RuntimeError, "stop"):
                    await getattr(discord.InteractionResponse(self.interaction()), name)(**kwargs)
            finally:
                async_context.reset(token)
            return sent(adapter.create_interaction_response.await_args.kwargs["params"])

        for name in ("send_message", "edit_message"):
            payload, files = asyncio.run(run(name, embed=card("cat.jpg")))
            self.assertEqual((files, payload["data"]["attachments"][0]["filename"]), (["cat.jpg"], "cat.jpg"), name)
        payload, _ = asyncio.run(run("edit_message", embed=card()))
        self.assertEqual(payload["data"]["attachments"], [])
        payload, _ = asyncio.run(run("send_message", embed=card()))
        self.assertNotIn("attachments", payload["data"])


if __name__ == "__main__":
    unittest.main()
