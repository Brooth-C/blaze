"""Beat This exact-shape execution and Core ML/CPU checkpoint parity."""
from pathlib import Path
import hashlib
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np
import onnxruntime as ort

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from music_studio.rhythm import MelAccumulator, RhythmDetector
from music_studio.stem_runtime import StemRuntime


class RhythmSessions(unittest.TestCase):
    def test_only_mac_cpu_disables_memory_patterns(self):
        default = ort.SessionOptions()
        for platform, backend in (('darwin', 'cpu'), ('darwin', 'coreml'),
                                  ('linux', 'cpu'), ('win32', 'cpu')):
            with self.subTest(platform=platform, backend=backend), patch('music_studio.rhythm.sys', platform=platform):
                detector = RhythmDetector.__new__(RhythmDetector)
                detector.runtime = Mock(backend=backend)
                detector.network = None
                detector.manifest = {'network': {'sha256': 'a' * 64}}
                detector._asset = Mock(return_value=b'verified graph')
                detector._predict(np.zeros((1500, 128), dtype=np.float32))
                call = detector.runtime.session.call_args
                options = call.args[1]
                mac_cpu = platform == 'darwin' and backend == 'cpu'
                self.assertEqual(options.enable_mem_pattern, False if mac_cpu else default.enable_mem_pattern)
                self.assertEqual(options.enable_cpu_mem_arena, default.enable_cpu_mem_arena)
                self.assertEqual(call.kwargs['free_dimensions'], {'frames': 1500} if backend == 'coreml' else None)
                if backend == 'cpu':
                    detector._predict(np.zeros((201, 128), dtype=np.float32))
                    detector.runtime.session.assert_called_once()
                detector.close()

    def test_downbeats_snap_to_earlier_tie_and_exclude_end_of_song(self):
        detector = RhythmDetector.__new__(RhythmDetector)
        detector.audio = Mock(audible=True)
        detector.audio.finish.return_value = np.zeros((400, 128), np.float32)
        detector._predict = Mock(return_value=np.zeros((2, 1, 412), np.float32))
        detector.manifest = dict(name='', version='', source='', license='', network={'sha256': ''})
        peaks = [np.array([1., 3., 5., 7., 9.]), np.array([.2, .4, 4., 7.5, 8.])]
        with patch('music_studio.rhythm.peak_times', side_effect=peaks):
            result = detector.finish(8.)
        self.assertEqual(result['beats'], [1., 3., 5., 7.])
        self.assertEqual(result['downbeats'], [1., 3., 7.])

    def test_streamed_mel_preserves_original_reflection_at_chunk_boundaries(self):
        rng = np.random.default_rng(947)
        window = np.hanning(1025)[:-1].astype(np.float32)
        # One active bin per band makes the expected projection independent of
        # BLAS dispatch for different chunk sizes.
        filters = np.zeros((513, 128), dtype=np.float32)
        filters[np.arange(128) * 4, np.arange(128)] = 1
        for size in (0, 512, 513, 514, 952, 953, 22050 + 27):
            pcm = rng.uniform(-1, 1, size).astype(np.float32)
            for step in (1, 513, 110592):
                with self.subTest(size=size, step=step):
                    accumulator = MelAccumulator(window, filters)
                    for start in range(0, size, step):
                        accumulator.feed(pcm[start:start + step])
                    actual = accumulator.finish()
                    if size < 513:
                        self.assertEqual(actual.shape, (0, 128))
                        continue
                    padded = np.pad(pcm, 512, mode='reflect')
                    frames = np.lib.stride_tricks.sliding_window_view(padded, 1024)[::441]
                    magnitude = (np.abs(np.fft.rfft(frames * window, axis=1)) / 32).astype(np.float32)
                    expected = np.log1p(1000 * (magnitude @ filters)).astype(np.float32)
                    np.testing.assert_array_equal(actual, expected)

    def test_exact_chunks_reuse_one_session_and_release_changed_shapes(self):
        detector = RhythmDetector.__new__(RhythmDetector)
        detector.runtime = Mock(backend='coreml')
        detector.network = None
        detector.network_frames = None
        detector.manifest = {'network':{'sha256':'a'*64}}
        detector._asset = Mock(return_value=b'verified graph')
        first, second = Mock(), Mock()
        detector.runtime.session.side_effect = [first, second]
        chunk = np.random.default_rng(7).normal(size=(220, 128)).astype('float32')
        detector._predict(chunk)
        detector._predict(chunk)
        self.assertEqual(detector.runtime.session.call_count, 1)
        model_input = first.run.call_args.args[1]['spect']
        np.testing.assert_array_equal(model_input, chunk[None])
        self.assertTrue(np.shares_memory(model_input, chunk))
        detector._predict(chunk[:201])
        detector.runtime.finish.assert_any_call(first)
        self.assertEqual(detector.runtime.session.call_args.kwargs['free_dimensions'], {'frames':201})
        detector.close()
        detector.runtime.finish.assert_called_with(second)
        self.assertIsNone(detector.network)


@unittest.skipUnless(os.environ.get('BLAZE_RHYTHM_MODEL_DIR'), 'Set BLAZE_RHYTHM_MODEL_DIR for actual checkpoint parity.')
class RealRhythmModel(unittest.TestCase):
    def test_mac_cpu_repeated_windows_preserve_both_logits(self):
        directory = Path(os.environ['BLAZE_RHYTHM_MODEL_DIR'])
        detector = RhythmDetector(directory, backend='cpu')
        self.addCleanup(detector.close)
        rng = np.random.default_rng(194)
        windows = [rng.uniform(0, 7, (frames, 128)).astype(np.float32) for frames in (201, 201, 600)]
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        reference = ort.InferenceSession(detector._asset('network'), sess_options=options,
                                         providers=['CPUExecutionProvider'])
        expected = [reference.run(None, {'spect': chunk[None]}) for chunk in windows]
        del reference
        with patch('music_studio.rhythm.sys', platform='darwin'):
            for chunk, wanted in zip(windows, expected):
                actual = detector._predict(chunk)
                self.assertEqual(len(actual), 2)
                for value, original in zip(actual, wanted, strict=True):
                    self.assertEqual(value.shape, original.shape)
                    self.assertEqual(value.dtype, original.dtype)
                    self.assertEqual(value.tobytes(), original.tobytes())

    def test_exact_frame_sessions_match_dynamic_cpu_checkpoint(self):
        directory = Path(os.environ['BLAZE_RHYTHM_MODEL_DIR'])
        manifest = json.loads((directory/'rhythm_manifest.json').read_text())
        data = (directory/manifest['network']['file']).read_bytes()
        model_sha = hashlib.sha256(data).hexdigest()
        self.assertEqual(model_sha, manifest['network']['sha256'])
        options = ort.SessionOptions();options.intra_op_num_threads = 2
        reference = ort.InferenceSession(data, sess_options=options, providers=['CPUExecutionProvider'])
        with tempfile.TemporaryDirectory() as cache:
            runtime = StemRuntime(cache=cache)
            detector = RhythmDetector(directory) if runtime.backend == 'coreml' else None
            if detector:
                detector.runtime = runtime
            for frames in (201, 600, 1500):
                with self.subTest(frames=frames):
                    value = np.random.default_rng(frames).uniform(0, 7, (1, frames, 128)).astype('float32')
                    wanted = reference.run(None, {'spect':value})
                    options = ort.SessionOptions();options.intra_op_num_threads = 2
                    if detector:
                        actual = detector._predict(value[0])
                        network = detector.network
                    else:
                        network = runtime.session(data, options, model_sha, free_dimensions={'frames':frames})
                        actual = network.run(None, {'spect':value})
                    try:
                        self.assertEqual(network.get_inputs()[0].shape, [1, frames, 128])
                        error = max(float(np.max(np.abs(a-b))) for a, b in zip(actual, wanted))
                        print(json.dumps({'backend':runtime.backend, 'frames':frames, 'max_abs_error':error}), flush=True)
                        self.assertLess(error, .003 if runtime.backend == 'coreml' else 1e-4)
                        for output in actual:
                            self.assertEqual(output.shape, (1, frames))
                            self.assertTrue(np.isfinite(output).all())
                    finally:
                        if detector:
                            detector.close()
                        else:
                            runtime.finish(network)
                    record = runtime.records[-1]
                    if runtime.backend == 'coreml' and runtime.profile:
                        events = json.loads(Path(record['profile']).read_text())
                        self.assertTrue(any(event.get('args', {}).get('provider') == 'CoreMLExecutionProvider'
                                            for event in events), 'No Core ML partition executed.')


if __name__ == '__main__':
    unittest.main()
