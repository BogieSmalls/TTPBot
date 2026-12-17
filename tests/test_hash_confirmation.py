"""Hash confirmation: any entrant may propose a hash or confirm one, streaming or not.

Driven through chat_message as racetime drives it. Someone racetime lists only
because they asked to join or were invited has not entered, and neither has a
spectator: their hashes and confirmations are ignored.
"""

import unittest
from unittest.mock import patch

from ttpbot.handler import TTPRaceHandler
from tests.test_handler_commands import command_handler

INFO = 'Seed: 1234 - Flags: 143oNtDD4PAvB!U8nSk4mxFW0br2w5YUspe7sx'


def entrant(name, status='not_ready', stream_live=False):
    return {'user': {'name': name}, 'status': {'value': status}, 'stream_live': stream_live}


def hash_handler(*entrants):
    handler = command_handler()
    handler.data = {'name': 'z1rr/test-room', 'info_bot': INFO, 'entrants': list(entrants)}
    handler.pending_hash = None
    handler.pending_hash_user = None
    handler.ready_entrants = set()
    handler.recap_data = {'hash_items': None, 'hash_proposer': None, 'hash_confirmer': None,
                          'hash_confirm_method': None, 'self_confirm_attempts': [], 'pbs': []}
    return handler


class HashConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for item in (patch.object(TTPRaceHandler, '_log_chat'),
                     patch('ttpbot.handler._save_learned_alias')):
            item.start()
            self.addCleanup(item.stop)

    async def say(self, handler, user, text):
        await handler.chat_message({'message': {'message': text, 'message_plain': text, 'user': {'name': user}}})

    async def test_entrants_who_are_not_streaming_propose_and_confirm(self):
        handler = hash_handler(entrant('tallmaple'), entrant('cUstOm'))
        await self.say(handler, 'tallmaple', 'compass bow bait pb')
        await self.say(handler, 'cUstOm', 'yeah')
        self.assertEqual(handler.race_info_updates, [f'{INFO} - Hash: Compass Bow Meat PB'])
        self.assertEqual(handler.recap_data['hash_confirmer'], 'cUstOm')
        self.assertEqual(handler.recap_data['hash_confirm_method'], 'chat')

    async def test_a_streamer_still_counts(self):
        handler = hash_handler(entrant('A', stream_live=True), entrant('B', status='ready', stream_live=True))
        await self.say(handler, 'A', 'bomb key fairy raft')
        await self.say(handler, 'B', 'confirm')
        self.assertEqual(handler.race_info_updates, [f'{INFO} - Hash: Bomb Key Fairy Raft'])

    async def test_every_entered_status_counts(self):
        for status in ('not_ready', 'ready', 'in_progress', 'done', 'dnf', 'dq'):
            with self.subTest(status=status):
                handler = hash_handler(entrant('A'), entrant('B', status=status))
                await self.say(handler, 'A', 'bomb key fairy raft')
                await self.say(handler, 'B', 'yes')
                self.assertEqual(len(handler.race_info_updates), 1)

    async def test_someone_who_has_not_entered_does_not_count(self):
        for status in ('requested', 'invited', 'declined'):
            with self.subTest(status=status):
                handler = hash_handler(entrant('A'), entrant('B', status=status, stream_live=True))
                await self.say(handler, 'B', 'bomb key fairy raft')
                self.assertIsNone(handler.pending_hash)
                await self.say(handler, 'A', 'bomb key fairy raft')
                await self.say(handler, 'B', 'yes')
                self.assertEqual(handler.race_info_updates, [])

    async def test_a_spectator_does_not_count(self):
        handler = hash_handler(entrant('A'))
        await self.say(handler, 'Spectator', 'bomb key fairy raft')
        self.assertIsNone(handler.pending_hash)
        await self.say(handler, 'A', 'bomb key fairy raft')
        await self.say(handler, 'Spectator', 'yes')
        self.assertEqual(handler.race_info_updates, [])

    async def test_the_proposer_cannot_confirm_their_own_hash(self):
        handler = hash_handler(entrant('A'), entrant('B'))
        await self.say(handler, 'A', 'bomb key fairy raft')
        await self.say(handler, 'A', 'yes')
        self.assertEqual(handler.race_info_updates, [])
        self.assertEqual(handler.recap_data['self_confirm_attempts'], ['A'])


if __name__ == '__main__':
    unittest.main()
