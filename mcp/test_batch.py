import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gradient import make_plan, validate_plan
from controller import compile_commands, execute_stream, run
import mcp_gradient

ROOT = Path(__file__).parent


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.config = json.loads((ROOT / 'config.ten_tubes.json').read_text(encoding='utf-8'))

    def plan(self):
        return make_plan(self.config, self.config['edta_doses_ml'])

    def test_ten_gradient_tubes_only_two_reagents(self):
        plan = self.plan()
        validate_plan(plan)
        self.assertEqual(len(plan['rows']), 10)
        for row in plan['rows']:
            self.assertEqual(set(row['transfers']), {'sample', 'edta'})
            self.assertAlmostEqual(row['predicted_total_ml'], 1 + (row['slot'] + 5) / 10)
        self.assertIsNone(plan['vendor_move_list'])

    def test_unmapped_hardware_blocked_before_serial_open(self):
        self.config['tube_positions'] = {str(i): None for i in range(1, 11)}
        with tempfile.TemporaryDirectory(dir=ROOT / 'test_tmp') as output:
            with self.assertRaisesRegex(ValueError, 'tube_positions'):
                run(self.plan(), 'hardware', output, 'COM8')
            self.assertEqual(list(Path(output).iterdir()), [])

    def test_mock_with_unmapped_positions_and_no_camera(self):
        # Preserve coverage for plans created with the original syringe rinse.
        self.config.pop('aspiration_group_sizes', None)
        self.config.pop('aspiration_group_limits_ml', None)
        self.config['rinse_after_sample'] = dict(source=[2, 8, 5], volume_ml=1,
                                                 waste_address=1, waste_z=1)
        plan = self.plan()
        commands = compile_commands(plan, allow_unmapped=True)
        serial_commands = [step['command'] for step in commands if 'command' in step]
        self.assertFalse(any(c.startswith('CC|') for c in serial_commands))
        self.assertEqual([c for c in serial_commands if c.startswith('VIAL|') and c != 'VIAL|0,0'],
                         ['VIAL|0,8'] * 3 + ['VIAL|2,8'] + ['VIAL|1,8'] * 3)
        self.assertEqual([c for c in serial_commands if c.startswith('WA|')], ['WA|1'])
        syringe = [s for s in commands if 'expected_syringe_ml' in s]
        self.assertEqual([s['command'] for s in syringe if not s['command'].startswith('TC|-')],
                         ['TC|4', 'TC|4', 'TC|2', 'TC|1', 'TC|3', 'TC|4.6', 'TC|2.9'])
        transfers = [s['transfer_finished'] for s in commands if 'transfer_finished' in s]
        self.assertEqual([t['reagent'] for t in transfers], ['sample'] * 10 + ['edta'] * 10)
        self.assertEqual([t['slot'] for t in transfers], list(range(1, 11)) * 2)
        self.assertEqual([t['target_ml'] for t in transfers[10:]], [i / 10 for i in range(6, 16)])
        dispenses = [c for c in serial_commands if c.startswith('TC|-')]
        self.assertEqual(dispenses, ['TC|-1'] * 11 + [f'TC|-{i / 10:g}' for i in range(6, 16)])
        self.assertEqual([s['expected_syringe_ml'] for s in syringe],
                         [4, 3, 2, 1, 0, 4, 3, 2, 1, 0, 2, 1, 0, 1, 0,
                          3, 2.4, 1.7, .9, 0, 4.6, 3.6, 2.5, 1.3, 0, 2.9, 1.5, 0])
        with tempfile.TemporaryDirectory(dir=ROOT / 'test_tmp') as output:
            with patch('controller.Protocol', side_effect=AssertionError('serial used')):
                self.assertEqual(run(plan, 'mock', output)['status'], 'command_sequence_finished')

    def test_peristaltic_rinse_completes_before_indicator_checkpoint(self):
        from batch import build_stage_config
        self.config['rinse_after_sample'] = dict(method='peristaltic', waste_address=1, waste_z=1)
        config = build_stage_config(self.config, 'fe')
        commands = compile_commands(make_plan(config, config['edta_doses_ml']))
        pump = next(i for i, s in enumerate(commands) if s.get('command') == 'WATER|1')
        self.assertEqual([s.get('command') for s in commands[pump - 2:pump + 2]],
                         ['WA|1', 'Z|1', 'WATER|1', 'Z|-1'])
        self.assertEqual(commands[pump + 2]['rinse_method'], 'peristaltic')
        self.assertTrue(commands[pump - 3].get('tube_prepared'))
        self.assertEqual(sum('transfer_finished' in s for s in commands[:pump]), 10)
        self.assertTrue(any('checkpoint_reached' in s for s in commands[pump + 3:]))
        self.assertFalse(any(s.get('command') in {'VIAL|1,8', 'VIAL|2,8'} for s in commands))

    def test_default_three_five_ml_rinses_finish_before_indicator(self):
        from batch import build_stage_config
        config = build_stage_config(self.config, 'fe')
        plan = make_plan(config, config['edta_doses_ml'])
        commands = compile_commands(plan)
        start = next(i for i, s in enumerate(commands) if s.get('command') == 'VIAL|2,8')
        wash = ['VIAL|2,8', 'Z|5', 'TC|5', 'Z|-5', 'WA|1', 'Z|1', 'TC|-5', 'Z|-1']
        self.assertEqual([s['command'] for s in commands[start:start+24]], wash * 3)
        self.assertEqual([s['expected_syringe_ml'] for s in commands[start:]
                          if 'expected_syringe_ml' in s], [5, 0] * 3)
        self.assertEqual(plan['liquid_handling']['needle_washes'], 3)
        self.assertEqual(commands[start+24]['cycles'], 3)
        self.assertTrue(any('checkpoint_reached' in s for s in commands[start+25:]))

    def test_explicit_mapping_used_in_left_to_right_order(self):
        # Synthetic coordinates only exercise mapping; these are not calibration data.
        positions = [7.9, 7.2, 6.5, 5.8, 5.1, 4.4, 3.7, 3.0, 2.3, 1.6]
        self.config['tube_positions'] = dict(zip(map(str, range(1, 11)), positions))
        self.config['clear_before_transfer'] = True
        self.config['aspiration_group_size'] = 1
        self.config.pop('aspiration_group_sizes', None)
        self.config.pop('rinse_after_sample')
        plan = self.plan()
        self.assertEqual([m[5] for m in plan['vendor_move_list']], positions * 2)
        commands = compile_commands(plan)
        targets = [s['command'] for s in commands if s.get('command', '').startswith('CU|')]
        self.assertEqual(targets, [f'CU|{p:g}' for p in positions] * 2)

    def test_fe_five_tube_groups_and_edta_capacity_groups(self):
        from batch import build_stage_config
        fe = build_stage_config(self.config, 'fe')
        plan = make_plan(fe, fe['edta_doses_ml'])
        self.assertEqual(plan['aspiration_groups']['sample'], [
            dict(slots=[1, 2, 3, 4, 5], aspirate_ml=5.0, dispense_ml=[1.0] * 5),
            dict(slots=[6, 7, 8, 9, 10], aspirate_ml=5.0, dispense_ml=[1.0] * 5)])
        steps = compile_commands(plan)
        wire = [s['command'] for s in steps if 'command' in s]
        wash_start = wire.index('VIAL|2,8')
        self.assertEqual(wire[:wash_start].count('VIAL|0,8'), 2)
        self.assertEqual([c for c in wire[:wash_start] if c.startswith('TC|')],
                         (['TC|5'] + ['TC|-1'] * 5) * 2)
        wash_step = next(i for i, s in enumerate(steps) if s.get('command') == 'VIAL|2,8')
        self.assertEqual([s['expected_syringe_ml'] for s in steps[:wash_step]
                          if 'expected_syringe_ml' in s], [5, 4, 3, 2, 1, 0] * 2)
        self.assertTrue(any('checkpoint_reached' in s for s in steps))
        edta = build_stage_config(self.config, 'edta')
        edta_plan = make_plan(edta, edta['edta_doses_ml'])
        self.assertEqual([g['slots'] for g in edta_plan['aspiration_groups']['edta']],
                         [[1, 2, 3, 4, 5], [6, 7, 8, 9], [10]])
        self.assertEqual([g['aspirate_ml'] for g in edta_plan['aspiration_groups']['edta']], [4, 5, 1.5])
        edta_steps = compile_commands(edta_plan)
        edta_wire = [s['command'] for s in edta_steps if 'command' in s]
        self.assertEqual(edta_wire.count('VIAL|1,8'), 3)
        self.assertEqual(edta_wire.count('SERVO|90'), 1)
        self.assertEqual([s['wait_seconds'] for s in edta_steps if 'wait_seconds' in s], [.5, 10])
        self.assertEqual([c for c in edta_wire if c.startswith('TC|') and c != 'TC|huangdang'],
                         ['TC|4','TC|-0.6','TC|-0.7','TC|-0.8','TC|-0.9','TC|-1',
                          'TC|5','TC|-1.1','TC|-1.2','TC|-1.3','TC|-1.4','TC|1.5','TC|-1.5'])

    def test_capacity_groups_use_calibrated_commands(self):
        from batch import build_stage_config
        config = build_stage_config(self.config, 'edta')
        config['calibration']['edta']['gain'] = .9
        plan = make_plan(config, config['edta_doses_ml'])
        self.assertTrue(all(g['aspirate_ml'] <= 5 for g in plan['aspiration_groups']['edta']))
        expected = [r['transfers']['edta']['command_ml'] for r in plan['rows']]
        self.assertEqual([v for g in plan['aspiration_groups']['edta'] for v in g['dispense_ml']], expected)

    def test_invalid_capacity_group_limit_rejected(self):
        for limit in (True, 0, float('nan'), -.1, .5):
            with self.subTest(limit=limit):
                self.config['aspiration_group_limits_ml'] = {'edta': limit}
                with self.assertRaises(ValueError):
                    self.plan()

    def test_invalid_per_reagent_group_size_rejected(self):
        for size in (True, 0, -1, 2.5):
            with self.subTest(size=size):
                self.config['aspiration_group_sizes'] = {'sample': size}
                with self.assertRaises(ValueError):
                    self.plan()

    def test_integer_tube_coordinates_keep_vendor_integer_format(self):
        self.config['tube_positions'] = {str(i): i for i in range(1, 11)}
        commands = compile_commands(self.plan())
        targets = [s['command'] for s in commands if s.get('command', '').startswith('CU|')]
        self.assertEqual(targets, [f'CU|{i}' for i in range(1, 11)] * 2)

    def test_known_unsupported_protocol_blocks_before_serial_open(self):
        self.config['dispensing_protocol_verified'] = False
        self.config['tube_positions'] = {str(i): i for i in range(1, 11)}
        with tempfile.TemporaryDirectory(dir=ROOT / 'test_tmp') as output:
            with self.assertRaisesRegex(ValueError, '加液定位'):
                run(self.plan(), 'hardware', output, 'COM8')
            self.assertEqual(list(Path(output).iterdir()), [])

    def test_wrong_column_and_duplicate_mapping_rejected(self):
        self.config['sources']['sample'][1] = 7
        with self.assertRaises(ValueError):
            self.plan()
        self.config['sources']['sample'][1] = 8
        self.config['tube_positions'].update({'1': 2, '2': 2})
        with self.assertRaises(ValueError):
            self.plan()

    def test_gradient_edit_and_overfill(self):
        self.config['edta_doses_ml'] = [.6,.7,.8,.9,1,1.1,1.2,1.3,1.4,1.5]
        self.assertAlmostEqual(self.plan()['rows'][-1]['predicted_total_ml'], 2.5)
        self.config['edta_doses_ml'][-1] = 2.1
        with self.assertRaises(ValueError):
            self.plan()

    def test_grouped_hardware_requires_sufficient_syringe_capacity(self):
        self.config['syringe_capacity_ml'] = 4
        with tempfile.TemporaryDirectory(dir=ROOT / 'test_tmp') as output:
            with self.assertRaisesRegex(ValueError, 'syringe_capacity_ml'):
                run(self.plan(), 'hardware', output, 'COM8')
            self.assertEqual(list(Path(output).iterdir()), [])

    def test_short_grouped_aspiration_cannot_start_dispensing(self):
        from unittest.mock import Mock

        protocol = Mock()
        protocol.send.return_value = 'TC\r\nnow_volume: 3.0\r\nEND'
        commands = [dict(command='TC|4', reply='END', expected_syringe_ml=4),
                    dict(command='CU|1', reply='END')]
        with self.assertRaisesRegex(IOError, 'Syringe volume mismatch'):
            execute_stream(commands, protocol, Mock())
        protocol.send.assert_called_once_with('TC|4', reply='END')

    def test_workbuddy_default_has_no_review_file(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'test_tmp') as output:
            with patch.object(mcp_gradient, 'RUNS', Path(output)):
                result = mcp_gradient.gradient_create_plan()
                self.assertEqual(len(result['rows']), 10)
                self.assertNotIn('review_template', result)
                self.assertFalse(list(Path(output).rglob('*.csv')))


if __name__ == '__main__':
    unittest.main()
