"""TTPBot's Council switches (Council Tools -> Races & tournaments -> TTPBot, 2026-12-07).

Council saves one record in Z1RR.Data; the site render publishes it as
https://z1rracing.com/ttpbot-settings.json; this reads that file every minute
and keeps the last good copy on disk. Until a record has been saved there is no
file, and every switch reads the environment exactly as it did before:

- ``communityRooms``: stand in for SahasrahBot (TTPBOT_COMMUNITY_ROOMS).
- ``tournaments``: the Autumn, Torneo Corto and TTP season tournament runners
  (Z1RR_AUTUMN_ENABLED, Z1RR_CORTO_ENABLED, Z1RR_TTP_ENABLED).
- ``grace``: grace minutes tracked, and enforced (TTPBOT_GRACE_ENABLED,
  TTPBOT_GRACE_ENFORCED).
- ``reminders``: what a TTP nightly room is told before its start
  (config.REMINDER_SCHEDULE).

Once there is a record it wins over the environment for all four. Off unless
Z1RR_TTPBOT_SETTINGS_URL names the file: a rehearsal copy and the zora process
never read it. Z1RR.Data's test/fixtures/ttpbot-settings-contract.json is the
contract every copy of the check below is held to.
"""

import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path

import aiohttp

from .config import REMINDER_SCHEDULE

logger = logging.getLogger(__name__)

#: Every minute: the file is small, and a switch should not wait five.
REFRESH_SECONDS = 60
FETCH_TIMEOUT_SECONDS = 10
EVENTS = ('autumn', 'corto', 'ttp')
REMINDER_COUNT = 8
REMINDER_MINUTES = 60
REMINDER_LENGTH = 300
FIELDS = ('communityRooms', 'tournaments', 'grace', 'reminders')
_ENV_SWITCHES = {
    'communityRooms': 'TTPBOT_COMMUNITY_ROOMS',
    'autumn': 'Z1RR_AUTUMN_ENABLED',
    'corto': 'Z1RR_CORTO_ENABLED',
    'ttp': 'Z1RR_TTP_ENABLED',
}


def _on(value):
    return (value or '').strip().lower() in ('1', 'true', 'yes', 'on')


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _exactly(value, keys):
    return isinstance(value, dict) and set(value) == set(keys)


def _one_line(message):
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in message)


def _value_problems(value):
    problems = []
    if not isinstance(value.get('communityRooms'), bool):
        problems.append('invalid communityRooms')
    tournaments = value.get('tournaments')
    if not _exactly(tournaments, EVENTS) or not all(isinstance(tournaments[e], bool) for e in EVENTS):
        problems.append('invalid tournaments')
    grace = value.get('grace')
    if (not _exactly(grace, ('enabled', 'enforced')) or not isinstance(grace['enabled'], bool)
            or not isinstance(grace['enforced'], bool)):
        problems.append('invalid grace')
    elif grace['enforced'] and not grace['enabled']:
        problems.append('grace minutes can be enforced only while they are tracked')
    reminders = value.get('reminders')
    if not isinstance(reminders, list) or len(reminders) > REMINDER_COUNT:
        return problems + ['reminders: a list of at most {}'.format(REMINDER_COUNT)]
    seen = set()
    for index, reminder in enumerate(reminders):
        at = 'reminder {}'.format(index + 1)
        if not _exactly(reminder, ('minutesBefore', 'message')):
            problems.append('{}: minutesBefore and message required'.format(at))
            continue
        minutes, message = reminder['minutesBefore'], reminder['message']
        if not _is_int(minutes) or not 0 <= minutes <= REMINDER_MINUTES:
            problems.append('{}: minutes before must be a whole number from 0 to {}'.format(at, REMINDER_MINUTES))
        elif minutes in seen:
            problems.append('{}: two reminders at {} minutes'.format(at, minutes))
        if _is_int(minutes):
            seen.add(minutes)
        if (not isinstance(message, str) or not message.strip()
                or len(message.strip()) > REMINDER_LENGTH or not _one_line(message)):
            problems.append('{}: message must be one line of 1 to {} characters'.format(at, REMINDER_LENGTH))
    return problems


def validate_snapshot(snapshot):
    """Problems with a published snapshot; empty when valid. Same contract as every reader."""
    if not isinstance(snapshot, dict):
        return ['snapshot must be an object']
    problems = []
    if not _is_int(snapshot.get('schemaVersion')) or snapshot.get('schemaVersion') != 1:
        problems.append('unsupported schema')
    if not _is_int(snapshot.get('revision')) or snapshot['revision'] < 1:
        problems.append('invalid revision')
    if not isinstance(snapshot.get('updatedAt'), str) or not snapshot['updatedAt']:
        problems.append('invalid updatedAt')
    extra = [key for key in snapshot if key not in ('schemaVersion', 'revision', 'updatedAt') + FIELDS]
    if extra:
        problems.append('unexpected field {}'.format(extra[0]))
    missing = [key for key in FIELDS if key not in snapshot]
    if missing:
        return problems + ['invalid {}: missing'.format(key) for key in missing]
    problems.extend(_value_problems(snapshot))
    reminders = snapshot['reminders'] if isinstance(snapshot['reminders'], list) else []
    minutes = [r.get('minutesBefore') if isinstance(r, dict) else None for r in reminders]
    if any(not (_is_int(a) and _is_int(b) and b < a) for a, b in zip(minutes, minutes[1:])):
        problems.append('reminders must be listed latest first')
    if any(isinstance(r, dict) and isinstance(r.get('message'), str) and r['message'] != r['message'].strip()
           for r in reminders):
        problems.append('reminder message must be trimmed')
    return problems


def describe(snapshot):
    """One log line for a record, so the journal says what TTPBot is running."""
    tournaments = snapshot['tournaments']
    grace = snapshot['grace']
    return 'revision {}: stand-in {}; tournaments {}; grace {}; {} reminder(s)'.format(
        snapshot['revision'],
        'on' if snapshot['communityRooms'] else 'off',
        ', '.join('{} {}'.format(e, 'on' if tournaments[e] else 'off') for e in EVENTS),
        'enforced' if grace['enforced'] else 'tracked' if grace['enabled'] else 'off',
        len(snapshot['reminders']))


class CouncilSettings:
    """The published record, the last good copy of it, and the environment beneath both."""

    def __init__(self, url, cache_path):
        self.url = url
        self.cache_path = cache_path
        self._snapshot = None
        self._last_problem = None

    @property
    def configured(self):
        """Whether this process reads Council's switches at all."""
        return bool(self.url)

    @property
    def snapshot(self):
        return self._snapshot

    def install(self, snapshot):
        """Take a copy already known to be valid."""
        if self._snapshot != snapshot:
            logger.info('Council settings %s', describe(snapshot))
        self._snapshot = snapshot

    def clear(self):
        """Back to the environment (tests)."""
        self._snapshot = None
        self._last_problem = None

    # -- The switches. Each reads the record when there is one, the environment when not.

    def community_rooms(self, environ=None):
        if self._snapshot is not None:
            return self._snapshot['communityRooms']
        return _on((os.environ if environ is None else environ).get(_ENV_SWITCHES['communityRooms']))

    def tournament(self, event, environ=None):
        if event not in EVENTS:
            raise ValueError('unknown tournament event {!r}'.format(event))
        if self._snapshot is not None:
            return self._snapshot['tournaments'][event]
        return _on((os.environ if environ is None else environ).get(_ENV_SWITCHES[event]))

    def grace(self, tracked, enforced):
        """(tracked, enforced): the record's, or the environment's as the bot read it at startup."""
        if self._snapshot is not None:
            grace = self._snapshot['grace']
            return grace['enabled'], grace['enforced']
        return bool(tracked), bool(tracked and enforced)

    def reminders(self):
        """[(minutes before, message)], latest first."""
        if self._snapshot is not None:
            return [(r['minutesBefore'], r['message']) for r in self._snapshot['reminders']]
        return list(REMINDER_SCHEDULE)

    # -- Reading the file.

    def load_cache(self):
        """The last good copy from disk, so a restart needs nothing from the network."""
        if not self.configured or not self.cache_path:
            return
        try:
            snapshot = json.loads(self.cache_path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as exc:
            logger.warning('Council settings cache unreadable: %s', exc)
            return
        problems = validate_snapshot(snapshot)
        if problems:
            logger.warning('Council settings cache ignored: %s', problems[0])
            return
        self.install(snapshot)

    async def refresh(self, session):
        """Fetch, check whole, then take it. Anything short of that keeps what we have."""
        async with session.get(self.url, timeout=aiohttp.ClientTimeout(total=FETCH_TIMEOUT_SECONDS)) as response:
            if response.status == 404 and self._snapshot is None:
                # Nothing saved in Council yet: the environment is the setting.
                self._say_once('none', logging.INFO, 'Council settings: none published yet, so the environment applies')
                return
            if response.status != 200:
                raise RuntimeError('HTTP {}'.format(response.status))
            text = await response.text()
        snapshot = json.loads(text)
        problems = validate_snapshot(snapshot)
        if problems:
            raise ValueError('invalid file: {}'.format(problems[0]))
        self.install(snapshot)
        self._write_cache(text)
        self._last_problem = None

    def _say_once(self, problem, level, message, *args):
        """Log a problem when it starts, not every minute it lasts."""
        if self._last_problem != problem:
            logger.log(level, message, *args)
        self._last_problem = problem

    def _write_cache(self, text):
        if not self.cache_path:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.cache_path.parent, prefix='.{}.'.format(self.cache_path.name))
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                handle.write(text)
            os.replace(temporary, self.cache_path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    async def run(self):
        """Keep the copy fresh for the life of the process. Nothing here can stop the bot."""
        if not self.configured:
            return
        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    await self.refresh(session)
                except Exception as exc:
                    self._say_once(str(exc), logging.WARNING,
                                   'Council settings not refreshed; keeping the last good copy: %s', exc)
                await asyncio.sleep(REFRESH_SECONDS)


def _default_cache_path():
    data_dir = (os.environ.get('TTPBOT_DATA_DIR') or '').strip()
    return Path(data_dir) / 'ttpbot-settings.json' if data_dir else None


settings = CouncilSettings(
    (os.environ.get('Z1RR_TTPBOT_SETTINGS_URL') or '').strip() or None,
    _default_cache_path(),
)
