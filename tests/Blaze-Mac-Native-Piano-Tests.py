"""Native complex piano masks, full-band streaming and original-file ownership."""
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
import os
import runpy
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest
import wave
import weakref
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.native_piano import NativePianoSeparator, SEGMENT, apply_complex_mask, piano_and_backing
from music_studio.stems import SeparationCancelled


class Controlled(NativePianoSeparator):
    def _load(self, event):
        pass

    def _mask(self, features, event):
        mask = np.zeros((1, 1, *features.shape[1:]), dtype='float32')
        mask[..., 0] = .5
        mask[..., 1] = .25
        return mask


def write_source(path, count):
    t = np.arange(count) / 44100
    # High-band content distinguishes native full-band inference from the old
    # 11 kHz truncation. This deterministic signal is not a musical quality test.
    audio = np.stack((.1*np.sin(2*np.pi*16000*t), .1*np.sin(2*np.pi*220*t)), axis=1)
    pcm = (audio * 32767).astype('<i2')
    with wave.open(str(path), 'wb') as stream:
        stream.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
        stream.writeframes(pcm.tobytes())
    return pcm.astype('float32') / 32768


def read_output(path):
    return np.frombuffer(path.read_bytes()[58:], dtype='<f4').reshape(-1, 2)


class NativePianoTests(unittest.TestCase):
    def test_fast_windows_keep_full_context_and_cover_every_frame(self):
        from music_studio.mlx_piano import MlxPianoSeparator
        for engine in (NativePianoSeparator(), MlxPianoSeparator()):
            self.assertEqual(engine.piano_speed, 'quality')
            song = 150 * 44100
            self.assertEqual(len(engine._window_plan(song)[2]), 16)
            engine.piano_speed = 'fast'
            for count, expected in ((1, 1), (SEGMENT // 2, 1), (SEGMENT, 1),
                                    (SEGMENT + 1, 2), (36 * 44100, 2),
                                    (36 * 44100 + 1, 2), (38 * 44100, 2),
                                    (38 * 44100 + 1, 3), (song, 9), (7199 * 44100 + 1, 400)):
                with self.subTest(count=count, engine=type(engine).__name__):
                    border, total, starts = engine._window_plan(count)
                    self.assertEqual(len(starts), expected)
                    self.assertEqual(starts[0], 0)
                    self.assertLess(starts[-1], border + count)
                    self.assertGreaterEqual(total, border + count)
                    if len(starts) > 1:
                        self.assertEqual(starts[-1] + SEGMENT, total)
                        self.assertGreaterEqual(SEGMENT - starts.step, 2 * 44100)
                        self.assertLessEqual(total - count - 2 * border, 1)
                        self.assertGreater(count, SEGMENT + (expected - 2) * 18 * 44100)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_fast_join_crossfades_and_keeps_the_last_sample(self):
        # Give adjacent windows different predictions. Both channels must
        # transition across the full overlap, including the two endpoints.
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'join.wav'
            original = write_source(source, 36 * 44100)
            engine = Controlled()
            engine.piano_speed = 'fast'
            def estimate(level):
                return np.full((2, 2, SEGMENT), level, dtype=np.float32)
            with patch.object(engine, '_chunk', side_effect=[estimate(0), estimate(.25)]) as predict:
                paths = engine.separate(source, root / 'out')
            self.assertEqual(predict.call_count, 2)
            piano, backing = (read_output(paths[k]) for k in paths)
            ramp = np.linspace(0, .25, 2 * 44100, dtype='float32')
            for channel in piano.T:
                np.testing.assert_array_equal(channel[:17 * 44100], 0)
                np.testing.assert_allclose(channel[17 * 44100:19 * 44100], ramp, atol=3e-8)
                np.testing.assert_array_equal(channel[19 * 44100:], .25)
            np.testing.assert_allclose(piano + backing, original, atol=1e-7)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_fast_mlx_writer_matches_serial_with_full_and_partial_tails(self):
        from music_studio.mlx_piano import MlxPianoSeparator
        for count, windows in ((SEGMENT, 1), (SEGMENT + 1, 2), (38 * 44100, 2), (38 * 44100 + 13, 3)):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                source = root / 'original.wav'
                original = write_source(source, count)
                reference, engine = Controlled(), MlxPianoSeparator()
                reference.piano_speed = engine.piano_speed = 'fast'
                baseline = reference.separate(source, root / 'serial')
                progress = []
                def predict(features, event, *, check):
                    check()
                    return reference._masked_spectrum(features, event)
                with patch.object(engine, '_load'), patch.object(engine, '_masked_spectrum', wraps=predict) as infer:
                    outputs = engine.separate(source, root / 'parallel', lambda f, _: progress.append(f))
                self.assertEqual(infer.call_count, windows)
                self.assertEqual(progress, sorted(progress))
                self.assertEqual(progress[-1], 1)
                for stem in ('piano', 'accompaniment'):
                    self.assertEqual(outputs[stem].read_bytes(), baseline[stem].read_bytes())
                piano, backing = (read_output(outputs[k]) for k in outputs)
                self.assertEqual(piano.shape, original.shape)
                self.assertTrue(np.isfinite(piano).all() and np.isfinite(backing).all())
                np.testing.assert_allclose(piano + backing, original, atol=1e-7)

    def test_mlx_load_and_decode_overlap_on_distinct_threads(self):
        from music_studio.mlx_piano import MlxPianoSeparator
        owner = threading.get_ident()
        overlap = threading.Barrier(2, timeout=3)
        event = threading.Event()

        def load(cancel):
            self.assertIs(cancel, event)
            self.assertEqual(threading.get_ident(), owner)
            overlap.wait()

        def decode(source, output, cancel):
            self.assertNotEqual(threading.get_ident(), owner)
            self.assertEqual((source, output), ('source', 'pcm'))
            self.assertFalse(cancel.is_set())
            overlap.wait()
            return 193

        engine = MlxPianoSeparator()
        engine._load, engine._decode = load, decode
        self.assertEqual(engine._load_and_decode('source', 'pcm', event), 193)

    def test_mlx_decode_stops_on_load_failure_or_user_cancel(self):
        from music_studio.mlx_piano import MlxPianoSeparator
        for user_cancel in (True, False):
            with self.subTest(user_cancel=user_cancel):
                event = threading.Event()
                stopped = threading.Event()
                started = threading.Event()

                def load(cancel):
                    self.assertTrue(started.wait(3))
                    if user_cancel:
                        cancel.set()
                    else:
                        raise ValueError('invalid model')

                def decode(source, output, cancel):
                    started.set()
                    deadline = time.monotonic() + 3
                    while not cancel.is_set() and time.monotonic() < deadline:
                        time.sleep(.005)
                    if cancel.is_set():
                        stopped.set()
                        raise SeparationCancelled()
                    self.fail('decode was not stopped')

                engine = MlxPianoSeparator()
                engine._load, engine._decode = load, decode
                with self.assertRaises(SeparationCancelled if user_cancel else ValueError):
                    engine._load_and_decode('source', 'pcm', event)
                self.assertTrue(stopped.is_set())
                self.assertEqual(event.is_set(), user_cancel)

    def test_metal_frame_layout_keeps_model_input_and_reconstruction_exact(self):
        from music_studio.mlx_piano import MlxPianoSeparator
        from music_studio.instruments import FFT, HOP
        from music_studio.roformer_transform import istft_bands_last

        rng = np.random.default_rng(72)
        audio = rng.standard_normal((2, 65 * HOP), dtype=np.float32)
        original = NativePianoSeparator._features(None, audio)
        packed = MlxPianoSeparator._features(None, audio)
        flat = packed.transpose(0, 2, 1, 3).reshape(1, -1, 4100)
        self.assertTrue(flat.flags.c_contiguous and np.shares_memory(flat, packed))
        self.assertEqual(flat.tobytes(), original.transpose(0, 2, 1, 3).tobytes())
        mask = rng.standard_normal(flat.shape, dtype=np.float32).reshape(
            -1, 2050, 2).swapaxes(0, 1)
        mask.setflags(write=False)
        expected = apply_complex_mask(original[0], mask)
        actual = apply_complex_mask(packed[0], mask)
        self.assertEqual(actual.tobytes(), expected.tobytes())
        args = (2, FFT, HOP, audio.shape[1])
        self.assertEqual(istft_bands_last(actual, *args).tobytes(),
                         istft_bands_last(expected, *args).tobytes())

    def test_stereo_worker_preserves_channel_order_and_partial_fft_tile(self):
        from music_studio.instruments import FFT, HOP
        from music_studio.roformer_transform import istft_bands_last

        rng = np.random.default_rng(300)
        spectrum = rng.standard_normal((259, 2050, 2), dtype=np.float32).swapaxes(0, 1)
        spectrum.setflags(write=False)
        args = (spectrum, 2, FFT, HOP, 258 * HOP)
        expected = istft_bands_last(*args)
        with ThreadPoolExecutor(max_workers=1) as worker:
            actual = istft_bands_last(*args, worker)
        self.assertEqual(actual.tobytes(), expected.tobytes())

    def test_reconstruction_releases_input_and_model_mask_before_inverse_fft(self):
        refs={}
        def transform(*args):
            value=np.zeros((1,2050,1723,2),np.float32)
            refs['features']=weakref.ref(value)
            return value
        def mask(*args):
            value=np.ones((1,1,2050,1723,2),np.float32)
            refs['mask']=weakref.ref(value)
            return value
        def inverse(spectrum,*args):
            self.assertIsNone(refs['features']())
            self.assertIsNone(refs['mask']())
            self.assertTrue(spectrum.flags.owndata)
            self.assertFalse(np.any(spectrum))
            return np.zeros((2,SEGMENT),np.float64)
        engine=Controlled()
        with patch('music_studio.native_piano.stft_bands_last',side_effect=transform), \
             patch.object(engine,'_mask',new=mask), \
             patch('music_studio.native_piano.istft_bands_last',side_effect=inverse):
            audio=np.zeros((2,SEGMENT),np.float32)
            output=engine._chunk(audio,threading.Event())
        np.testing.assert_array_equal(output,np.zeros((2,2,SEGMENT),np.float32))

    def test_direct_piano_stems_preserve_residual_precision_and_owned_output(self):
        rng=np.random.default_rng(179)
        for left,right in ((np.float32,np.float64),(np.float32,np.float32),(np.float64,np.float64)):
            for strided in (False,True):
                audio=rng.normal(0,.1,(2,4097)).astype(left)
                piano=rng.normal(0,.1,audio.shape).astype(right)
                audio[:,0]=-0.;piano[:,1]=0.
                if strided:audio=audio[:,::-1];piano=piano[:,::-1]
                original_audio,original_piano=audio.copy(),piano.copy()
                expected=np.stack((piano,audio-piano)).astype(np.float32)
                audio.setflags(write=False);piano.setflags(write=False)
                actual=piano_and_backing(audio,piano)
                self.assertEqual(actual.tobytes(),expected.tobytes())
                self.assertEqual(actual.dtype,np.float32)
                self.assertTrue(actual.flags.owndata and actual.flags.c_contiguous and actual.flags.writeable)
                self.assertFalse(np.shares_memory(actual,audio) or np.shares_memory(actual,piano))
                self.assertEqual(audio.tobytes(),original_audio.tobytes())
                self.assertEqual(piano.tobytes(),original_piano.tobytes())

    def test_mask_workspace_preserves_original_arithmetic_and_input_arrays(self):
        rng = np.random.default_rng(82)
        for left, right in ((np.float32,np.float32), (np.float64,np.float64), (np.float32,np.float64)):
            for strided in (False, True):
                with self.subTest(left=left, right=right, strided=strided):
                    spectrum = rng.normal(size=(31,43,2)).astype(left)
                    mask = rng.normal(size=spectrum.shape).astype(right)
                    spectrum[0] = 0;mask[1] = -0.
                    if strided:spectrum=spectrum[:,::-1];mask=mask[:,::-1]
                    original_spectrum, original_mask = spectrum.copy(), mask.copy()
                    a,b=spectrum[...,0],spectrum[...,1];c,d=mask[...,0],mask[...,1]
                    expected=np.stack((a*c-b*d,a*d+b*c),axis=-1)
                    actual=apply_complex_mask(spectrum,mask)
                    self.assertEqual(actual.dtype,expected.dtype)
                    self.assertEqual(actual.tobytes(),expected.tobytes())
                    self.assertEqual(spectrum.tobytes(),original_spectrum.tobytes())
                    self.assertEqual(mask.tobytes(),original_mask.tobytes())

    def test_model_receipt_imports_when_mac_app_is_a_standalone_entrypoint(self):
        namespace = runpy.run_path(str(Path(__file__).resolve().parents[1]/'music_studio/mac_app.py'))
        self.assertFalse(namespace['__package__'])
        from music_studio.native_piano_assets import HEAD
        from music_studio.piano_backend import selected_piano_backend
        identity = namespace['native_piano_identity']()
        self.assertEqual(identity['backend'], selected_piano_backend())
        self.assertEqual(identity['head_sha256'], HEAD['sha256'])
        from music_studio.mlx_piano_assets import WEIGHTS
        with patch('music_studio.piano_backend.sys.platform', 'darwin'), \
             patch('music_studio.piano_backend.platform.machine', return_value='arm64'), \
             patch.dict('os.environ', {}, clear=True):
            identity = namespace['native_piano_identity']()
        self.assertEqual(identity['backend'], 'mlx')
        self.assertEqual(identity['mlx_weights_sha256'], WEIGHTS['sha256'])
        with patch.dict('os.environ', {'BLAZE_PIANO_BACKEND':'onnx'}):
            identity = namespace['native_piano_identity']()
        self.assertEqual(identity['backend'], 'onnx')

    def test_piano_backend_defaults_to_metal_only_on_apple_silicon(self):
        from music_studio.piano_backend import selected_piano_backend
        with patch.dict('os.environ', {}, clear=True), \
             patch('music_studio.piano_backend.sys.platform', 'darwin'), \
             patch('music_studio.piano_backend.platform.machine', return_value='arm64'):
            self.assertEqual(selected_piano_backend(), 'mlx')
        with patch.dict('os.environ', {}, clear=True), \
             patch('music_studio.piano_backend.sys.platform', 'darwin'), \
             patch('music_studio.piano_backend.platform.machine', return_value='x86_64'):
            self.assertEqual(selected_piano_backend(), 'onnx')
        with patch.dict('os.environ', {'BLAZE_PIANO_BACKEND':'invalid'}):
            with self.assertRaisesRegex(ValueError, 'Choose mlx or onnx'):
                selected_piano_backend()

    def test_staging_requires_the_exact_local_artifact_and_never_downloads_it(self):
        from tools.stage_macos_studio import stage_native_piano
        payload = b'controlled artifact bytes'
        head = {'file': 'head-piano.onnx', 'bytes': len(payload), 'sha256': hashlib.sha256(payload).hexdigest()}
        with tempfile.TemporaryDirectory() as d, patch('music_studio.native_piano_assets.HEAD', head), patch('tools.stage_macos_studio.fetch', side_effect=AssertionError('Unexpected model download')):
            root = Path(d); cache = root/'cache';cache.mkdir()
            with self.assertRaisesRegex(ValueError, 'Build and verify'):
                stage_native_piano(cache, root/'missing')
            (cache/head['file']).write_bytes(payload)
            stage_native_piano(cache, root/'staged')
            self.assertEqual((root/'staged'/head['file']).read_bytes(), payload)
            self.assertEqual(json.loads((root/'staged/manifest.json').read_text())['head'], head)
            (cache/head['file']).write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'checksum'):
                stage_native_piano(cache, root/'bad')

    def test_native_complex_mask_preserves_phase_and_high_band(self):
        audio = write_values = np.zeros((2, SEGMENT), dtype='float32')
        t = np.arange(SEGMENT) / 44100
        write_values[0] = .1*np.sin(2*np.pi*16000*t)
        write_values[1] = .1*np.sin(2*np.pi*220*t)
        estimates = Controlled()._chunk(audio, threading.Event())
        interior = slice(4096, -4096)
        expected = .05*np.sin(2*np.pi*16000*t) + .025*np.cos(2*np.pi*16000*t)
        np.testing.assert_allclose(estimates[0, 0, interior], expected[interior], atol=2e-6)
        np.testing.assert_allclose(estimates.sum(axis=0), audio, atol=1e-8)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_short_and_long_stereo_reconstruct_with_exact_length(self):
        for count in (137, SEGMENT+137):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as d:
                root = Path(d); source = root/'original.wav'
                original = write_source(source, count)
                progress = []
                paths = Controlled().separate(source, root/'out', progress=lambda p, m: progress.append(p))
                self.assertEqual(list(paths), ['piano', 'accompaniment'])
                piano, accompaniment = (read_output(paths[k]) for k in paths)
                self.assertEqual(piano.shape, original.shape)
                np.testing.assert_allclose(piano+accompaniment, original, atol=1e-7)
                self.assertTrue(all(np.isfinite(x).all() for x in (piano, accompaniment)))
                self.assertTrue(all(0 <= p <= 1 for p in progress))
                self.assertTrue(all(a <= b for a, b in zip(progress, progress[1:])))
                self.assertEqual(progress[-1], 1)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_mlx_pipeline_preserves_both_wavs_across_silent_and_active_windows(self):
        from music_studio.mlx_piano import MlxPianoSeparator

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'padded.wav'
            # The only sound is one sample in the right channel near the end.
            # The first two overlapping contexts are exactly silent.
            samples = np.zeros((SEGMENT + 137, 2), dtype='<i2')
            samples[-10, 1] = 1
            with wave.open(str(source), 'wb') as stream:
                stream.setparams((2, 2, 44100, 0, 'NONE', 'not compressed'))
                stream.writeframes(samples.tobytes())

            baseline = Controlled().separate(source, root / 'serial')
            engine = MlxPianoSeparator()
            progress = []
            reference = Controlled()
            def predict(features, event, *, check):
                check()
                return reference._masked_spectrum(features, event)

            with patch.object(engine, '_load'), patch.object(engine, '_masked_spectrum', wraps=predict) as infer:
                outputs = engine.separate(source, root / 'parallel', lambda f, _: progress.append(f))
            self.assertEqual(engine.silent_chunks, 2)
            self.assertEqual(infer.call_count, 2)
            self.assertEqual(progress, sorted(progress))
            self.assertEqual(progress[-1], 1)
            for stem in ('piano', 'accompaniment'):
                self.assertEqual(outputs[stem].read_bytes(), baseline[stem].read_bytes())

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_mlx_writer_cancellation_removes_both_partial_tracks(self):
        from music_studio.mlx_piano import MlxPianoSeparator

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            source = root / 'cancel.wav'
            write_source(source, 4410)
            before = source.read_bytes()
            cancel = threading.Event()
            engine = MlxPianoSeparator()

            def cancel_during_write(audio, masked, event, fft):
                event.set()
                return np.zeros((2, *audio.shape), dtype=np.float32)

            with patch.object(engine, '_load'), patch.object(engine, '_masked_spectrum'), \
                 patch.object(engine, '_reconstruct', side_effect=cancel_during_write) as reconstruct:
                with self.assertRaises(SeparationCancelled):
                    engine.separate(source, root / 'out', cancel_event=cancel)
            reconstruct.assert_called_once()
            self.assertTrue(cancel.is_set())
            self.assertEqual(list((root / 'out').iterdir()), [])
            self.assertEqual(source.read_bytes(), before)

    def test_missing_model_never_silently_uses_spleeter(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, 'missing or damaged'):
                NativePianoSeparator(d)._load(threading.Event())

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_bad_mask_and_cancellation_remove_partial_files(self):
        class Invalid(Controlled):
            def _mask(self, features, event):
                return np.full((1, 1, 2, 3, 2), np.nan)
        class Cancelled(Controlled):
            def _mask(self, features, event):
                event.set()
                raise SeparationCancelled('Cancelled')
        for kind, error in ((Invalid, ValueError), (Cancelled, SeparationCancelled)):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as d:
                root = Path(d); source = root/'original.wav'; write_source(source, 137)
                original = source.read_bytes()
                with self.assertRaises(error):
                    kind().separate(source, root/'out')
                self.assertEqual(list((root/'out').iterdir()), [])
                self.assertEqual(source.read_bytes(), original)

    @unittest.skipUnless(os.environ.get('BLAZE_REAL_NATIVE_PIANO'), 'Real native model requested explicitly')
    def test_real_native_model_outputs_and_identity(self):
        from music_studio.native_piano_assets import HEAD, manifest
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); source = root/'original.wav'; original = write_source(source, 44100)
            engine = NativePianoSeparator(os.environ['BLAZE_STEM_MODEL_DIR'])
            self.assertEqual(json.loads((engine.piano_directory/'manifest.json').read_text()), manifest())
            paths = engine.separate(source, root/'out')
            piano, accompaniment = (read_output(paths[k]) for k in paths)
            self.assertEqual(piano.shape, original.shape)
            self.assertTrue(np.isfinite(piano).all())
            np.testing.assert_allclose(piano+accompaniment, original, atol=1e-7)
            self.assertIn(HEAD['sha256'], [r['model_sha256'] for r in engine.runtime.records])


if __name__ == '__main__':
    unittest.main()
