"""Portable tests of timing, reference validation and reporting with a controlled device."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import plistlib
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import benchmark_macos_piano as bench


class MetalBenchmarkTests(unittest.TestCase):
    def test_device_counter_keeps_zero_and_rejects_ambiguous_readings(self):
        def reading(value):
            return {'PerformanceStatistics': {'Device Utilization %': value}}

        for devices, expected in (([reading(0)], 0), ([reading(78.5)], 78.5),
                                  ([reading(True)], None), ([reading(101)], None),
                                  ([reading(70), reading(45)], None), ([{}], None), ([], None)):
            with patch.object(bench.subprocess, 'check_output', return_value=plistlib.dumps(devices)):
                self.assertEqual(bench.device_utilization(), expected)
        with patch.object(bench.subprocess, 'check_output', side_effect=OSError):
            with bench.sample_gpu(True) as samples:
                self.assertEqual(samples, [])
        with patch.object(bench, 'device_utilization') as read:
            with bench.sample_gpu(False) as samples:
                self.assertEqual(samples, [])
            read.assert_not_called()

    def test_baseline_rejects_untrusted_source_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'model.py'
            path.write_bytes(b'raise AssertionError("untrusted source ran")')
            with self.assertRaisesRegex(ValueError, '0.19.13'):
                bench.released_model(path)
            source = b'class PianoModel: pass'
            path.write_bytes(source)
            with patch.object(bench, 'RELEASE_1913_SHA256', hashlib.sha256(source).hexdigest()):
                self.assertEqual(bench.released_model(path)[0], bench.RELEASE_1913)
            with patch.object(bench.subprocess, 'check_output', return_value=source) as git:
                self.assertEqual(bench.released_model(None)[0], bench.BASELINE)
                self.assertEqual(git.call_args.args[0], ['git', 'show', bench.BASELINE+':music_studio/mlx_piano_model.py'])

    def test_mask_check_requires_exact_fp32_including_signed_zero(self):
        reference = np.zeros((1, 1, 2050, 3, 2), dtype=np.float32)
        bench.check_mask(reference.copy(), reference, 3)
        for value in (-0., np.nextafter(np.float32(0), np.float32(1)), np.nan):
            candidate = reference.copy()
            candidate.flat[-1] = value
            with self.assertRaises(ValueError):
                bench.check_mask(candidate, reference, 3)
        for invalid in (reference.astype(np.float64), reference[:, :, :, :-1]):
            with self.assertRaises(ValueError):
                bench.check_mask(invalid, reference, 3)

    def test_opt_in_abba_report_excludes_warmup_and_records_gpu_and_swap(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            output = directory / 'report.json'
            weights = {'file': 'fixture', 'bytes': 1, 'sha256': hashlib.sha256(b'w').hexdigest()}
            (directory / weights['file']).write_bytes(b'w')
            mx = Mock()
            mx.metal.device_info.return_value = {'name': 'controlled'}
            mx.get_peak_memory.side_effect = [999, 998] + list(range(8))
            # Each fresh instance completes an untimed prediction before measurement.
            timings = [101, 100, 8, 6, 4, 12, 10, 4, 6, 14]
            clock = iter(tick for seconds in timings for tick in (0, 1, 1, 1+seconds))
            model = Mock(spec=['predict', 'stream', 'close', 'batch_tokens'])
            model.predict.return_value = np.zeros((1, 1, 2050, 3, 2), dtype=np.float32)
            reference, candidate = Mock(return_value=model), Mock(return_value=model)
            rng = Mock()
            rng.normal.return_value = np.zeros((1, 2050, 3, 2), dtype=np.float32)
            args = ['benchmark', '--assets', tmp, '--output', str(output), '--batch-tokens', '32768',
                    '--baseline-model', str(directory / 'released.py')]
            with patch.dict(sys.modules, {'mlx': SimpleNamespace(core=mx), 'mlx.core': mx}), \
                 patch.object(bench.sys, 'argv', args), patch.object(bench.sys, 'platform', 'darwin'), \
                 patch.object(bench.platform, 'machine', return_value='arm64'), \
                 patch.object(bench.platform, 'mac_ver', return_value=('26.0', (), '')), \
                 patch.object(bench, 'released_model', return_value=(bench.RELEASE_1913, reference)), \
                 patch.object(bench, 'PianoModel', candidate), patch.object(bench, 'WEIGHTS', weights), \
                 patch.object(bench, 'time', SimpleNamespace(monotonic=lambda: next(clock))), \
                 patch.object(bench.subprocess, 'check_output', return_value='controlled'), \
                 patch.object(bench.np.random, 'default_rng', return_value=rng), redirect_stdout(io.StringIO()):
                bench.main()
            report = json.loads(output.read_text())
            self.assertEqual(report['baseline_commit'], bench.RELEASE_1913)
            self.assertTrue(report['bitwise_required'])
            self.assertTrue(report['bitwise_parity'])
            self.assertEqual(report['median_seconds'], {'released': 11, 'candidate': 5})
            self.assertEqual(report['speedup'], 2.2)
            self.assertEqual(report['max_peak_mlx_allocated_bytes'], {'released': 7, 'candidate': 6})
            self.assertEqual(''.join(row['evaluator'][0] for row in report['runs']), 'rcrccrrccr')
            self.assertTrue(all(r['swap_before'] == r['swap_after'] == 'controlled' for r in report['runs']))
            self.assertTrue(all(r['sequence_batch_tokens'] == 32768 for r in report['runs']))
            self.assertEqual(reference.call_count, 5)
            self.assertEqual(candidate.call_count, 5)
            self.assertEqual(model.predict.call_count, 20)
            self.assertEqual(mx.synchronize.call_count, 20)
            self.assertEqual(model.close.call_count, 10)


if __name__ == '__main__':
    unittest.main()
