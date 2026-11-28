import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import positioning_batch
import initialization_check
from controller import Protocol
from test_gradient import FakeSerial


class PositionSerial(FakeSerial):
    def __init__(self, chunks):
        super().__init__(chunks)
        self.is_open = False

    def open(self):
        self.is_open = True

    def close(self):
        self.is_open = False

    def reset_input_buffer(self):
        pass


class PositioningTests(unittest.TestCase):
    def execute(self, chunks):
        port = PositionSerial(chunks)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'test_tmp') as folder:
            with patch.object(positioning_batch, '__file__', str(Path(folder) / 'positioning_batch.py')):
                with patch.object(positioning_batch.serial, 'Serial', return_value=port):
                    with patch.object(positioning_batch, 'Protocol',
                                      side_effect=lambda p, j, timeout: Protocol(p, j, .005)):
                        with contextlib.redirect_stdout(io.StringIO()):
                            result = positioning_batch.main(['--tubes', '1,2'])
        self.assertFalse(port.is_open)
        return result, port.writes

    def prefix(self):
        return [b'GRIP\r\nMlabs LLMCW\r\nEND\r\n',
                b'ENABLE\r\nEND\r\n', b'RE\r\nEND\r\n', b'PZ\r\nEND\r\n']

    def test_initialize_once_and_only_record_acknowledgement(self):
        result, writes = self.execute(self.prefix() + [b'CU\r\nEND\r\n'] * 2 + [b'STOP\r\nEND\r\n'])
        self.assertFalse(result['aborted'])
        self.assertEqual(writes, [b'GRIP\n', b'ENABLE\n', b'RE\n', b'PZ\n',
                                  b'CU|1\n', b'CU|2\n', b'STOP\n'])
        self.assertTrue(result['positions']['1']['command_acknowledged'])
        self.assertFalse(result['positions']['1']['physical_position_confirmed'])

    def test_missing_reply_aborts_before_next_position(self):
        result, writes = self.execute(self.prefix())
        self.assertTrue(result['aborted'])
        self.assertNotIn(b'CU|2\n', writes)
        self.assertEqual(writes[-1], b'STOP\n')

    def test_mismatched_reply_aborts_before_next_position(self):
        result, writes = self.execute(self.prefix() + [b'PZ\r\nEND\r\n'])
        self.assertTrue(result['aborted'])
        self.assertNotIn(b'CU|2\n', writes)

    def test_stopping_state_aborts_before_position_commands(self):
        responses = self.prefix()[:2] + [b'RE\r\nSTOPING\r\nEND\r\n']
        result, writes = self.execute(responses)
        self.assertTrue(result['aborted'])
        self.assertNotIn(b'CU|1\n', writes)

    def test_identity_without_end_aborts_before_enable(self):
        result, writes = self.execute([b'GRIP\r\nMlabs LLMCW\r\n'])
        self.assertTrue(result['aborted'])
        self.assertNotIn(b'ENABLE\n', writes)


class InitializationTests(unittest.TestCase):
    def execute(self, chunks):
        port = PositionSerial(chunks)
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'test_tmp') as folder:
            with patch.object(initialization_check, '__file__', str(Path(folder) / 'initialization_check.py')):
                with patch.object(initialization_check.serial, 'Serial', return_value=port):
                    with patch.object(initialization_check, 'device_list',
                                      return_value=[dict(port='COM8', vid=0x2E8A, pid=0x0005)]):
                        with patch.object(initialization_check, 'Protocol',
                                          side_effect=lambda p, j, timeout: Protocol(p, j, .005)):
                            # Keep short simulated deadlines when the script selects its per-command timeout.
                            with patch('controller.time.monotonic', side_effect=self.clock()):
                                with patch('sys.argv', ['initialization_check.py', '--port', 'COM8']):
                                    with contextlib.redirect_stdout(io.StringIO()):
                                        code = initialization_check.main()
            logfile = next(Path(folder).rglob('*.jsonl'))
            events = [json.loads(line) for line in logfile.read_text(encoding='utf-8').splitlines()]
        self.assertFalse(port.is_open)
        return code, port.writes, events

    @staticmethod
    def clock():
        value = 0
        while True:
            value += .1
            yield value

    def test_initialization_sequence_has_no_liquid_commands(self):
        replies = [b'GRIP\r\nMlabs LLMCW\r\nEND\r\n', b'ENABLE\r\nEND\r\n',
                   b'RE\r\nEND\r\n', b'PZ\r\nEND\r\n', b'GRIP\r\nMlabs LLMCW\r\nEND\r\n']
        code, writes, _ = self.execute(replies)
        self.assertEqual(code, 0)
        self.assertEqual(writes, [b'GRIP\n', b'ENABLE\n', b'RE\n', b'PZ\n', b'GRIP\n'])

    def test_failed_identity_never_starts_homing(self):
        code, writes, _ = self.execute([])
        self.assertEqual(code, 1)
        self.assertEqual(writes, [b'GRIP\n'])

    def test_partial_homing_reply_is_logged_before_abort(self):
        replies = [b'GRIP\r\nMlabs LLMCW\r\nEND\r\n', b'ENABLE\r\nEND\r\n', b'RE\r\npartial']
        code, writes, events = self.execute(replies)
        self.assertEqual(code, 1)
        self.assertEqual(writes, [b'GRIP\n', b'ENABLE\n', b'RE\n', b'STOP\n'])
        partial = next(e for e in events if e['event'] == 'reply_incomplete')
        self.assertIn('partial', partial['response'])


if __name__ == '__main__':
    unittest.main()
