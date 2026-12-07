"""TTPBOT_COMMUNITY_ROOMS: TTPBot standing in for SahasrahBot in every z1r room.

SahasrahBot stopped joining z1r rooms at the end of November 2026, and the
community's `!flags` went unanswered. With the switch on, TTPBot joins the
community's rooms as well as its own, greets them with their own line and
answers `!help` with only what a community race uses. Off, nothing changes.
"""

import asyncio
import logging
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ttpbot.bot import TTPBot
from ttpbot.handler import COMMUNITY_WELCOME_MESSAGE, GENERIC_WELCOME_MESSAGE
from ttpbot.provider import RacetimeProvider
from ttpbot.room_policy import community_rooms_enabled

from tests.test_handler_commands import FakeWebSocket, command_handler
from tests.test_matchup import BOGIE, DROOIS, fake_api

LOG = logging.getLogger('community-rooms-test')
ON = {'TTPBOT_COMMUNITY_ROOMS': 'true'}


def room(name='z1r/sunken-snake-6158', status='open', goal='Beat the game', info=''):
    return {'name': name, 'status': {'value': status}, 'goal': {'name': goal},
            'category': {'slug': 'z1r'}, 'info_bot': info, 'info_user': info}


def ttp_room():
    return room('z1r/jolly-eagle-0565', goal='TTP Season 5',
                info='TTP Season 5 | Scheduled: Sat Dec 05, 06:00 PM EST')


def bot():
    instance = TTPBot.__new__(TTPBot)
    instance.provider = RacetimeProvider('https://racetime.gg', 'z1r')
    instance.logger = LOG
    instance.handlers = {}
    instance.state = {}
    instance.races = {}
    instance.access_token = 'token'
    return instance


class Switch(unittest.TestCase):
    def test_off_unless_it_says_on(self):
        for value in ('', 'false', '0', 'off', 'no', 'maybe'):
            self.assertFalse(community_rooms_enabled({'TTPBOT_COMMUNITY_ROOMS': value}), value)
        self.assertFalse(community_rooms_enabled({}))
        for value in ('1', 'true', 'TRUE', ' yes ', 'on'):
            self.assertTrue(community_rooms_enabled({'TTPBOT_COMMUNITY_ROOMS': value}), value)


class ZoraRefuses(unittest.TestCase):
    """ZORA's category is all ZORA's already; the switch there is a misconfiguration."""

    def test_a_zora_process_will_not_start_with_it_on(self):
        from ttpbot.zora import startup_problems
        config = SimpleNamespace(category_slug='zora', discord_webhook_url=None, data_dir='/var/lib/ttpbot-zora')
        self.assertEqual(startup_problems(ON, config),
                         ['TTPBOT_COMMUNITY_ROOMS is on; a zora process runs no z1r features'])
        self.assertEqual(startup_problems({}, config), [])
        self.assertEqual(startup_problems(ON, SimpleNamespace(category_slug='z1r')), [])


class Handles(unittest.TestCase):
    def test_off_a_community_room_is_left_alone(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertFalse(bot().should_handle(room()))
            self.assertTrue(bot().should_handle(ttp_room()))

    def test_on_every_open_room_is_handled(self):
        with patch.dict('os.environ', ON, clear=True):
            self.assertTrue(bot().should_handle(room()))
            self.assertTrue(bot().should_handle(ttp_room()))
            self.assertFalse(bot().should_handle(room(status='finished')))
            self.assertFalse(bot().should_handle(room(status='cancelled')))

    def test_a_rehearsal_copy_still_joins_only_its_own_rooms(self):
        with patch.dict('os.environ', {**ON, 'TTPBOT_REHEARSAL': 'true'}, clear=True):
            instance = bot()
            instance.ttp_runner = None
            self.assertFalse(instance.should_handle(room()))


class Startup(unittest.TestCase):
    def started(self, environ):
        instance = bot()
        instance.league_enabled = True
        names = []

        def create_task(coro):
            names.append(getattr(coro, '__qualname__', 'mock'))
            if hasattr(coro, 'close') and asyncio.iscoroutine(coro):
                coro.close()

        instance.loop = SimpleNamespace(create_task=create_task, set_exception_handler=lambda handler: None,
                                        run_forever=lambda: None)
        instance.ttp_runner = None
        for builder in ('_build_league_scheduler', '_build_nightly_booths', '_build_autumn_runner',
                        '_build_corto_runner', '_build_ttp_runner'):
            setattr(instance, builder, MagicMock(return_value=None))
        with patch.dict('os.environ', environ, clear=True), patch('ttpbot.bot.season_record'), \
                patch('ttpbot.bot.flagset_registry'):
            instance.run()
        return names

    def test_on_unlisted_rooms_are_scanned_beside_refresh_races(self):
        names = self.started(ON)
        self.assertIn('Bot.refresh_races', names)
        self.assertIn('TTPBot.join_category_rooms', names)
        self.assertIn('TTPBot.race_scheduler', names)

    def test_off_there_is_no_scan(self):
        names = self.started({})
        self.assertIn('Bot.refresh_races', names)
        self.assertNotIn('TTPBot.join_category_rooms', names)


class Joins(unittest.IsolatedAsyncioTestCase):
    def scanning(self, names):
        instance = bot()
        instance.loop = asyncio.get_running_loop()
        instance._category_room_names = AsyncMock(return_value=names)
        instance._read_room = AsyncMock(side_effect=lambda name, label: room(name))
        instance.create_handler = MagicMock(return_value=SimpleNamespace(handle=AsyncMock()))
        return instance

    async def test_an_unlisted_room_is_joined_once(self):
        with patch.dict('os.environ', ON, clear=True):
            instance = self.scanning(['z1r/unlisted-room-0001'])
            await instance._join_category_rooms_once()
            await instance._join_category_rooms_once()
        instance._read_room.assert_awaited_once_with('z1r/unlisted-room-0001', label='Community rooms')
        instance.create_handler.assert_called_once()
        self.assertIn('z1r/unlisted-room-0001', instance.handlers)

    async def test_a_listed_room_is_left_to_refresh_races(self):
        """Both loops joining one room would put two TTPBots in it."""
        with patch.dict('os.environ', ON, clear=True):
            instance = self.scanning(['z1r/listed-room-0002'])
            instance.races = {'z1r/listed-room-0002': {}}
            await instance._join_category_rooms_once()
        instance._read_room.assert_not_awaited()
        instance.create_handler.assert_not_called()

    async def test_a_room_refresh_races_lists_during_the_read_is_left_to_it(self):
        with patch.dict('os.environ', ON, clear=True):
            instance = self.scanning(['z1r/listed-room-0003'])

            async def read(name, label):
                instance.races = {name: {}}
                return room(name)

            instance._read_room = AsyncMock(side_effect=read)
            await instance._join_category_rooms_once()
        instance.create_handler.assert_not_called()


class Room(unittest.IsolatedAsyncioTestCase):
    async def begun(self, data, environ):
        handler = command_handler()
        handler.data = data
        handler.state = {}
        handler.ws = FakeWebSocket()
        handler.reminders_sent = set()
        handler.reminder_task = None
        with patch.dict('os.environ', environ, clear=True):
            await handler.begin()
        return handler

    async def test_on_a_room_ttpbot_did_not_open_is_a_community_room(self):
        handler = await self.begun(room(), ON)
        self.assertTrue(handler.community_room)

    async def test_off_or_in_its_own_rooms_nothing_changes(self):
        self.assertFalse((await self.begun(room(), {})).community_room)
        with patch('ttpbot.handler.find_nearest_scheduled_race', return_value=None):
            self.assertFalse((await self.begun(ttp_room(), ON)).community_room)


def community_handler():
    handler = command_handler()
    handler.state = {}
    handler.reminders_sent = set()
    handler.ttp_scheduled_room = False
    handler.community_room = True
    return handler


class Greeting(unittest.IsolatedAsyncioTestCase):
    async def test_a_community_room_gets_its_own_greeting(self):
        handler = community_handler()
        await handler.chat_history({'messages': []})
        self.assertEqual(handler.messages, [
            "Hi, I'm TTPBot. I can help with seed rolling, hash confirmation, "
            "and more. Type !help to see available commands."])
        self.assertTrue(handler.state['welcomed'])

    async def test_the_greeting_is_not_repeated_after_a_reconnect(self):
        handler = community_handler()
        await handler.chat_history({'messages': [
            {'is_bot': True, 'bot': 'TTPBot', 'message_plain': COMMUNITY_WELCOME_MESSAGE}]})
        self.assertEqual(handler.messages, [])

    async def test_ttpbots_own_rooms_keep_their_greeting(self):
        handler = community_handler()
        handler.community_room = False
        await handler.chat_history({'messages': []})
        self.assertEqual(handler.messages, [GENERIC_WELCOME_MESSAGE])


class Help(unittest.IsolatedAsyncioTestCase):
    async def test_a_community_room_lists_what_a_community_race_uses(self):
        handler = community_handler()
        await handler.ex_help([], {})
        self.assertEqual(handler.messages, ['\n'.join([
            'TTPBot commands:',
            '    !flags <flagstring>         Roll a seed with your flag string',
            '    !race <preset>              Roll a preset',
            '    !ttp5                       Random TTP Season 5 preset',
            '    !ttp5uphill / !ttp5muffle / !ttp5pick5  TTP5 presets directly',
            '    !cancel                     Clear the rolled seed to roll again',
            "    !summary <flagstring>       Summarize flags (default: this room's seed)",
            '    !matchup <racer1> <racer2>  Head-to-head record from Randometrics',
        ])])

    async def test_ttpbots_own_rooms_keep_the_full_list(self):
        handler = community_handler()
        handler.community_room = False
        await handler.ex_help([], {})
        for line in ('!optout', '!ttpbot', '!ttp4', '!z1rr', '!grace', '!schedule'):
            self.assertIn(line, handler.messages[0])


class Matchup(unittest.IsolatedAsyncioTestCase):
    """A community room knows the stats as Randometrics; TTPBot's own rooms keep "the Z1RR stats"."""

    async def replies(self, community, racers, names=('nobody', 'bogie'), **api):
        handler = community_handler()
        handler.community_room = community
        with patch('ttpbot.matchup.fetch_json', new=fake_api(racers, **api)):
            await handler.ex_matchup(list(names), {})
        return handler.messages

    async def test_a_community_room_says_randometrics(self):
        self.assertEqual(await self.replies(True, [BOGIE]), ['No racer named nobody in Randometrics.'])
        self.assertEqual(await self.replies(True, [], down=True),
                         ["Couldn't reach Randometrics right now. Try again in a bit."])
        self.assertEqual(await self.replies(True, [BOGIE, DROOIS], ('bogie', 'droois'), summary={'common': 3}),
                         ["Couldn't read Randometrics for that matchup right now."])

    async def test_ttpbots_own_rooms_keep_the_z1rr_stats(self):
        self.assertEqual(await self.replies(False, [BOGIE]), ['No racer named nobody in the Z1RR stats.'])


class StandingIn(unittest.IsolatedAsyncioTestCase):
    async def test_flags_rolls_while_sahasrahbot_is_away(self):
        handler = community_handler()
        with patch('ttpbot.handler.asyncio.sleep', new=AsyncMock()), \
                patch('ttpbot.handler.random.randint', return_value=42):
            await handler.ex_flags(['oJ5LOsot2OL6WwQr15hZEaydl!XDICR45idnq'], {})
        self.assertEqual(handler.messages[0], 'Seed: 42 - Flags: oJ5LOsot2OL6WwQr15hZEaydl!XDICR45idnq')
        self.assertTrue(handler.seed_rolled)

    async def test_once_sahasrahbot_speaks_ttpbot_steps_aside(self):
        handler = community_handler()
        await handler.chat_history({'messages': [
            {'is_bot': True, 'bot': 'SahasrahBot', 'user': None,
             'message_plain': "Hi!  I'm SahasrahBot, your friendly robotic elder."}]})
        handler.messages.clear()
        with patch('ttpbot.handler.asyncio.sleep', new=AsyncMock()):
            await handler.ex_flags(['oJ5LOsot2OL6WwQr15hZEaydl!XDICR45idnq'], {})
        self.assertEqual(handler.messages, [])
        self.assertFalse(handler.seed_rolled)


if __name__ == '__main__':
    unittest.main()
