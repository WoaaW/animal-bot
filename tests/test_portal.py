"""The supplied animation stays intact and a key unlock is reported only once."""
import hashlib
import unittest
from unittest.mock import AsyncMock

import support
from bot import worlds
from bot.cogs.portal import PORTAL_GIF, notify_unlock, portal_message
from bot.models import Animal, Rescue


class PortalTests(unittest.IsolatedAsyncioTestCase):
    def test_original_gif_bytes_and_attachment(self):
        self.assertEqual(hashlib.sha256(PORTAL_GIF).hexdigest(),
                         "e11bdd86e97d563d9408e915c8c17d36504d14386bb6ab983622113e851f5360")
        message = portal_message()
        try:
            self.assertEqual(message["embed"].image.url, "attachment://portail.gif")
            self.assertEqual(message["file"].fp.read(), PORTAL_GIF)
        finally:
            message["file"].close()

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
