"""Council's TTPBot switches (ttpbot/council_settings.py, 2026-12-07).

Council Tools -> TTPBot saves one record in Z1RR.Data; the site publishes it as
ttpbot-settings.json. Until then every switch reads the environment as before;
after it the file wins for the stand-in, the tournament runners, grace minutes
and the nightly reminders, without a restart.
"""

import asyncio
import copy
import json
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from ttpbot import council_settings as module
from ttpbot.autumn.scheduler import AutumnScheduler
from ttpbot.config import REMINDER_SCHEDULE
from ttpbot.council_settings import CouncilSettings, describe, settings, validate_snapshot
from ttpbot.room_policy import community_rooms_enabled, ttp_tournament_enabled

from tests.test_community_rooms import bot, room
from tests.test_handler_commands import FakeWebSocket, command_handler

CONTRACT = json.loads((Path(__file__).parent / 'fixtures' / 'ttpbot-settings-contract.json').read_text(encoding='utf-8'))
BASE = CONTRACT['base']
ENV_ON = {'TTPBOT_COMMUNITY_ROOMS': 'true', 'Z1RR_AUTUMN_ENABLED': 'true', 'Z1RR_CORTO_ENABLED': 'true',
          'Z1RR_TTP_ENABLED': 'false'}


def changed(snapshot, change):
    result = copy.deepcopy(snapshot)
    for dotted, value in change.items():
        *path, last = dotted.split('.')
        node = result
        for key in path:
            node = node[int(key)] if isinstance(node, list) else node[key]
        if isinstance(node, list):
            node[int(last)] = value
        elif value is None:
            node.pop(last, None)
        else:
            node[last] = value
    return result


def record(**over):
    snapshot = copy.deepcopy(BASE)
    for key, value in over.items():
        snapshot[key] = value
    return snapshot


class Installed:
    """Give the module-wide settings a record for one test, and take it back after."""

    def __init__(self, snapshot):
        self.snapshot = snapshot

    def __enter__(self):
        settings.install(self.snapshot)

    def __exit__(self, *exc):
        settings.clear()


class Contract(unittest.TestCase):
    def test_the_base_is_valid(self):
        self.assertEqual(validate_snapshot(BASE), [])

    def test_the_contract_fixture_sorts_valid_from_invalid(self):
        for row in CONTRACT['invalid']:
            problems = validate_snapshot(changed(BASE, row['change']))
            self.assertTrue(any(row['problem'] in problem for problem in problems),
                            '{}: {}'.format(row['why'], problems))

    def test_a_true_that_is_a_number_is_not_a_switch(self):
        self.assertIn('invalid communityRooms', validate_snapshot(record(communityRooms=1)))
        self.assertIn('invalid revision', validate_snapshot(record(revision=True)))

    def test_the_log_line_says_what_is_running(self):
        self.assertEqual(describe(BASE), 'revision 3: stand-in on; tournaments autumn on, corto on, ttp off; '
                                         'grace tracked; 4 reminder(s)')


class Switches(unittest.TestCase):
    def setUp(self):
        self.settings = CouncilSettings('https://z1rracing.com/ttpbot-settings.json', None)

    def test_without_a_record_the_environment_decides(self):
        self.assertTrue(self.settings.community_rooms(ENV_ON))
        self.assertFalse(self.settings.community_rooms({}))
        self.assertTrue(self.settings.tournament('autumn', ENV_ON))
        self.assertFalse(self.settings.tournament('ttp', ENV_ON))
        self.assertEqual(self.settings.grace(True, False), (True, False))
        self.assertEqual(self.settings.grace(False, True), (False, False), 'enforced only while tracked')
        self.assertEqual(self.settings.reminders(), list(REMINDER_SCHEDULE))

    def test_a_record_wins_over_the_environment(self):
        self.settings.install(record(communityRooms=False, tournaments={'autumn': False, 'corto': True, 'ttp': True},
                                     grace={'enabled': True, 'enforced': True},
                                     reminders=[{'minutesBefore': 15, 'message': 'Fifteen.'}]))
        self.assertFalse(self.settings.community_rooms(ENV_ON))
        self.assertFalse(self.settings.tournament('autumn', ENV_ON))
        self.assertTrue(self.settings.tournament('ttp', ENV_ON))
        self.assertEqual(self.settings.grace(False, False), (True, True))
        self.assertEqual(self.settings.reminders(), [(15, 'Fifteen.')])

    def test_no_reminders_is_a_setting_not_a_fallback(self):
        self.settings.install(record(reminders=[]))
        self.assertEqual(self.settings.reminders(), [])

    def test_an_unknown_tournament_is_refused(self):
        with self.assertRaises(ValueError):
            self.settings.tournament('league')

    def test_the_room_policy_reads_the_record_unless_handed_an_environment(self):
        with patch.dict('os.environ', ENV_ON, clear=True):
            self.assertTrue(community_rooms_enabled())
            self.assertFalse(ttp_tournament_enabled())
            with Installed(record(communityRooms=False, tournaments={'autumn': True, 'corto': True, 'ttp': True})):
                self.assertFalse(community_rooms_enabled())
                self.assertTrue(ttp_tournament_enabled())
                self.assertTrue(community_rooms_enabled(ENV_ON), 'an explicit environment reads only that')
            self.assertTrue(community_rooms_enabled())


class FakeResponse:
    def __init__(self, status, body=''):
        self.status, self.body = status, body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def text(self):
        return self.body


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)

    def get(self, url, timeout=None):
        return self.responses.pop(0)


class Reading(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.cache = Path(self.directory.name) / 'ttpbot-settings.json'
        self.settings = CouncilSettings('https://z1rracing.com/ttpbot-settings.json', self.cache)

    def tearDown(self):
        self.directory.cleanup()

    async def test_a_good_file_is_taken_and_kept_on_disk(self):
        await self.settings.refresh(FakeSession(FakeResponse(200, json.dumps(BASE))))
        self.assertEqual(self.settings.snapshot, BASE)
        restarted = CouncilSettings(self.settings.url, self.cache)
        restarted.load_cache()
        self.assertEqual(restarted.snapshot, BASE)

    async def test_nothing_published_yet_is_quiet_and_leaves_the_environment(self):
        with self.assertLogs(module.logger, logging.INFO) as logs:
            await self.settings.refresh(FakeSession(FakeResponse(404)))
            await self.settings.refresh(FakeSession(FakeResponse(404)))
            module.logger.info('end')
        self.assertIsNone(self.settings.snapshot)
        self.assertEqual(sum('none published yet' in line for line in logs.output), 1)
        self.assertFalse(self.cache.exists())

    async def test_a_bad_file_or_outage_keeps_the_last_good_copy(self):
        await self.settings.refresh(FakeSession(FakeResponse(200, json.dumps(BASE))))
        bad = record(grace={'enabled': False, 'enforced': True})
        for response in (FakeResponse(200, json.dumps(bad)), FakeResponse(200, 'not json'), FakeResponse(503),
                         FakeResponse(404)):
            with self.assertRaises(Exception):
                await self.settings.refresh(FakeSession(response))
            self.assertEqual(self.settings.snapshot, BASE)
        self.assertEqual(json.loads(self.cache.read_text(encoding='utf-8')), BASE)

    async def test_a_record_saved_again_from_scratch_is_taken(self):
        """A lost record starts again at revision 1; TTPBot must not hold out for the old one."""
        await self.settings.refresh(FakeSession(FakeResponse(200, json.dumps(BASE))))
        fresh = record(revision=1, communityRooms=False)
        await self.settings.refresh(FakeSession(FakeResponse(200, json.dumps(fresh))))
        self.assertFalse(self.settings.snapshot['communityRooms'])

    def test_a_bad_cache_is_ignored(self):
        self.cache.write_text(json.dumps(record(revision=0)), encoding='utf-8')
        self.settings.load_cache()
        self.assertIsNone(self.settings.snapshot)

    def test_unconfigured_it_reads_nothing(self):
        self.cache.write_text(json.dumps(BASE), encoding='utf-8')
        off = CouncilSettings(None, self.cache)
        off.load_cache()
        self.assertIsNone(off.snapshot)
        self.assertFalse(off.configured)

    async def test_a_problem_is_logged_when_it_starts_not_every_minute(self):
        sleeps = []

        async def sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) == 3:
                raise asyncio.CancelledError

        self.settings.refresh = AsyncMock(side_effect=RuntimeError('HTTP 503'))
        with patch('ttpbot.council_settings.aiohttp.ClientSession', MagicMock()), \
                patch('ttpbot.council_settings.asyncio.sleep', sleep), \
                self.assertLogs(module.logger, logging.WARNING) as logs:
            with self.assertRaises(asyncio.CancelledError):
                await self.settings.run()
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(sleeps, [60, 60, 60])


class StandIn(unittest.IsolatedAsyncioTestCase):
    async def test_switched_off_the_scan_skips_its_pass(self):
        instance = bot()
        instance._category_room_names = AsyncMock(return_value=['z1r/unlisted-room-0001'])
        with patch.dict('os.environ', {'TTPBOT_COMMUNITY_ROOMS': 'true'}, clear=True), \
                Installed(record(communityRooms=False)):
            await instance._join_category_rooms_once()
            self.assertFalse(instance.should_handle(room()))
        instance._category_room_names.assert_not_awaited()

    def test_with_council_configured_the_scan_runs_even_while_off(self):
        from tests.test_community_rooms import Startup
        with patch.object(settings, 'url', 'https://z1rracing.com/ttpbot-settings.json'), \
                patch.object(settings, 'load_cache'), Installed(record(communityRooms=False)):
            names = Startup().started({})
        self.assertIn('TTPBot.join_category_rooms', names)
        self.assertIn('CouncilSettings.run', names)

    def test_unconfigured_nothing_new_starts(self):
        from tests.test_community_rooms import Startup
        names = Startup().started({})
        self.assertNotIn('TTPBot.join_category_rooms', names)


def scheduler(enabled):
    instance = AutumnScheduler.__new__(AutumnScheduler)
    instance.event = 'corto'
    instance.logger = logging.getLogger('council-settings-test')
    instance.tick = AsyncMock()
    instance._recover_results = AsyncMock()
    instance.enabled = enabled
    return instance


async def ticks(instance, count):
    sleeps = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == count:
            raise asyncio.CancelledError

    with patch('ttpbot.autumn.scheduler.asyncio.sleep', sleep):
        with unittest.TestCase().assertRaises(asyncio.CancelledError):
            await instance.run()


class Tournaments(unittest.IsolatedAsyncioTestCase):
    async def test_switched_off_a_runner_neither_ticks_nor_recovers(self):
        instance = scheduler(lambda: False)
        await ticks(instance, 3)
        instance.tick.assert_not_awaited()
        instance._recover_results.assert_not_awaited()

    async def test_a_switch_is_followed_on_the_next_tick_and_said_once(self):
        states = iter([True, False, False, True])
        instance = scheduler(lambda: next(states))
        with self.assertLogs('council-settings-test', logging.INFO) as logs:
            await ticks(instance, 4)
        self.assertEqual(instance.tick.await_count, 2)
        self.assertEqual(logs.output, ['INFO:council-settings-test:corto scheduling switched off in Council',
                                       'INFO:council-settings-test:corto scheduling switched on in Council'])

    async def test_a_scheduler_built_without_the_switch_is_on(self):
        instance = scheduler(None)
        del instance.enabled
        await ticks(instance, 1)
        instance.tick.assert_awaited_once()

    def test_a_runner_is_built_when_council_could_switch_it_on(self):
        instance = bot()
        instance.data_dir = tempfile.mkdtemp()
        built = MagicMock(scheduler=SimpleNamespace(), results=None, configured=True)
        with patch.dict('os.environ', {}, clear=True), \
                patch('ttpbot.autumn.wiring.build_autumn_runner', return_value=built) as build:
            self.assertIsNone(instance._build_tournament_runner('corto'), 'unconfigured and off: not built')
            build.assert_not_called()
            with patch.object(settings, 'url', 'https://z1rracing.com/ttpbot-settings.json'), \
                    Installed(record(tournaments={'autumn': True, 'corto': False, 'ttp': False})):
                self.assertIs(instance._build_tournament_runner('corto'), built)
                self.assertFalse(built.scheduler.enabled())
                settings.install(record(tournaments={'autumn': True, 'corto': True, 'ttp': False}))
                self.assertTrue(built.scheduler.enabled(), 'asked each tick, not fixed at startup')


class Rooms(unittest.IsolatedAsyncioTestCase):
    async def begun(self, ledger=None, tracked=True, enforced=False):
        handler = command_handler()
        handler.data = room('z1r/jolly-eagle-0565', goal='TTP Season 5',
                            info='TTP Season 5 | Scheduled: Sat Dec 05, 06:00 PM EST')
        handler.state = {}
        handler.ws = FakeWebSocket()
        handler.reminders_sent = set()
        handler.reminder_task = None
        handler.grace_ledger = ledger
        handler.grace_tracked = tracked
        handler.grace_enforced = enforced
        with patch.dict('os.environ', {}, clear=True), \
                patch('ttpbot.handler.find_nearest_scheduled_race', return_value=None):
            await handler.begin()
        return handler

    async def test_a_room_takes_the_reminders_council_saved_when_it_began(self):
        self.assertEqual((await self.begun()).reminder_schedule, list(REMINDER_SCHEDULE))
        with Installed(record(reminders=[{'minutesBefore': 15, 'message': 'Fifteen.'}])):
            handler = await self.begun()
        self.assertEqual(handler.reminder_schedule, [(15, 'Fifteen.')])

    async def test_grace_follows_council_once_there_is_a_record(self):
        ledger = object()
        handler = await self.begun(ledger, tracked=True, enforced=False)
        self.assertEqual(handler._grace_now(), (ledger, False))
        with Installed(record(grace={'enabled': False, 'enforced': False})):
            self.assertEqual(handler._grace_now(), (None, False))
        with Installed(record(grace={'enabled': True, 'enforced': True})):
            handler.grace_tracked = False
            self.assertEqual(handler._grace_now(), (ledger, True))
        self.assertEqual(handler._grace_now(), (None, False), 'back to the environment: not tracked')

    async def test_with_grace_off_grace_says_nothing(self):
        handler = command_handler()
        handler.grace_ledger = MagicMock()
        handler.grace_tracked = True
        with Installed(record(grace={'enabled': False, 'enforced': False})):
            await handler.ex_grace([], {'user': {'id': '1', 'name': 'A'}})
        self.assertEqual(handler.messages, [])


class Zora(unittest.TestCase):
    def test_a_zora_process_will_not_read_council_switches(self):
        from ttpbot.zora import startup_problems
        config = SimpleNamespace(category_slug='zora', discord_webhook_url=None, data_dir='/var/lib/ttpbot-zora')
        self.assertEqual(startup_problems({'Z1RR_TTPBOT_SETTINGS_URL': 'https://z1rracing.com/ttpbot-settings.json'}, config),
                         ["Z1RR_TTPBOT_SETTINGS_URL is set; Council's TTPBot switches are z1r's alone"])
        self.assertEqual(startup_problems({'Z1RR_TTPBOT_SETTINGS_URL': ''}, config), [])
