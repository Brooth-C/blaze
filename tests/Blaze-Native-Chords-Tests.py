"""Compare the Mac Rust chord decoder with the portable NumPy implementation."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio import native_chords
from music_studio.structured import StructuredRecognizer, sequence_decode


def blocks(scores, size=128):
    """Produce the same preselected candidates as the ensemble."""
    width = min(20, scores.shape[1])
    for start in range(0, len(scores), size):
        rows = scores[start:start + size]
        tops = np.argpartition(rows, -width, axis=1)[:, -width:].copy()
        yield rows, tops


class DecoderAvailability(unittest.TestCase):
    def test_older_decoder_without_candidate_selector_uses_portable_path(self):
        with patch.object(native_chords, '_decoder', return_value=object()), \
                patch.object(native_chords, '_candidate_selector', return_value=None):
            self.assertFalse(native_chords.available())


class NativeChords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not native_chords.available():
            if os.environ.get('BLAZE_REQUIRE_NATIVE_CHORDS') == '1':
                raise AssertionError('The native chord decoder is required for this build.')
            raise unittest.SkipTest('Build the native chord decoder to check Rust parity.')

    def assert_path(self, scores, penalties, size=128):
        expected = sequence_decode(scores, penalties)
        actual = native_chords.decode_blocks(blocks(scores, size), penalties, lambda: None)
        self.assertEqual(actual.dtype, np.int32)
        np.testing.assert_array_equal(actual, expected)

    def test_short_songs_and_partial_blocks(self):
        rng = np.random.default_rng(351)
        for frames, width in ((0, 25), (1, 1), (127, 19), (128, 20), (129, 21), (513, 1381)):
            with self.subTest(frames=frames, width=width):
                scores = rng.normal(size=(frames, width)).astype(np.float32)
                penalties = rng.choice([1.8, 2.8], frames).astype(np.float32)
                self.assert_path(scores, penalties)

    def test_native_top_candidates_match_numpy_with_cutoff_ties(self):
        rng = np.random.default_rng(532)
        for frames, width, tied in ((128, 1381, False), (73, 25, True),
                                    (10, 7, False), (4, 1, True)):
            scores = rng.normal(size=(frames, width)).astype(np.float32)
            if tied:
                scores = np.round(scores)
            actual = native_chords.top_candidates(scores)
            k = min(20, width)
            expected = np.argpartition(scores, -k, axis=1)[:, -k:]
            np.testing.assert_array_equal(np.sort(actual, axis=1), np.sort(expected, axis=1))
        with self.assertRaises(ValueError):
            native_chords.top_candidates(np.zeros((129, 25), np.float32))

    def test_ties_quiet_frames_and_zero_change_cost(self):
        rng = np.random.default_rng(612)
        scores = rng.integers(-5, 1, size=(384, 170)).astype(np.float32)
        scores[64:128] = 0
        scores[200:260] = -1000
        scores[200:260, 0] = 0
        penalties = rng.choice([0., 1., 2.8], len(scores)).astype(np.float32)
        for size in (1, 73, 128):
            with self.subTest(size=size):
                self.assert_path(scores, penalties, size)

    def test_history_survives_a_label_dropping_out_of_the_top_twenty(self):
        scores = np.full((257, 41), -15., dtype=np.float32)
        scores[:, 0] = 0
        scores[128, 0] = -1
        scores[128, 1:21] = 0
        self.assert_path(scores, np.full(len(scores), 2.8, dtype=np.float32))

    def test_accumulator_preserves_sub_float32_margin(self):
        # Rounding -1 - 2**-24 to float32 at frame two flips the winning path.
        scores = np.array([[0., -2**-24], [-1., -1.], [-2**-25, 0.]], dtype=np.float32)
        self.assert_path(scores, np.full(3, 2.8, dtype=np.float32), size=1)

    def test_invalid_indices_and_inconsistent_blocks_are_rejected(self):
        rows, tops = next(blocks(np.zeros((4, 25), dtype=np.float32)))
        for index in (-1, 25, tops[0, 1]):  # out of range or duplicated
            invalid = tops.copy()
            invalid[0, 0] = index
            with self.subTest(index=index), self.assertRaises(ValueError):
                native_chords.decode_blocks(iter([(rows, invalid)]), np.ones(4, np.float32), lambda: None)
        for count in (3, 5):
            with self.subTest(count=count), self.assertRaises(ValueError):
                native_chords.decode_blocks(blocks(rows), np.ones(count, np.float32), lambda: None)
        other = next(blocks(np.zeros((4, 26), dtype=np.float32)))
        with self.assertRaises(ValueError):
            native_chords.decode_blocks(iter([(rows, tops), other]), np.ones(8, np.float32), lambda: None)

    def test_cancellation_interrupts_streaming_and_allows_retry(self):
        scores = np.zeros((1024, 25), dtype=np.float32)
        penalties = np.full(len(scores), 2.8, dtype=np.float32)
        consumed = 0

        def stream():
            nonlocal consumed
            for rows, tops in blocks(scores):
                consumed += len(rows)
                yield rows, tops

        def check():
            if consumed >= 256:
                raise InterruptedError('cancelled')

        with self.assertRaisesRegex(InterruptedError, 'cancelled'):
            native_chords.decode_blocks(stream(), penalties, check)
        self.assertLess(consumed, len(scores))
        self.assert_path(scores, penalties)

    def test_structured_recognition_uses_rust_and_preserves_full_frames(self):
        recognizer = object.__new__(StructuredRecognizer)
        recognizer.labels = ['N', 'C:maj', 'D:min']
        recognizer.components = np.array([[0, 0, 0, 0, 0, 0],
                                          [1, 1, 0, 0, 0, 0],
                                          [2, 3, 0, 0, 0, 0]], dtype=np.int32)
        count = 257
        heads = [np.zeros((count, width), dtype=np.float32) for width in (73, 13, 4, 4, 3, 3)]
        for head in heads[2:]:
            head[:, 0] = 1.
        heads[0][:128, :3] = [.01, .98, .01]
        heads[0][128:, :3] = [.01, .01, .98]
        heads[1][:128, [0, 1]] = [.01, .99]
        heads[1][128:, [0, 3]] = [.01, .99]
        baseline = np.tile(np.array([.01, .98, .01], dtype=np.float32), (65, 1))
        baseline[32:] = [.01, .01, .98]
        pcm = np.full(count * 512, .1, dtype=np.float32)
        pcm[:4096] = 0.
        for beats in ([], [0., 1., 2., 3., 4., 5.]):
            args = (heads, baseline, recognizer.labels, len(pcm) / 22050, beats, pcm)
            with patch.dict(os.environ, BLAZE_REQUIRE_NATIVE_CHORDS='0'), \
                    patch.object(native_chords, 'available', return_value=False):
                expected = recognizer.decode(*args)
            with patch.dict(os.environ, BLAZE_REQUIRE_NATIVE_CHORDS='1'), \
                    patch.object(native_chords, 'decode_blocks', wraps=native_chords.decode_blocks) as decode:
                actual = recognizer.decode(*args)
                decode.assert_called_once()
            self.assertEqual({f['chord'] for f in actual}, set(recognizer.labels))
            self.assertEqual(actual, expected)


if __name__ == '__main__':
    unittest.main()
