import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import mcp_gradient as bridge


class WorkBuddyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).parent)
        self.root_patch = patch.object(bridge, 'RUNS', Path(self.temp.name))
        self.root_patch.start()

    def tearDown(self):
        self.root_patch.stop()
        self.temp.cleanup()

    def plan(self):
        cfg = json.loads((Path(__file__).parent/'config.example.json').read_text())
        cfg.update(sample_ml=.5, total_ml=2.8, working_capacity_ml=3)
        return bridge.gradient_create_plan([.8, .9, 1., 1.1, 1.2], cfg)

    def test_example_fits_installed_capacity(self):
        p = self.plan()
        self.assertTrue(p['example_only'])
        self.assertEqual(len(p['rows']), 5)
        self.assertTrue(all(abs(r['total_ml'] - 2.8) < 1e-9 for r in p['rows']))
        self.assertTrue(all(r['sample_ml'] == .5 for r in p['rows']))

    def test_configured_capacity_enforced(self):
        cfg = bridge.example_config()
        cfg.update(working_capacity_ml=1.5)
        with self.assertRaises(ValueError):
            bridge.gradient_create_plan(config=cfg)

    def test_plan_mutation_rejected(self):
        p = self.plan()
        path = Path(p['plan_path'])
        data = json.loads(path.read_text())
        data['rows'][0]['slot'] = 6
        path.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            bridge.gradient_mock_plan(str(path))

    def test_mock_never_uses_serial_protocol(self):
        p = self.plan()
        with patch('controller.Protocol', side_effect=AssertionError('serial used')):
            result = bridge.gradient_mock_plan(p['plan_path'])
        self.assertEqual(result['mode'], 'mock')

    def test_missing_review_does_not_refine(self):
        p = self.plan()
        result = bridge.gradient_assess_reviews(p['plan_path'], [])
        self.assertEqual(result['status'], 'review')
        self.assertNotIn('next_plan', result)

    def test_reviewed_interval_refines(self):
        p = self.plan()
        observations = [dict(plan_id=p['plan_id'],slot=i+1,reviewed_label=label,reviewer='test only')
                        for i,label in enumerate(['before']*3+['after']*2)]
        result = bridge.gradient_assess_reviews(p['plan_path'], observations)
        self.assertEqual(result['status'], 'refine')
        self.assertTrue(result['next_plan']['example_only'])
        self.assertAlmostEqual(result['lower_ml'], 1.)

    def test_image_wrong_slot_rejected_before_worker(self):
        p = self.plan()
        with self.assertRaises(ValueError):
            asyncio.run(bridge.gradient_classify_images(p['plan_path'], [{'slot':6,'path':'missing.jpg'}]))


if __name__ == '__main__':
    unittest.main()
