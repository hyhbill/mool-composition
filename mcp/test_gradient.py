import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gradient import make_plan, assess, suggest_label, validate_plan
from controller import Protocol, compile_commands, run, execute_stream
from vision import validate_rois


BASE = json.loads((Path(__file__).parent/'config.example.json').read_text())
TEST_ROOT = Path(__file__).resolve().parent / 'test_tmp'
TEST_ROOT.mkdir(exist_ok=True)


class MemoryJournal:
    def __init__(self): self.events = []
    def event(self, name, **details): self.events.append((name, details))


class FakeSerial:
    def __init__(self, chunks): self.chunks, self.writes = list(chunks), []
    @property
    def in_waiting(self): return len(self.chunks[0]) if self.chunks else 0
    def write(self, value): self.writes.append(value); return len(value)
    def read(self, count): return self.chunks.pop(0) if self.chunks else b''


class GradientTests(unittest.TestCase):
    def setUp(self):
        self.config = copy.deepcopy(BASE)
        self.plan = make_plan(self.config, [.8, .9, 1., 1.1, 1.2])

    def obs(self, labels):
        return [dict(plan_id=self.plan['plan_id'], slot=i+1, reviewed_label=label, reviewer='test reviewer')
                for i, label in enumerate(labels)]

    def test_equal_sample_and_constant_final_volume(self):
        for row in self.plan['rows']:
            self.assertAlmostEqual(row['predicted_total_ml'], 4.)
            self.assertAlmostEqual(row['transfers']['sample']['predicted_ml'], 1.)
        self.assertAlmostEqual(self.plan['rows'][0]['edta_umol'], 8.)

    def test_calibration_compensates_bias(self):
        self.config['calibration']['edta']['gain'] = .9
        p = make_plan(self.config, [.8, .9, 1., 1.1, 1.2])
        dose = p['rows'][2]['transfers']['edta']
        self.assertGreater(dose['command_ml'], dose['target_ml'])
        self.assertAlmostEqual(dose['predicted_ml'], .999)

    def test_rejects_overfill(self):
        with self.assertRaises(ValueError): make_plan(self.config, [.8,.9,1,1.1,3.1])

    def test_rejects_nonfinite_dose(self):
        with self.assertRaises(ValueError): make_plan(self.config, [.8,.9,1,1.1,float('nan')])

    def test_rejects_duplicate_positions(self):
        self.config['slots'] = [1,1,2,3,4]
        with self.assertRaises(ValueError): make_plan(self.config, [.8,.9,1,1.1,1.2])

    def test_reserved_source(self):
        self.config['sources']['sample'] = [0,0,5]
        with self.assertRaises(ValueError): make_plan(self.config, [.8,.9,1,1.1,1.2])

    def test_refine_transition(self):
        r = assess(self.plan, self.obs(['before']*3 + ['after']*2))
        self.assertEqual(r['status'], 'refine')
        self.assertAlmostEqual(r['lower_ml'], 1.)
        self.assertAlmostEqual(r['upper_ml'], 1.1)
        next_plan = make_plan(self.config, r['next_doses_ml'])
        validate_plan(next_plan)

    def test_nonmonotonic_requires_review(self):
        r = assess(self.plan, self.obs(['before','after','before','after','after']))
        self.assertEqual(r['status'], 'review')

    def test_uncertain_requires_reobservation(self):
        r = assess(self.plan, self.obs(['before','before','uncertain','after','after']))
        self.assertEqual(r['status'], 'review')

    def test_no_bracket(self):
        self.assertEqual(assess(self.plan, self.obs(['after']*5))['status'], 'review')

    def test_human_review_not_inferred(self):
        observations = self.obs(['before']*3 + ['after']*2)
        observations[1]['reviewer'] = ''
        self.assertEqual(assess(self.plan, observations)['status'], 'review')

    def test_stale_observation(self):
        observations = self.obs(['before']*3 + ['after']*2)
        observations[1]['plan_id'] = 'old plan'
        self.assertEqual(assess(self.plan, observations)['status'], 'review')

    def test_resolution_floor(self):
        self.plan = make_plan(self.config, [1.,1.01,1.02,1.03,1.04])
        r = assess(self.plan, self.obs(['before']*3+['after']*2))
        self.assertEqual(r['status'], 'resolution_limit')
        self.assertEqual(r['next_doses_ml'], [])

    def test_tamper_detection(self):
        self.plan['rows'][0]['transfers']['edta']['command_ml'] = 9.
        with self.assertRaises(ValueError): compile_commands(self.plan)

    def test_reject_demo_hardware_before_opening_port(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as td:
            self.assertTrue(Path(td).resolve().is_relative_to(TEST_ROOT.resolve()))
            with self.assertRaises(ValueError): run(self.plan, 'hardware', td, 'COM99')
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_full_mock_run_and_replay_protection(self):
        with tempfile.TemporaryDirectory(dir=TEST_ROOT) as td:
            self.assertTrue(Path(td).resolve().is_relative_to(TEST_ROOT.resolve()))
            r=run(self.plan,'mock',td)
            self.assertEqual(r['status'], 'command_sequence_finished')
            journal=next(Path(td).glob('*.jsonl'))
            events=[json.loads(s) for s in journal.read_text().splitlines()]
            transfers=[e for e in events if 'transfer_finished' in e]
            self.assertEqual(len(transfers),15)
            self.assertEqual(events[-1]['event'],'completed')
            with self.assertRaises(FileExistsError): run(self.plan,'mock',td)

    def test_probability_stability(self):
        self.assertEqual(suggest_label([[.05,.05,.9]]*20), 'after')
        self.assertEqual(suggest_label([[.05,.9,.05]]*20), 'uncertain')
        self.assertEqual(suggest_label([[.9,.05,.05]]*10), 'uncertain')
        with self.assertRaises(ValueError): suggest_label([[.1,.1,1.1]]*20)

    def test_roi_mapping(self):
        validate_rois({'1':[0,0,10,10],'2':[10,0,10,10]}, [1,2], 20,20)
        with self.assertRaises(ValueError): validate_rois({'1':[0,0,10,10],'2':[9,0,10,10]}, [1,2],20,20)
        with self.assertRaises(ValueError): validate_rois({'1':[0,0,30,10]}, [1],20,20)


class ProtocolTests(unittest.TestCase):
    def test_split_ack(self):
        port=FakeSerial([b'TC\r\nE',b'ND\r\n'])
        Protocol(port,MemoryJournal(),.1).send('TC|1')
        self.assertEqual(port.writes,[b'TC|1\n'])

    def test_error_propagates(self):
        port=FakeSerial([b'ERROR END'])
        with self.assertRaises(IOError): Protocol(port,MemoryJournal(),.1).send('TC|1')
        self.assertEqual(len(port.writes),1)

    def test_lost_ack_does_not_repeat_dose(self):
        port=FakeSerial([])
        with self.assertRaises(TimeoutError): Protocol(port,MemoryJournal(),.001).send('TC|-1')
        self.assertEqual(port.writes,[b'TC|-1\n'])

    def test_handshake_identity(self):
        port=FakeSerial([b'unrelated END'])
        with self.assertRaises(IOError): Protocol(port,MemoryJournal(),.001).send('GRIP',reply='Mlabs')

    def test_servo_ack_consumed_before_next_move(self):
        port = FakeSerial([b'SERVO\r\nEND\r\n', b'VIAL\r\nEND\r\n'])
        protocol = Protocol(port, MemoryJournal(), .1)
        protocol.send('SERVO|90')
        protocol.send('VIAL|0,8')
        self.assertEqual(len(port.writes), 2)

    def test_stale_ack_is_rejected(self):
        port = FakeSerial([b'SERVO\r\nEND\r\n'])
        with self.assertRaisesRegex(IOError, 'does not match'):
            Protocol(port, MemoryJournal(), .1).send('CU|1')

    def test_unknown_move_never_reaches_dispense(self):
        response = 'CU\r\n未知指令\r\nEND\r\n'.encode('utf-8')
        port = FakeSerial([response[:7], response[7:10], response[10:]])
        journal = MemoryJournal()
        protocol = Protocol(port, journal, .1)
        steps = [dict(command='CU|1', reply='END'), dict(command='TC|-1', reply='END')]
        with self.assertRaisesRegex(IOError, '未知指令'):
            execute_stream(steps, protocol, journal)
        self.assertEqual(port.writes, [b'CU|1\n'])

    def test_identity_warning_consumes_full_frame(self):
        port = FakeSerial([b'GRIP\r\nMlabs LLMCW\r\n',
                           '未知指令\r\nEND\r\n'.encode(), b'ENABLE\r\nEND\r\n'])
        protocol = Protocol(port, MemoryJournal(), .1)
        protocol.send('GRIP', reply='Mlabs')
        protocol.send('ENABLE')
        self.assertEqual(port.writes, [b'GRIP\n', b'ENABLE\n'])

    def test_partial_reset_response_is_preserved_on_timeout(self):
        port = FakeSerial([b'RE\r\npartial motor status\r\n'])
        journal = MemoryJournal()
        with self.assertRaisesRegex(TimeoutError, 'partial motor status'):
            Protocol(port, journal, .005).send('RE')
        incomplete = [details for event, details in journal.events if event == 'reply_incomplete']
        self.assertEqual(incomplete[0]['response'], 'RE\r\npartial motor status\r\n')
        self.assertEqual(incomplete[0]['reason'], 'timeout')
        self.assertEqual(port.writes, [b'RE\n'])

    def test_stopping_without_end_aborts_before_next_command(self):
        port = FakeSerial([b'RE\r\n#ORGRST*STOP', b'ING\r\n'])
        journal = MemoryJournal()
        steps = [dict(command='RE', reply='END'), dict(command='PZ', reply='END')]
        with self.assertRaisesRegex(IOError, 'stopping'):
            execute_stream(steps, Protocol(port, journal, .1), journal)
        self.assertEqual(port.writes, [b'RE\n'])
        incomplete = [details for event, details in journal.events if event == 'reply_incomplete']
        self.assertEqual(incomplete[0]['reason'], 'stopping_state')

    def test_serial_disconnect_preserves_partial_response(self):
        port = FakeSerial([])
        journal = MemoryJournal()
        with patch.object(port, 'read', side_effect=[b'RE\r\npartial', OSError('USB disconnected')]):
            with self.assertRaisesRegex(OSError, 'USB disconnected'):
                Protocol(port, journal, .1).send('RE')
        incomplete = [details for event, details in journal.events if event == 'reply_incomplete']
        self.assertEqual(incomplete[0]['reason'], 'transport_error')
        self.assertEqual(incomplete[0]['response'], 'RE\r\npartial')


if __name__ == '__main__': unittest.main()
