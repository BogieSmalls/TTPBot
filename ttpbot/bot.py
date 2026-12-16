import asyncio
from datetime import datetime, timedelta
import os
import re
from urllib.parse import urlsplit

import aiohttp
import websockets.exceptions

from racetime_bot import Bot

from .config import (
    ROOM_OPEN_MINUTES_BEFORE,
    TIMEZONE,
    WEBHOOK_MINUTES_BEFORE,
)
from .flagset_registry import registry as flagset_registry, zora_registry
from .handler import TTPRaceHandler
from .paths import data_dir as configured_data_dir, runtime_path
from .schedule import get_upcoming_races, race_goal_for_time, race_info_for_time, slate_date, slot_name
from .season_record import seasons as season_record
from .council_settings import settings as council_settings
from .room_policy import (  # noqa: F401 -- preflight and tests import these from here
    community_rooms_enabled, is_corto_room, is_autumn_room, is_league_room, is_own_room,
    is_ttp_scheduled_room, is_ttp_tournament_room,
)
from .state import DestinationStateStore, UNCERTAIN_RACE
from . import rehearsal
from . import zora

from .provider import ProviderConfigurationError

# A racetime.gg room the Race Viewer on z1rracing.com can show: live while it
# runs, replayed from the racers' recordings afterward.
VIEWER_ROOM = re.compile(r'^https://racetime\.gg/(z1r/[a-z0-9]+(?:-[a-z0-9]+)*)/?$')
# Discord's SUPPRESS_EMBEDS: the room's preview card only cluttered the post.
SUPPRESS_EMBEDS = 4

def build_state_stores(provider, data_directory=None):
    if provider is None:
        raise ValueError('a validated Racetime provider is required for scheduler state')
    root = configured_data_dir() if data_directory is None else data_directory
    created = DestinationStateStore('created_races.json', provider.destination_key,
                                    'created_races', data_dir=root)
    sent = DestinationStateStore('sent_webhooks.json', provider.destination_key,
                                 'sent_webhooks', data_dir=root)
    return created, sent



def race_room_form_data(scheduled_time):
    """Return Racetime form fields for a scheduled TTP room."""
    return {
        'goal': race_goal_for_time(scheduled_time),
        'info_bot': race_info_for_time(scheduled_time),
        'invitational': 'false',
        'unlisted': 'false',
        'start_delay': '15',
        'time_limit': '4',
        'streaming_required': 'true',
        'auto_start': 'true',
        'allow_prerace_chat': 'true',
        'allow_midrace_chat': 'true',
        'allow_non_entrant_chat': 'true',
        'chat_message_delay': '0',
        'hide_comments': 'true',
    }


class TTPBot(Bot):
    """
    Extends racetime_bot.Bot with a scheduling loop that creates
    Triforce Triple Play race rooms 30 minutes before their scheduled start.
    """

    scan_races_every = 10

    def __init__(self, *args, provider=None, discord_webhook_url=None,

                 race_seekers_role_id=None, data_dir=None,
                 created_race_store=None, sent_webhook_store=None,
                 league_enabled=False, league_schedule_url=None,
                 league_matchups_url=None,
                 league_discord_webhook_url=None,
                 league_results_enabled=False,
                 grace_enabled=False, grace_enforced=False, grace_season='',
                 league_discord_bot_token=None,
                 league_scheduling_channel_id=None, **kwargs):
        self.provider = provider
        self.discord_webhook_url = discord_webhook_url
        self.race_seekers_role_id = race_seekers_role_id
        self.league_enabled = league_enabled
        self.league_schedule_url = league_schedule_url
        self.league_matchups_url = league_matchups_url
        self.league_results_enabled = league_results_enabled
        self.league_discord_webhook_url = league_discord_webhook_url
        self.league_discord_bot_token = league_discord_bot_token
        self.league_scheduling_channel_id = league_scheduling_channel_id
        self.data_dir = data_dir or configured_data_dir()
        if created_race_store is None or sent_webhook_store is None:
            default_created, default_sent = build_state_stores(provider, data_dir)
            created_race_store = created_race_store or default_created
            sent_webhook_store = sent_webhook_store or default_sent
        self.created_race_store = created_race_store
        self.sent_webhook_store = sent_webhook_store
        super().__init__(*args, **kwargs)
        # After super(): self.logger is the base class's, and data_dir is set
        # above, so the ledger lands beside the other state files.
        self.grace_enforced = grace_enforced
        self.grace_ledger = None
        # Built whenever Council can switch grace on, so a switch needs no
        # restart; each room asks council_settings whether to use it.
        if grace_enabled or council_settings.configured:
            from .grace import GraceLedger
            self.grace_ledger = GraceLedger(
                os.path.join(self.data_dir, 'grace.json'),
                grace_season or 'default', self.logger)
        # Handlers are built by racetime_bot with no link back here.
        TTPRaceHandler.grace_ledger = self.grace_ledger
        TTPRaceHandler.grace_tracked = bool(grace_enabled)
        TTPRaceHandler.grace_enforced = grace_enforced
        TTPRaceHandler.results_recorder = self._build_results_recorder()
        TTPRaceHandler.autumn_results = None
        TTPRaceHandler.corto_results = None
        TTPRaceHandler.ttp_results = None
        TTPRaceHandler.ttp_engine = None
        TTPRaceHandler.ttp_live_ops = None
        TTPRaceHandler.ttp_room_url = None
        self.created_races = self._load_created_races()
        self.sent_webhooks = self._load_sent_webhooks()
        self.tc_preferences = self._build_tc_preferences()
        TTPRaceHandler.tc_preferences = self.tc_preferences

    def _build_tc_preferences(self):
        try:
            from .tc_preferences import TcPreferences
            return TcPreferences.from_env(os.environ, lambda: self.created_races)
        except Exception:
            self.logger.error('TC chat choices are off (configuration unusable); race scheduling is unaffected', exc_info=True)
            return None

    def _load_created_races(self):
        return self.created_race_store.load()

    def _save_created_races(self):
        self.created_race_store.save(self.created_races)

    def _load_sent_webhooks(self):
        return set(self.sent_webhook_store.load())

    def _save_sent_webhooks(self):
        self.sent_webhook_store.save({key: True for key in self.sent_webhooks})

    def get_handler_class(self):
        return TTPRaceHandler

    def get_handler_kwargs(self, ws_conn, state):
        return {
            'conn': ws_conn,
            'logger': self.logger,
            'state': state,
            'command_prefix': '!',
        }

    #: The TTP tournament runner, once run() has built it.
    ttp_runner = None

    def _own_rooms(self):
        runner = self.ttp_runner
        return rehearsal.own_room_names(getattr(getattr(runner, 'scheduler', None), 'created', None))

    def should_handle(self, race_data):
        """Handle the rooms this bot scheduled, and the community's when standing in.

        The z1r category on racetime.gg is shared with the wider Z1R
        community, so TTPBot stays out of races it did not open unless
        TTPBOT_COMMUNITY_ROOMS has it stand in for SahasrahBot. A rehearsal
        copy goes further: only the rooms its own engine had it open.
        """
        if not super().should_handle(race_data):
            return False
        if self._zora_mode():
            # ZORA's category is ZORA's alone, so every open room is one to serve.
            return True
        if rehearsal.enabled():
            return race_data.get('name') in self._own_rooms()
        return community_rooms_enabled() or is_own_room(race_data)

    def _zora_mode(self):
        """Whether this process serves ZORA's own category (ttpbot/zora.py)."""
        provider = getattr(self, 'provider', None)
        return provider is not None and zora.is_zora_category(provider.category)

    def _build_results_recorder(self):
        """Construct the results recorder, or None if it is switched off.

        Kept separate from the scheduler: a room that finishes is recorded
        whoever opened it, including rooms opened by hand and rooms the bot
        only rejoined after a restart.
        """
        if not (self.league_enabled and self.league_results_enabled):
            self.logger.info('League result recording is off')
            return None
        try:
            from .config import DEFAULT_ARCHIVES_URL
            from .league.results import ResultsRecorder
            from .league.roster import load_roster
            from .league.database_source import configured_source
            database_source = configured_source(os.environ, load_roster(), self.logger)

            store = DestinationStateStore(
                'league_results.json', self.provider.destination_key,
                'league_results', data_dir=self.data_dir)
            self.logger.info('League result recording is enabled')
            provider = self.provider

            async def room_reader(race_data):
                # The room as it stands after the settle, read the same way the
                # bot reads every room: through the provider, not a guessed URL.
                name = str(race_data.get('name') or '').strip('/')
                if not name:
                    return None
                async with aiohttp.request('get', provider.http_url('/' + name + '/data'),
                                           timeout=aiohttp.ClientTimeout(total=10)) as response:
                    return await response.json() if response.status == 200 else None

            return ResultsRecorder(
                context_store=DestinationStateStore('league_room_context.json', self.provider.destination_key,
                    'league_room_context', data_dir=self.data_dir),
                result_url=os.environ.get('Z1RR_LEAGUE_RESULTS_URL', '').strip(),
                result_token=os.environ.get('Z1RR_LEAGUE_RESULTS_TOKEN', '').strip(),
                roster=load_roster(),
                store=store,
                logger=self.logger,
                archives_url=DEFAULT_ARCHIVES_URL,
                schedule_url=self.league_schedule_url,
                fetcher=database_source.rows_for_url if database_source else None,
                # Long enough for a racer to undo a finish and forfeit, as
                # Antlerz44 did on 2026-10-08, before anything is filed.
                settle_seconds=120,
                room_reader=room_reader,
            )
        except Exception:
            # A results recorder that cannot be built must not stop races
            # being run; the results simply stay manual, as they were.
            self.logger.exception('League results recorder unavailable')
            return None

    def _build_league_scheduler(self):
        """Construct the League scheduler, or None if it cannot start."""
        try:
            from .chat_context import ChatContextPublisher
            from .league.crew import CrewDirectory, booth_token_from_env
            from .league.roster import load_roster
            from .league.scheduler import LeagueScheduler, ScheduleSource
            from .league.scheduling_threads import DiscordThreads

            roster = load_roster()
            root = self.data_dir
            # 0640: the Council war room reads these to tell a room it
            # confirmed from a room it only recognised by the racers in it.
            # They are racetime room URLs, which racetime publishes anyway.
            created = DestinationStateStore(
                'league_races.json', self.provider.destination_key,
                'league_created_races', data_dir=root, mode=0o640)
            webhooks = DestinationStateStore(
                'league_webhooks.json', self.provider.destination_key,
                'league_sent_webhooks', data_dir=root)
            thread_store = DestinationStateStore(
                'league_threads.json', self.provider.destination_key,
                'league_scheduling_threads', data_dir=root)
            source = ScheduleSource(
                self.league_schedule_url, roster, self.logger,
                matchups_url=self.league_matchups_url)
            from .league.database_source import configured_source
            source = configured_source(os.environ, roster, self.logger) or source
            # Crew identity comes from the configured always-on owner.
            # Unconfigured is fine - the announcement falls back to names.
            crew = CrewDirectory(
                cache_path=runtime_path('league_crew.json', env=os.environ),
                logger=self.logger,
                environment=os.environ.get('Z1RR_ROSTER_ENVIRONMENT', '').strip(),
            )
            return LeagueScheduler(
                bot=self, source=source, created_store=created,
                webhook_store=webhooks,
                webhook_url=self.league_discord_webhook_url, logger=self.logger,
                crew=crew,
                threads=DiscordThreads(
                    self.league_discord_bot_token,
                    self.league_scheduling_channel_id, self.logger),
                thread_store=thread_store,
                result_context_store=DestinationStateStore('league_room_context.json', self.provider.destination_key,
                    'league_room_context', data_dir=root),
                results_recorder=TTPRaceHandler.results_recorder,
                chat_context=ChatContextPublisher.from_env(os.environ, self.logger),

                roster_url=os.environ.get('Z1RR_ROSTER_URL', '').strip(),
                roster_token=os.environ.get('Z1RR_ROSTER_TOKEN', '').strip(),
                # The relay runs on this host, so the wake is a loopback call
                # and needs no OCI credentials here.
                relay_wake_url=os.environ.get('Z1RR_RELAY_URL', '').strip(),
                relay_wake_token=os.environ.get('Z1RR_WAKE_TOKEN', '').strip(),
                wake_target=(os.environ.get('Z1RR_WAKE_TARGET', '').strip()
                             or 'production'),
                booth_url=os.environ.get('Z1RR_CONTROL_PLANE_URL', '').strip(),
                booth_token=booth_token_from_env(os.environ),
                coop_four_racer_booth=(
                    os.environ.get('LEAGUE_COOP_FOUR_RACER_BOOTH', '').strip().lower()
                    in ('1', 'true', 'yes', 'on')),
                slate=getattr(self, 'slate', None))
        except Exception:
            self.logger.error(
                'League scheduling is off (roster or state is unusable); '
                'TTP scheduling is unaffected', exc_info=True)
            return None

    def _build_autumn_runner(self):
        return self._build_tournament_runner("autumn")

    def _build_corto_runner(self):
        return self._build_tournament_runner("corto")

    def _build_ttp_runner(self):
        return self._build_tournament_runner("ttp")

    def _build_tournament_runner(self, event):
        """Construct a tournament runner, or None if it cannot start.

        Off unless `Z1RR_<EVENT>_ENABLED` says otherwise, and off anyway without
        the engine token. With Council's TTPBot settings configured it is built
        whenever the engine is, and each tick asks council_settings whether the
        tournament is switched on, so Council turns it on or off without a restart.
        Never fatal: a tournament that cannot start must leave the League and TTP
        exactly as they were, which is why this is its own try and its own log line.
        """
        if not (council_settings.configured or council_settings.tournament(event)):
            return None
        try:
            from .autumn.wiring import build_autumn_runner

            root = self.data_dir
            stores = {
                kind: DestinationStateStore(
                    '{}.json'.format(kind.replace('autumn_', event + '_', 1)), self.provider.destination_key, kind,
                    data_dir=root)
                for kind in ('autumn_bindings', 'autumn_created_races',
                             'autumn_mirrored_times', 'autumn_sent_webhooks', 'autumn_booth_notices', 'autumn_results')
            }
            runner = build_autumn_runner(os.environ, self, self.logger,
                                         stores=stores, event=event)
            if runner.scheduler is not None:
                runner.scheduler.enabled = lambda: council_settings.tournament(event)
            setattr(TTPRaceHandler, event + '_results', runner.results)
            if event == 'ttp' and runner.configured:
                # Picks in the room: the engine, Live Ops, and the room URL the
                # result receipts use, so a start and a finish name one room.
                provider = self.provider
                TTPRaceHandler.ttp_engine = runner.engine
                TTPRaceHandler.ttp_live_ops = runner.live_ops
                TTPRaceHandler.ttp_room_url = lambda name: provider.resolve_location('/' + name.lstrip('/'))
            return runner if runner.configured else None
        except Exception:
            self.logger.error(
                '%s scheduling is off (state or configuration is unusable); '
                'League and TTP scheduling are unaffected', event, exc_info=True)
            return None

    #: Network failures that must never stop the bot.
    #:
    #: racetime_bot's own handler stops the event loop for any exception whose
    #: exact class is not in `continue_on`, and that list holds only the
    #: ConnectionClosed family - a socket that closed *after* connecting. A
    #: handshake rejected by an upstream 5xx raises InvalidStatus instead, so
    #: on 2026-09-07 a transient racetime 502 stopped the loop, the process
    #: exited 0, and `Restart=on-failure` correctly did nothing. The bot was
    #: down for two minutes with a League race 30 minutes out.
    #:
    #: Matched with isinstance, unlike the library's exact-class check, so a
    #: new websockets subclass does not reopen the same hole.
    TRANSIENT_LOOP_ERRORS = (websockets.exceptions.WebSocketException,)

    #: WebSocketExceptions that are not transient at all. Both mean the code
    #: used the socket wrongly, and pretending otherwise would spin.
    FATAL_WEBSOCKET_ERRORS = (
        websockets.exceptions.InvalidState,
        websockets.exceptions.ConcurrencyError,
    )

    def handle_exception(self, loop, context):
        """Keep the loop alive through a websocket fault, and only that.

        Deliberately narrow. refresh_races rebuilds any race handler whose
        task died within one scan cycle, so a websocket failure genuinely
        recovers on its own - but nothing else here does.

        In particular this must not swallow OSError. requests' exceptions
        inherit from it, racetime_bot's reauthorize() loop has no try/except
        of its own, and suppressing that would kill the token refresh forever
        while leaving a process systemd still considers healthy. Letting the
        loop stop is the better outcome there: with Restart=always the service
        comes back with a working token.
        """
        exception = context.get('exception')
        if (
            isinstance(exception, self.TRANSIENT_LOOP_ERRORS)
            and not isinstance(exception, self.FATAL_WEBSOCKET_ERRORS)
        ):
            self.logger.warning(
                'Transient network error, continuing: %r (%s)',
                exception, context.get('message', ''),
            )
            return
        super().handle_exception(loop, context)

    def run(self):
        """Add the race scheduler task alongside the standard bot tasks."""
        # Before the scheduler first looks: a restart mid-Season 6 must not open a tick on Season 5.
        season_record.load_cache()
        self.loop.create_task(self.reauthorize())
        if rehearsal.enabled():
            self._run_rehearsal()
            return
        if self._zora_mode():
            self._run_zora()
            return
        # Council's switches, before anything asks one: the last good copy, then every minute.
        council_settings.load_cache()
        self.loop.create_task(council_settings.run())
        self.loop.create_task(self.refresh_races())
        if council_settings.configured or community_rooms_enabled():
            # refresh_races reads the public list, which leaves unlisted rooms out.
            # With Council's switch the scan runs always, and skips a pass while off.
            self.logger.info('Standing in for SahasrahBot: %s', 'joining every room in {}'.format(
                self.provider.category) if community_rooms_enabled() else 'off for now (Council can switch it on)')
            self.loop.create_task(self.join_category_rooms())
        self.loop.create_task(self.race_scheduler())
        self.loop.create_task(flagset_registry.run())
        self.loop.create_task(season_record.run())
        # Each channel's coming races across League, the tournaments and TTP Nightly, so a
        # booth booking can size its encoder for the races that follow it on its channel.
        from .booth_slate import ChannelSlate
        self.slate = ChannelSlate()
        scheduler = None
        if self.league_enabled:
            scheduler = self._build_league_scheduler()
            if scheduler is not None:
                self.logger.info('League scheduling is enabled')
                self.loop.create_task(scheduler.run())
        self.nightly = self._build_nightly_booths(getattr(scheduler, 'crew', None))
        autumn = self._build_autumn_runner()
        if autumn is not None:
            self.logger.info('Autumn tournament scheduling is %s', self._switch_state('autumn'))
            self.loop.create_task(autumn.run())
        corto = self._build_corto_runner()
        if corto is not None:
            self.logger.info('Torneo Corto scheduling is %s', self._switch_state('corto'))
            self.loop.create_task(corto.run())
        ttp = self._build_ttp_runner()
        if ttp is not None:
            self.logger.info('TTP season tournament scheduling is %s', self._switch_state('ttp'))
            self.ttp_runner = ttp
            self.loop.create_task(ttp.run())
        self.loop.set_exception_handler(self.handle_exception)
        self.loop.run_forever()

    def _run_rehearsal(self):
        """The rehearsal copy: the TTP tournament runner and its own rooms, nothing else.

        No nightly room scheduler, no category scan (its rooms are unlisted, and
        every other room belongs to production), no League, Autumn or Corto.
        """
        self.logger.warning('TTPBOT_REHEARSAL is on: TTP tournament rooms from this engine only')
        self.loop.create_task(flagset_registry.run())
        self.loop.create_task(season_record.run())
        ttp = self._build_ttp_runner()
        if ttp is None:
            self.logger.error('Rehearsal: the TTP tournament runner is not configured, so nothing will run')
        else:
            self.ttp_runner = ttp
            self.loop.create_task(ttp.run())
        self.loop.create_task(self.join_own_rooms())
        self.loop.set_exception_handler(self.handle_exception)
        self.loop.run_forever()

    async def join_own_rooms(self):
        """Rehearsal: join the rooms this bot opened, by URL, every scan."""
        while True:
            try:
                await self._join_own_rooms_once()
            except Exception:
                self.logger.error('Rehearsal: joining own rooms failed', exc_info=True)
            await asyncio.sleep(self.scan_races_every)

    async def _read_room(self, name, label='Rehearsal'):
        try:
            async with aiohttp.request('get', self.provider.http_url('/' + name + '/data'),
                                       timeout=aiohttp.ClientTimeout(total=10)) as response:
                return await response.json() if response.status == 200 else None
        except Exception:
            self.logger.warning('%s: could not read %s', label, name, exc_info=True)
            return None

    async def _join_own_rooms_once(self):
        for name in sorted(self._own_rooms()):
            if name in self.handlers:
                continue
            race_data = await self._read_room(name)
            if not race_data or name in self.handlers or not self.should_handle(race_data):
                continue
            handler = self.create_handler(race_data)
            self.handlers[name] = self.loop.create_task(handler.handle())
            self.handlers[name].add_done_callback(lambda _task, key=name: self.handlers.pop(key, None))

    def _run_zora(self):
        """Zora mode: ZORA presets and every room in the category, nothing else.

        No nightly room scheduler, League, tournaments or grace minutes: those are
        the z1r category's. Rooms are found with the bot's own token, so unlisted
        ones are joined too.
        """
        self.logger.info('Zora mode: joining every room in %s', self.provider.category)
        self.loop.create_task(zora_registry.run())
        self.loop.create_task(self.join_category_rooms())
        self.loop.set_exception_handler(self.handle_exception)
        self.loop.run_forever()

    async def join_category_rooms(self):
        """Join every open room in the category, every scan.

        Zora mode's only way in. A z1r process standing in for SahasrahBot runs
        it beside refresh_races for the unlisted rooms that one never sees.
        """
        while True:
            try:
                await self._join_category_rooms_once()
            except Exception:
                self.logger.error('%s: joining rooms failed', self._scan_label(), exc_info=True)
            await asyncio.sleep(self.scan_races_every)

    def _scan_label(self):
        return 'Zora mode' if self._zora_mode() else 'Community rooms'

    @staticmethod
    def _switch_state(event):
        """How a built runner's startup line reads: Council may have it switched off."""
        return 'enabled' if council_settings.tournament(event) else 'ready, switched off for now'

    def _left_to_refresh_races(self, name):
        """A listed z1r room is refresh_races' to join.

        Both loops joining it would put two handlers in one room. refresh_races
        fills self.races before it checks any room, and nothing here awaits
        between this check and creating a handler, so a room is only ever
        joined by one of them.
        """
        return not self._zora_mode() and name in (getattr(self, 'races', None) or {})

    async def _category_room_names(self):
        """The category's current rooms, unlisted ones included.

        The public `/<category>/data` leaves unlisted rooms out; `/o/<category>/data`
        lists them for a token belonging to one of the category's bots. If that
        call fails, the public list still finds the listed rooms.
        """
        category, label = self.provider.category, self._scan_label()
        for path, headers in (('/o/{}/data'.format(category), {'Authorization': 'Bearer ' + self.access_token}),
                              ('/{}/data'.format(category), {})):
            try:
                async with aiohttp.request('get', self.provider.http_url(path), headers=headers,
                                           timeout=aiohttp.ClientTimeout(total=10)) as response:
                    if response.status == 200:
                        races = (await response.json()).get('current_races') or []
                        return [race.get('name') for race in races if race.get('name')]
                    self.logger.warning('%s: %s answered HTTP %s', label, path, response.status)
            except Exception:
                self.logger.warning('%s: could not list %s', label, path, exc_info=True)
        return []

    async def _join_category_rooms_once(self):
        if not self._zora_mode() and not community_rooms_enabled():
            # Council has the stand-in off. Rooms already joined keep TTPBot until they end.
            return
        label = self._scan_label()
        for name in await self._category_room_names():
            if name in self.handlers or self._left_to_refresh_races(name):
                continue
            race_data = await self._read_room(name, label=label)
            if (not race_data or name in self.handlers or self._left_to_refresh_races(name)
                    or not self.should_handle(race_data)):
                continue
            self.logger.info('%s: joining %s', label, name)
            handler = self.create_handler(race_data)
            self.handlers[name] = self.loop.create_task(handler.handle())
            self.handlers[name].add_done_callback(lambda _task, key=name: self.handlers.pop(key, None))

    def _build_nightly_booths(self, crew):
        """TTP Nightly booths for the races Council staffs, or None when off (the default)."""
        env = os.environ
        if env.get('TTPBOT_NIGHTLY_BOOTHS_ENABLED', '').strip().lower() not in ('1', 'true', 'yes', 'on'):
            return None
        try:
            from .league.crew import CrewDirectory, booth_token_from_env
            from .nightly import NightlyBooths
            if crew is None:
                crew = CrewDirectory(cache_path=runtime_path('league_crew.json', env=env), logger=self.logger,
                                     environment=env.get('Z1RR_ROSTER_ENVIRONMENT', '').strip())
            nightly = NightlyBooths(
                owner_url=env.get('COMPETITIONS_URL', '').strip(),
                owner_environment=env.get('COMPETITIONS_ENVIRONMENT', '').strip(),
                edition=env.get('TTPBOT_NIGHTLY_EDITION', '').strip(),
                actor=env.get('TTPBOT_NIGHTLY_ACTOR', '').strip(),
                reader_token=env.get('COMPETITIONS_READER_TOKEN', '').strip(),
                writer_token=env.get('COMPETITIONS_BOT_TOKEN', '').strip(),
                booth_url=env.get('Z1RR_CONTROL_PLANE_URL', '').strip(),
                booth_token=booth_token_from_env(env),
                crew=crew, logger=self.logger,
                relay_wake_url=env.get('Z1RR_RELAY_URL', '').strip(),
                relay_wake_token=env.get('Z1RR_WAKE_TOKEN', '').strip(),
                wake_target=env.get('Z1RR_WAKE_TARGET', '').strip() or 'production',
                slate=getattr(self, 'slate', None))
            if not nightly.configured or not env.get('TTPBOT_NIGHTLY_EDITION', '').strip():
                self.logger.warning('TTP Nightly booths are enabled but not configured; staying off')
                return None
            self.logger.info('TTP Nightly booths are enabled')
            return nightly
        except Exception:
            self.logger.error('TTP Nightly booths are off (configuration unusable); TTP scheduling is unaffected', exc_info=True)
            return None

    async def race_scheduler(self):
        """Check every 60 seconds if a race room needs to be opened."""
        # Wait for the first refresh_races cycle to populate self.races,
        # so _ttp_room_already_exists can detect existing rooms.
        await asyncio.sleep(self.scan_races_every + 5)
        while True:
            try:
                await self._check_and_create_races()
            except Exception:
                self.logger.error('Error in race scheduler', exc_info=True)
            await asyncio.sleep(60)

    async def _check_and_create_races(self):
        now = datetime.now(TIMEZONE)

        # Clean up stale tracking entries. A room is remembered for as long as its
        # nightly may still get a booth (three hours), so a late retry carries it.
        from .nightly import BOOTH_HOURS_AFTER_START
        # Chat opt-outs must also work late in a qualifier (the race limit is four hours).
        room_hours = 6 if getattr(self, 'tc_preferences', None) is not None else BOOTH_HOURS_AFTER_START
        room_cutoff = now - timedelta(hours=room_hours)
        cutoff = now - timedelta(hours=2)
        stale = [k for k in self.created_races if datetime.fromisoformat(k) <= room_cutoff]
        if stale:
            for key in stale:
                del self.created_races[key]
            self._save_created_races()

        stale_wh = [k for k in self.sent_webhooks if datetime.fromisoformat(k) <= cutoff]
        if stale_wh:
            for key in stale_wh:
                self.sent_webhooks.discard(key)
            self._save_sent_webhooks()

        upcoming = get_upcoming_races(now, window_minutes=ROOM_OPEN_MINUTES_BEFORE + 5)

        for race_time in upcoming:
            race_key = race_time.isoformat()
            minutes_until = (race_time - now).total_seconds() / 60

            # Create room if not yet created
            if race_key not in self.created_races:
                if minutes_until <= ROOM_OPEN_MINUTES_BEFORE:
                    race_url = await self._create_race_room(race_time)
                    if race_url:
                        self.created_races[race_key] = race_url
                        self._save_created_races()

            # Send Race Seekers webhook once the window opens.
            # Checked every scheduler tick so it survives process restarts.
            race_url = self.created_races.get(race_key, '')
            if (race_url
                    and race_url != UNCERTAIN_RACE
                    and race_key not in self.sent_webhooks
                    and minutes_until <= WEBHOOK_MINUTES_BEFORE):
                self.loop.create_task(self._send_webhook(race_time, race_url))
                self.sent_webhooks.add(race_key)
                self._save_sent_webhooks()

        # A nightly Council featured gets its booth in the tick that creates its room (T-30),
        # and is retried until three hours after its start (a late booking still goes on stream).
        nightly = getattr(self, 'nightly', None)
        if nightly is not None:
            from .nightly import races_in_booth_window, races_in_heads_up_window
            # Before any booth asks: a booking carries the channel's later races, nightlies included.
            try:
                await nightly.publish_slate(now)
            except Exception:
                self.logger.warning('TTP Nightly slate unavailable; booths are unaffected', exc_info=True)
            # T-35: a booth already on the channel gets the nightly ready to roll into.
            for race_time in races_in_heads_up_window(now):
                await nightly.maybe_prepare_booth(race_time, now)
            for race_time in races_in_booth_window(now):
                race_url = self.created_races.get(race_time.isoformat(), '')
                room = race_url if race_url and race_url != UNCERTAIN_RACE else None
                await nightly.maybe_open_booth(race_time, room, now)
            await nightly.register_upcoming(now)

    async def _create_race_room(self, scheduled_time):
        """Create a room through the configured Racetime provider."""
        formatted = scheduled_time.strftime('%a %b %d, %I:%M %p %Z')
        self.logger.info('Creating race room for %s', formatted)

        try:
            async with aiohttp.request(
                method='post',
                url=self.provider.http_url(
                    f'/o/{self.provider.category}/startrace'
                ),
                headers={
                    'Authorization': f'Bearer {self.access_token}',
                    'Content-Type': 'application/x-www-form-urlencoded',
                },
                data=race_room_form_data(scheduled_time),
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status == 201:
                    room_url = self.provider.resolve_location(
                        resp.headers.get('Location')
                    )
                    self.logger.info('Race room created: %s', room_url)
                    return room_url
                self.logger.error(
                    'Race provider rejected room creation (HTTP %d)',
                    resp.status,
                )
        except (asyncio.TimeoutError, aiohttp.ClientConnectionError) as exc:
            recovered = await self._recover_uncertain_room(scheduled_time)
            if recovered:
                self.logger.warning('Recovered room after uncertain provider response')
                return recovered
            self.logger.error(
                'Room creation outcome is uncertain; persisted fail-closed marker (%s)',
                type(exc).__name__,
            )
            return UNCERTAIN_RACE
        except (ProviderConfigurationError, aiohttp.ClientError,
                TypeError) as exc:
            self.logger.error(
                'Race room creation failed safely (%s)', type(exc).__name__
            )
        return None

    async def _recover_uncertain_room(self, scheduled_time):
        """Read current rooms once; never blindly retry an uncertain POST."""
        try:
            async with aiohttp.request(
                method='get',
                url=self.provider.http_url(
                    '/{}/data'.format(self.provider.category)
                ),
                headers={'Authorization': f'Bearer {self.access_token}'},
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json(content_type=None)
            races = data.get('current_races', []) if isinstance(data, dict) else []
            expected_info = race_info_for_time(scheduled_time)
            matches = []
            for race in races:
                if not isinstance(race, dict) or race.get('info_bot') != expected_info:
                    continue
                raw_url = race.get('url')
                if not raw_url and isinstance(race.get('name'), str):
                    raw_url = '/' + race['name'].lstrip('/')
                matches.append(self.provider.resolve_location(raw_url))
            unique = sorted(set(matches))
            return unique[0] if len(unique) == 1 else None
        except (ProviderConfigurationError, aiohttp.ClientError,
                asyncio.TimeoutError, TypeError, ValueError):
            return None

    async def _send_webhook(self, scheduled_time, race_url):
        """Post Race Seekers announcement to Discord."""
        if not self.discord_webhook_url and not self.race_seekers_role_id:
            self.logger.warning('Discord announcements are disabled')
            return False
        if not self.discord_webhook_url or not self.race_seekers_role_id:
            self.logger.error('Discord announcement configuration is incomplete')
            return False
        try:
            race_url = self.provider.resolve_location(race_url)
        except ProviderConfigurationError:
            self.logger.error('Announcement room URL belongs to another destination')
            return False

        race_time = scheduled_time.time()
        name = slot_name(scheduled_time)
        if name is None:
            self.logger.warning('No race slot at %s', race_time)
            return False

        day_name = slate_date(scheduled_time.date(), race_time).strftime('%A')

        # Named links rather than bare URLs, and no preview card (Bogie,
        # 2026-10-23): racetime's embed was clutter, and the Race Viewer link
        # works before, during and after the race.
        links = [f'[Join on {urlsplit(race_url).hostname or "the race room"}]({race_url})']
        viewer = VIEWER_ROOM.match(race_url)
        if viewer:
            links.append(f'[Watch or replay](https://z1rracing.com/watch/{viewer[1]}/)')
        message = (
            f'<@&{self.race_seekers_role_id}> '
            f'{day_name} {name}: ' + ' · '.join(links)
        )
        self.logger.info('Sending webhook: %s', message)

        try:
            async with aiohttp.request(
                method='post',
                url=self.discord_webhook_url,
                json={
                    'content': message,
                    'flags': SUPPRESS_EMBEDS,
                    'allowed_mentions': {
                        'parse': [],
                        'roles': [self.race_seekers_role_id],
                    },
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status in (200, 204):
                    self.logger.info('Webhook sent successfully')
                    return True
                self.logger.error('Webhook failed (HTTP %d)', resp.status)
        except (aiohttp.ClientError, asyncio.TimeoutError, TypeError) as exc:
            self.logger.error('Webhook failed safely (%s)', type(exc).__name__)
        return False
