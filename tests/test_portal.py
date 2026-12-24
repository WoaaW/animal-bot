"""The supplied animation stays intact and a key unlock is reported only once."""
import struct
import discord
import unittest
from unittest.mock import AsyncMock

import support
from bot import worlds
from bot.cogs.portal import PORTAL_GIF, announce_rescue, notify_unlock, portal_message
from bot.models import Animal, Rescue


class PortalTests(unittest.IsolatedAsyncioTestCase):
    def test_enlarged_gif_and_attachment(self):
        self.assertEqual(PORTAL_GIF[:6], b"GIF89a")
        self.assertEqual(struct.unpack_from("<HH", PORTAL_GIF, 6), (640, 640))
        # Graphic control blocks: 16 frames at 100 ms each.
        self.assertEqual(PORTAL_GIF.count(b"\x21\xf9\x04"), 16)
        self.assertIn(b"NETSCAPE2.0", PORTAL_GIF)
        self.assertEqual(PORTAL_GIF[-1:], b";")
        message = portal_message()
        try:
            self.assertEqual(message["embed"].image.url, "attachment://portail.gif")
            self.assertEqual(message["file"].fp.read(), PORTAL_GIF)
        finally:
            message["file"].close()

    async def test_first_unlock_attaches_portal_to_public_rescue(self):
        send = AsyncMock()
        await announce_rescue(send, "T-rex sauvé !", 2)
        send.assert_awaited_once()
        args = send.await_args
        self.assertEqual(args.args, ("T-rex sauvé !",))
        self.assertFalse(args.kwargs.get("ephemeral", False))
        self.assertEqual(args.kwargs["embed"].image.url, "attachment://portail.gif")
        self.assertEqual(args.kwargs["file"].filename, "portail.gif")

    async def test_regular_rescue_has_no_portal(self):
        send = AsyncMock()
        await announce_rescue(send, "Animal sauvé !", None)
        send.assert_awaited_once()
        self.assertNotIn("file", send.await_args.kwargs)
        self.assertNotIn("embed", send.await_args.kwargs)

    async def test_failed_attachment_falls_back_to_public_text(self):
        error = discord.Forbidden(type("Response", (), {"status": 403, "reason": "Forbidden"})(), "no attachments")
        send = AsyncMock(side_effect=[error, None])
        await announce_rescue(send, "T-rex sauvé !", 2)
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args.args, ("T-rex sauvé !",))
        self.assertNotIn("file", send.await_args.kwargs)

    async def test_private_notification(self):
        send = AsyncMock()
        await notify_unlock(send, ephemeral=True)
        args = send.await_args.kwargs
        self.assertTrue(args["ephemeral"])
        self.assertEqual(args["file"].filename, "portail.gif")
        args["file"].close()


class UnlockTests(support.DatabaseFileTests):
    async def test_only_first_committed_unlock_notifies(self):
        async with self.sessions() as session:
            self.assertIsNone(await worlds.record_key_acquisition(session, 100, 1, "Other"))
            self.assertEqual(await worlds.record_key_acquisition(session, 100, 1, "Tyrannosaurus rex"), 2)
            await session.rollback()
            self.assertEqual(await worlds.record_key_acquisition(session, 100, 1, "Tyrannosaurus rex"), 2)
            await session.commit()
        async with self.sessions() as session:
            self.assertIsNone(await worlds.record_key_acquisition(session, 100, 1, "Tyrannosaurus rex"))
            self.assertEqual(await worlds.unlocked_worlds(session, 100, 1), 2)
            self.assertEqual(await worlds.record_key_acquisition(session, 100, 2, "Tyrannosaurus rex"), 2)

    async def test_legacy_unlock_only_reports_once(self):
        async with self.sessions() as session:
            rex = Animal(name="T-rex", scientific_name="Tyrannosaurus rex", rarity="dinosaur", world=1)
            session.add(rex)
            await session.flush()
            session.add(Rescue(guild_id=100, user_id=1, animal_id=rex.id, appeal=3))
            await session.commit()
            gained = []
            self.assertEqual(await worlds.unlocked_worlds(session, 100, 1, newly_unlocked=gained), 2)
            self.assertEqual(gained, [2])
            gained.clear()
            await worlds.unlocked_worlds(session, 100, 1, newly_unlocked=gained)
            self.assertEqual(gained, [])
