"""TTP presets and their aliases, typed in chat as a racer would.

None of these has a method of its own any more: each is a shortcut in the flag
registry, and these tests read the built-in floor (no copy of the registry loaded).
"""
import unittest
from unittest.mock import AsyncMock, patch

from ttpbot.config import PRESET_ALIASES, SEED_PRESETS
from ttpbot.flag_summary import format_summary
from ttpbot.handler import SAHASRAHBOT_ROLLS, TTPRaceHandler

from tests.test_flagset_registry import fresh, use
from tests.test_handler_commands import command_handler

UPHILL = '143oNtDD4Pw3Yw6SRryTCXlqTsRz2fxg4s4pJW'
TTP5 = ('ttp5uphill', 'ttp5muffle', 'ttp5pick5')


async def say(handler, text):
    handler.state = {}
    with use(fresh()), patch('ttpbot.handler.asyncio.sleep', new=AsyncMock()):
        await handler.chat_message({'message': {'message': text, 'message_plain': text, 'user': {'name': 'Racer'}}})


class TTP5PresetTests(unittest.IsolatedAsyncioTestCase):
    async def test_each_ttp5_command_rolls_its_preset(self):
        for command in TTP5:
            handler = command_handler()

            await say(handler, f'!{command}')

            self.assertTrue(handler.seed_rolled)
            self.assertTrue(handler.messages[0].startswith(
                f'{command} - Flags: {SEED_PRESETS[command]} Seed: '
            ))

    async def test_ttp5_picks_one_of_the_three(self):
        handler = command_handler()

        with patch('ttpbot.handler.random.choice', return_value='ttp5pick5') as choice:
            await say(handler, '!ttp5')

        choice.assert_called_once_with(list(TTP5))
        self.assertTrue(handler.messages[0].startswith('ttp5pick5 - Flags: '))

    async def test_ttp5_hands_sahasrahbot_the_flags_rather_than_rolling(self):
        # SahasrahBot has no TTP5 presets. Rolling would risk two seeds;
        # silence would leave the command unanswered. Before any copy of the
        # registry loads there is no full name, so the shortcut stands in.
        handler = command_handler()
        handler.sahasrahbot_present = True

        await say(handler, '!ttp5uphill')

        self.assertFalse(handler.seed_rolled)
        self.assertEqual(handler.messages, [
            f'ttp5uphill flags: {UPHILL} -- roll with !flags {UPHILL}',
        ])

    def test_no_preset_has_a_method_of_its_own(self):
        for command in (*TTP5, 'ttp4rp', 'ttp4hopla', 'ttp4consternation', 'tc34', 'torneocorto31', 'ttp5mufflerug'):
            self.assertFalse(hasattr(TTPRaceHandler, f'ex_{command}'), command)


class AliasTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_alias_is_a_command_for_its_preset(self):
        for alias, preset in PRESET_ALIASES.items():
            handler = command_handler()

            await say(handler, f'!{alias}')

            self.assertTrue(
                handler.messages[0].startswith(f'{preset} - Flags: {SEED_PRESETS[preset]} Seed: '),
                alias,
            )

    async def test_alias_hands_off_with_sahasrahbot_present(self):
        handler = command_handler()
        handler.sahasrahbot_present = True

        await say(handler, '!ttp4rr')

        self.assertTrue(handler.messages[0].startswith(f'ttp4rr flags: {SEED_PRESETS["ttp4rp"]} '))

    async def test_what_sahasrahbot_rolls_itself_stays_silent(self):
        for command in SAHASRAHBOT_ROLLS:
            handler = command_handler()
            handler.sahasrahbot_present = True

            await say(handler, f'!{command.upper()}')

            self.assertEqual(handler.messages, [], command)
            self.assertFalse(handler.seed_rolled, command)

    async def test_what_sahasrahbot_rolls_itself_rolls_without_it(self):
        handler = command_handler()

        await say(handler, '!ttp4rp')

        self.assertTrue(handler.messages[0].startswith(f'ttp4rp - Flags: {SEED_PRESETS["ttp4rp"]} Seed: '))

    async def test_race_accepts_an_alias(self):
        handler = command_handler()

        await say(handler, '!race TTP5UphillBattle')

        self.assertTrue(handler.messages[0].startswith(f'ttp5uphill - Flags: {UPHILL} Seed: '))

    def test_aliases_point_at_real_presets_and_do_not_shadow_commands(self):
        for alias, preset in PRESET_ALIASES.items():
            self.assertIn(preset, SEED_PRESETS)
            self.assertNotIn(alias, SEED_PRESETS)


class SummaryByPresetTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_accepts_a_preset_or_alias(self):
        for name in ('ttp5uphill', 'TTP5UphillBattle', 'leagueweek4'):
            handler = command_handler()

            await say(handler, f'!summary {name}')

            preset = PRESET_ALIASES.get(name.lower(), name.lower())
            self.assertEqual(handler.messages, format_summary(SEED_PRESETS[preset]), name)


class TTPFlagsTests(unittest.IsolatedAsyncioTestCase):
    async def test_lists_ttp5_presets_and_the_season_rules(self):
        handler = command_handler()

        await say(handler, '!ttpflags')

        text = handler.messages[0]
        for expected in ('!ttp5 ', '!ttp5uphill -- Uphill Battle', '!ttp5muffle -- Muffle Rug',
                         '!ttp5pick5 -- Pick 5', 'mutual agreement'):
            self.assertIn(expected, text)
        self.assertNotIn('ttp4', text)

    def test_ttp5_presets_decode(self):
        for preset in TTP5:
            format_summary(SEED_PRESETS[preset])


if __name__ == '__main__':
    unittest.main()
