"""Measure preview and beat-aware chord decoding on the same model predictions."""
import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio import native_chords
from music_studio.engine import Analyzer, ModelBundle


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--models', type=Path, required=True)
    parser.add_argument('--ffmpeg', required=True)
    args = parser.parse_args()
    # Run the acoustic models once. Only the decoder calls below are timed.
    os.environ['BLAZE_STEM_BACKEND'] = 'cpu'
    os.environ['BLAZE_REQUIRE_NATIVE_CHORDS'] = '1'
    if not native_chords.available():
        raise RuntimeError('Build the native library before measuring the decoder.')
    bundle = ModelBundle(args.models, 'powerful')
    original = bundle.structured.decode
    report = {}

    def compare(*inputs):
        stage = 'final' if report else 'preview'
        samples = {'numpy': [], 'rust': []}
        expected = None
        # Warm up once per implementation and alternate order across six pairs.
        for trial in range(7):
            order = ('numpy', 'rust') if trial % 2 == 0 else ('rust', 'numpy')
            for implementation in order:
                with patch.object(native_chords, 'available', return_value=implementation == 'rust'):
                    started = time.perf_counter()
                    frames = original(*inputs)
                    elapsed = time.perf_counter() - started
                if expected is None:
                    expected = frames
                if frames != expected:
                    raise AssertionError(f'{implementation} changed {stage} frames in trial {trial}.')
                if trial:
                    samples[implementation].append(elapsed)
        report[stage] = {'frames': len(expected), 'exact': True, 'median_seconds': {
            name: statistics.median(values) for name, values in samples.items()}}
        return expected

    analyzer = Analyzer(bundle, args.ffmpeg)
    analyzer.chords_ready = lambda _: None
    with patch.object(bundle.structured, 'decode', compare), \
            patch.object(native_chords, 'decode_blocks', wraps=native_chords.decode_blocks) as rust:
        analyzer.analyze(args.source)
        if rust.call_count != 7 * len(report):
            raise RuntimeError('The expected Rust calls did not run.')
    if set(report) != {'preview', 'final'}:
        raise RuntimeError('Use a recording with a detectable beat grid.')
    print('BLAZE_CHORD_DECODER_COMPARISON ' + json.dumps(report), flush=True)


if __name__ == '__main__':
    main()
