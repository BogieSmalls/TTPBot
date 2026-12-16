import importlib
import importlib.util
import unittest
from dataclasses import replace
from types import SimpleNamespace
from tests.test_autumn_adapters import race, Log, ROOM_URL, Endpoint, Response
from ttpbot.autumn.schedule import ScheduleRow
from ttpbot.autumn.matching import RaceIdentity

class AutumnBroadcastRequestTests(unittest.TestCase):
    def test_both_trackers_and_tracker_two_only_are_supported_for_tournaments(self):
        row = replace(self.row, comms_one='', tracker='Tracker', tracker2='Bogie')
        body = self.build_request(row=row)
        self.assertEqual((body['trackerUserId'], body['tracker2UserId']), ('managed-2', 'managed-1'))
        self.assertEqual(self.build_request(row=replace(row, tracker=''))['tracker2UserId'], 'managed-1')
        self.assertIsNone(self.build_request(row=replace(row, tracker='', tracker2='')))

    def setUp(self):
        self.assertIsNotNone(importlib.util.find_spec('ttpbot.autumn.broadcast_request'))
        self.build = importlib.import_module('ttpbot.autumn.broadcast_request').build_broadcast_request
        self.race = race()
        self.row = ScheduleRow(self.race.at, '(46) ISUMatt', '(7) chessjerk', 'Bogie', '', 'Tracker', 'Z1Rracing')
        self.document = {'twitchChannels': {'ISUMatt': 'isumatt', 'chessjerk': 'chessjerk'},
                         'racetimeIds': {'ISUMatt': 'id-one', 'chessjerk': 'id-two'},
                         'ranks': {'ISUMatt': 46, 'chessjerk': 7}}
        self.crew = SimpleNamespace(user_id_for=lambda name: {'Bogie': 'managed-1', 'Tracker': 'managed-2'}.get(name))

    def build_request(self, race=None, row=None, document=None):
        return self.build(race or self.race, row or self.row, ROOM_URL,
                          self.document if document is None else document, self.crew, Log(), edition='2026', number=1)

    def test_uses_canonical_accounts_and_managed_crew_ids(self):
        body = self.build_request()
        self.assertEqual(body['requestKey'], 'tournament:autumn:2026:W1-1:game:1')
        self.assertEqual(body['raceSlug'], 'z1r/fancy-mario-1234')
        self.assertEqual(body['racers'][0], {'slot': 1, 'channel': 'isumatt', 'displayName': 'ISUMatt', 'racetimeId': 'id-one', 'tournamentSeed': '#46'})
        self.assertEqual(body['commentatorUserIds'], ['managed-1'])
        self.assertEqual(body['trackerUserId'], 'managed-2')
        self.assertEqual(body['title'], '2026 Autumn Tournament\nWinners Bracket: Round 1')

    def test_booth_title_names_the_bracket_round_and_both_finals(self):
        for match_id, label in [('W3-2', 'Winners Bracket: Round 3'),
                                ('L4-1', 'Losers Bracket: Round 4'),
                                ('GF-1', 'Grand Final'), ('GF-2', 'Grand Final: Deciding Race')]:
            with self.subTest(match_id=match_id):
                race = replace(self.race, match_id=match_id,
                               identity=RaceIdentity('autumn', match_id, 1, '2026'))
                self.assertEqual(self.build_request(race=race)['title'],
                                 '2026 Autumn Tournament\n' + label)

    def test_reschedule_keeps_identity_but_a_reset_has_its_own(self):
        from datetime import timedelta
        self.assertEqual(self.build_request()['requestKey'], self.build_request(race=replace(self.race, at=self.race.at+timedelta(days=1)))['requestKey'])
        final = replace(self.race, match_id='GF-1', identity=RaceIdentity('autumn', 'GF-1'))
        reset = replace(self.race, match_id='GF-2', identity=RaceIdentity('autumn', 'GF-2'))
        self.assertNotEqual(self.build_request(race=final)['requestKey'], self.build_request(race=reset)['requestKey'])

    def test_each_best_of_game_has_its_own_booth_key_and_visible_game_number(self):
        from ttpbot.autumn.announce import build_announcement
        from ttpbot.autumn.rooms import room_title
        for game in (1,2,3):
            race=replace(self.race,identity=RaceIdentity('autumn','W1-1',game,'2026'))
            race.room_marker='Z1RR:test'
            race.best_of=3
            payload=self.build_request(race=race)
            self.assertTrue(payload['requestKey'].endswith('game:{}'.format(game)))
            self.assertIn('Game {}'.format(game),payload['title'])
            self.assertIn('Game {}'.format(game),build_announcement(race,ROOM_URL)['content'])
            self.assertIn('Game {}'.format(game),room_title(race))

    def test_unassigned_channel_or_unknown_stream_does_not_make_a_booth(self):
        self.assertIsNone(self.build_request(row=replace(self.row, channel='')))
        missing = dict(self.document, twitchChannels={'ISUMatt': 'isumatt'})
        self.assertIsNone(self.build_request(document=missing))
        missing = dict(self.document, racetimeIds={'ISUMatt': 'id-one'})
        self.assertIsNone(self.build_request(document=missing))

    def test_the_existing_booth_transport_accepts_the_tournament_route(self):
        import asyncio
        from ttpbot.league.booth import request_booth
        endpoint = Endpoint(Response(200, json={'outcome': 'staged', 'broadcastId': 'one'}))
        answer = asyncio.run(request_booth(self.build_request(), 'https://cp.example', 'token', Log(), requester=endpoint,
                                          endpoint='/internal/relay/tournament/broadcast', label='Autumn'))
        self.assertEqual(answer.broadcast_id, 'one')
        self.assertEqual(endpoint.calls[0]['url'], 'https://cp.example/internal/relay/tournament/broadcast')
