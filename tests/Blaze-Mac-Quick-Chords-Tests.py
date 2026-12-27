"""Check the standalone Mac chord-only worker without neural weights."""
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.chords import ROOTS, INTERVALS
from music_studio.engine import AnalysisCancelled
from music_studio.quick_chords import QuickAnalyzer, QuickBundle, timeline, _pcm_wave
from music_studio.server import Studio
from music_studio.store import export_csv, validate
from music_studio.waveform import Waveforms


def tones(rate, seconds, notes):
    t = np.arange(round(rate*seconds)) / rate
    return sum(.1*np.sin(2*np.pi*t*440*2**((n-69)/12)) for n in notes)


class QuickChordsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / 'test.wav'

    def recording(self, rate=44100, channels=2, seconds=2):
        samples = np.concatenate([tones(rate, seconds, [48, 52, 55]), np.zeros(rate),
                                  tones(rate, seconds, [57, 60, 64, 67])])
        audio = np.repeat((samples * 32767).astype('<i2'), channels)
        with wave.open(str(self.path), 'wb') as stream:
            stream.setparams((channels, 2, rate, 0, 'NONE', 'not compressed'))
            stream.writeframes(audio.tobytes())
        return len(samples)

    def test_all_supported_chords_in_root_position(self):
        for quality in ('maj', 'min', 'dim', 'sus2', 'sus4', '7', 'maj7', 'min7'):
            for root, name in enumerate(ROOTS):
                with self.subTest(root=name, quality=quality):
                    signal = tones(2205, 2, [48+root+i for i in INTERVALS[quality]])
                    events = timeline(signal, 2205, 2, lambda: None)
                    self.assertEqual([e['chord'] for e in events], [name+':'+quality])

    def test_rests_and_unsupported_tones(self):
        for signal, label in [(np.zeros(4410), 'N'), (tones(2205, 2, [60]), 'X'),
                              (tones(2205, 2, [48, 55]), 'X'),
                              (np.random.default_rng(42).normal(size=4410), 'X')]:
            self.assertEqual([e['chord'] for e in timeline(signal, 2205, 2, lambda: None)], [label])

    def test_odd_length_and_filter_chunk_boundaries(self):
        for rate, channels in [(8000, 1), (44100, 2), (48000, 1), (96000, 2)]:
            count = self.recording(rate, channels, 8.01)
            signal, hz, duration = _pcm_wave(self.path, lambda: None)
            self.assertEqual(duration, count/rate)
            events = timeline(signal, hz, duration, lambda: None)
            self.assertEqual(events[-1]['end'], duration)
            self.assertEqual([e['chord'] for e in events], ['C:maj', 'N', 'A:min7'])
            self.assertAlmostEqual(events[1]['start'], 8.01, delta=.125)
            self.assertAlmostEqual(events[1]['end'], 9.01, delta=.125)

    def test_worker_is_mac_only_and_saves_distinct_correctable_results(self):
        self.recording()
        studio = Studio(self.root/'state', 'ffmpeg', self.path)
        self.addCleanup(studio.close)
        with self.assertRaises(ValueError):
            studio.analyze('quick')
        studio.presentation = 'mac'
        with patch('music_studio.server.ModelBundle', side_effect=AssertionError('Loaded neural models')):
            studio.analyze('quick')
            studio.worker.join(10)
        self.assertEqual(studio.state['analysisTask']['status'], 'done')
        value = validate(studio.state['result'])
        self.assertEqual(value['engine_version'], 'quick1')
        self.assertFalse(value['beats'])
        self.assertIsNone(value['tempo_bpm'])
        self.assertNotIn('analysis_stage', value)
        self.assertEqual([e['chord'] for e in value['chords']], ['C:maj', 'N', 'A:min7'])
        # The cache uses the pinned copy's name. Only Studio restores the display name.
        cached = studio.store.load(value['analysis_id'])
        self.assertEqual(value['audio_file'], self.path.name)
        self.assertEqual(dict(cached, audio_file=self.path.name), value)
        self.assertNotEqual(studio.store.identity(dict(value, engine_version='structured1')), value['analysis_id'])
        self.assertIn(b'C#:maj', export_csv(value, 1))
        studio.store.edit(value, 0, 'F:maj')
        with patch.object(QuickAnalyzer, 'analyze', side_effect=AssertionError('Unnecessary replay')):
            studio.analyze('quick')
            studio.worker.join(10)
        self.assertEqual(studio.state['analysisTask']['status'], 'done')
        self.assertEqual(studio.state['result']['chords'][0]['chord'], 'F:maj')

    def test_native_waveform_uses_exact_samples_and_skips_private_copy(self):
        import struct
        for rate, channels in ((44100, 2), (48000, 1)):
            self.recording(rate, channels, 8.01)
            # Exercise non-audio chunks before and after the samples.
            raw = self.path.read_bytes()
            extra = b'JUNK' + struct.pack('<I', 4) + b'abcd'
            self.path.write_bytes(b'RIFF' + struct.pack('<I', len(raw)-8+2*len(extra)) +
                                  raw[8:12] + extra + raw[12:] + extra)
            cold = QuickAnalyzer(QuickBundle(), 'ffmpeg').analyze(self.path)
            studio = Studio(self.root/str(rate), 'ffmpeg', self.path)
            self.addCleanup(studio.close)
            studio.presentation = 'mac'
            studio.waveforms = Waveforms('unused')
            wave_data = studio.waveforms.get(self.path)
            self.assertNotIn('_prepared', wave_data)
            self.assertEqual(wave_data['sourceSampleRate'], rate)
            self.assertEqual(wave_data['sourceChannels'], channels)
            self.assertEqual(wave_data['duration'], cold['duration'])
            self.assertTrue(wave_data['chordPreview'])
            prepared = studio.waveforms.prepared_pcm(cold['source_sha256'])
            self.assertFalse(prepared[1][0].flags.writeable)
            np.testing.assert_array_equal(prepared[1][0], _pcm_wave(self.path, lambda: None)[0])
            with patch.object(QuickAnalyzer, '_decode', side_effect=AssertionError('Second decode')), \
                    patch('music_studio.server.shutil.disk_usage', side_effect=AssertionError('Private copy')):
                studio.analyze('quick')
                studio.worker.join(10)
            self.assertEqual(studio.state['analysisTask']['status'], 'done', studio.state['error'])
            for key in ('waveform', 'duration', 'key', 'chords', 'source_sha256'):
                self.assertEqual(studio.state['result'][key], cold[key])

    def test_native_peaks_include_both_sides_of_filter_boundaries(self):
        count = 20*32768 + 301
        samples = np.random.default_rng(24).integers(-32768, 32768, size=(count, 2), dtype='<i2')
        with wave.open(str(self.path), 'wb') as stream:
            stream.setparams((2, 2, 44100, count, 'NONE', 'not compressed'))
            stream.writeframes(samples.tobytes())
        value = Waveforms('unused').get(self.path)
        edges = np.arange(8192)*count//8192
        expected = np.stack([op.reduceat(samples, edges, axis=0).T for op in (np.minimum, np.maximum)], axis=-1)
        np.testing.assert_array_equal(value['peaks'], np.round(expected/32768., 6))

    def test_changed_wave_cannot_reuse_prepared_audio(self):
        self.recording()
        studio = Studio(self.root/'state', 'ffmpeg', self.path)
        self.addCleanup(studio.close)
        studio.presentation = 'mac'
        studio.waveforms = Waveforms('unused')
        studio.waveforms.get(self.path)
        raw = self.path.read_bytes()
        self.path.write_bytes(raw[:44] + bytes(len(raw)-44))
        studio.analyze('quick')
        studio.worker.join(10)
        self.assertEqual(studio.state['analysisTask']['status'], 'done')
        self.assertEqual([e['chord'] for e in studio.state['result']['chords']], ['N'])

    def test_truncation_and_cancellation(self):
        self.recording()
        self.path.write_bytes(self.path.read_bytes()[:-20])
        with self.assertRaises(ValueError):
            _pcm_wave(self.path, lambda: None)
        analyzer = QuickAnalyzer(QuickBundle(), 'ffmpeg')
        analyzer.cancel()
        with self.assertRaises(AnalysisCancelled):
            analyzer.analyze(self.path)

    @unittest.skipUnless(shutil.which('ffmpeg'), 'FFmpeg required')
    def test_compressed_source(self):
        self.recording()
        compressed = self.path.with_suffix('.flac')
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(self.path), str(compressed)], check=True)
        result = validate(QuickAnalyzer(QuickBundle(), 'ffmpeg').analyze(compressed))
        self.assertEqual([e['chord'] for e in result['chords']], ['C:maj', 'N', 'A:min7'])

    @unittest.skipUnless(shutil.which('ffmpeg') and sys.platform != 'win32', 'POSIX FFmpeg required')
    def test_waveform_audio_reuse_is_private_verified_and_matches_cold_decode(self):
        self.recording()
        compressed = self.path.with_suffix('.flac')
        subprocess.run(['ffmpeg', '-v', 'error', '-i', str(self.path), str(compressed)], check=True)
        cold = QuickAnalyzer(QuickBundle(), 'ffmpeg').analyze(compressed)
        studio = Studio(self.root/'state', 'ffmpeg', compressed)
        self.addCleanup(studio.close)
        studio.presentation = 'mac'
        studio.waveforms = Waveforms('ffmpeg')
        checksum = hashlib.sha256(compressed.read_bytes()).hexdigest()
        for _ in range(2):
            public = studio.waveforms.get(compressed)
            self.assertNotIn('_prepared', public)
        self.assertIsNotNone(studio.waveforms.prepared_pcm(checksum))
        self.assertIsNone(studio.waveforms.prepared_pcm('different recording'))
        with patch.object(QuickAnalyzer, '_decode', side_effect=AssertionError('Second decode')):
            studio.analyze('quick')
            studio.worker.join(10)
        self.assertEqual(studio.state['analysisTask']['status'], 'done')
        for key in ('waveform', 'duration', 'key', 'chords', 'source_sha256'):
            self.assertEqual(studio.state['result'][key], cold[key])
        studio.waveforms.close()
        self.assertIsNone(studio.waveforms.prepared_pcm(checksum))


if __name__ == '__main__':
    unittest.main()
