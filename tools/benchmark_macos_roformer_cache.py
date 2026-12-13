"""Compare bounded Core ML session reuse for the production RoFormer graphs.

This measures repeated full-context graph passes with the pinned production
weights. It checks output bytes across cache sizes; it does not change the
application's default cache policy.
"""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import statistics
import sys
import threading
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DEFAULT_BASELINE_BYTES = 32 * 1024 ** 2
DEFAULT_CANDIDATE_BYTES = 160 * 1024 ** 2


def digest(value):
    return hashlib.sha256(memoryview(np.ascontiguousarray(value)).cast('B')).hexdigest()


def run_variant(models, cache, cache_bytes, contexts, signal):
    from music_studio.roformer import RoformerSeparator

    engine = RoformerSeparator(models, runtime_backend='coreml',
                               session_cache_bytes=cache_bytes)
    engine.runtime.cache = cache
    elapsed = []
    output_hashes = []
    retained_model_bytes = 0
    try:
        for _ in range(contexts):
            started = time.perf_counter()
            output = engine._predict(signal, threading.Event())
            elapsed.append(time.perf_counter() - started)
            output_hashes.append(digest(output))
            del output
    finally:
        retained_model_bytes = engine.runtime._session_bytes
        engine.runtime.close()
    records = engine.runtime.records
    return {
        'session_cache_bytes': cache_bytes,
        'seconds_by_context': elapsed,
        'median_seconds_per_context': statistics.median(elapsed),
        'session_creations': len(records),
        'session_reuses': sum(row.get('session_reuses', 0) for row in records),
        'retained_model_bytes_before_close': retained_model_bytes,
        'model_sha256': [row['model_sha256'] for row in records],
        'provider_registrations': sorted({provider for row in records
                                          for provider in row['registered_providers']}),
        'output_sha256': output_hashes,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--models', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--contexts', type=int, default=4)
    parser.add_argument('--runs', type=int, default=2)
    args = parser.parse_args()
    if (sys.platform != 'darwin' or platform.machine().lower() not in ('arm64', 'aarch64')
            or int(platform.mac_ver()[0].split('.')[0]) < 26):
        parser.error('Run the Core ML session comparison on Apple Silicon macOS 26 or newer.')
    if not 2 <= args.contexts <= 20 or not 1 <= args.runs <= 5:
        parser.error('Choose 2–20 contexts and 1–5 paired runs.')
    if args.output.exists():
        parser.error('Choose a new output file.')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    cache = args.output.parent / (args.output.stem + '-coreml-cache')
    cache.mkdir()
    # Build the same full-context input shape from a deterministic stereo
    # signal, using the production transform rather than arbitrary tensors.
    from music_studio.roformer import FFT, HOP, RATE, SEGMENT
    from music_studio.roformer_transform import stft_bands_last
    seconds = np.arange(SEGMENT, dtype=np.float32) / RATE
    waveform = np.stack((
        .10 * np.sin(2 * np.pi * 220 * seconds) + .03 * np.sin(2 * np.pi * 330 * seconds),
        .08 * np.sin(2 * np.pi * 165 * seconds) + .02 * np.sin(2 * np.pi * 440 * seconds),
    )).astype(np.float32)
    signal = stft_bands_last(waveform, FFT, HOP)
    report = {
        'macos': platform.mac_ver()[0],
        'architecture': platform.machine(),
        'contexts_per_run': args.contexts,
        'paired_runs': args.runs,
        'weights': 'checksum verified by the production RoFormer runtime',
        'notes': [
            'The benchmark runs the complete production graph chain on Core ML with CPUAndGPU.',
            'Only the per-job in-memory ONNX session cache differs between variants.',
            'Output bytes must match exactly before timing results are accepted.',
            'Session-cache bytes bound ONNX file sizes, not Core ML or GPU resident memory.',
        ],
        'runs': [],
    }
    warmup = run_variant(args.models, cache, DEFAULT_BASELINE_BYTES, 1, signal)
    reference_output_sha = warmup['output_sha256'][0]
    report['warmup'] = {
        'contexts': 1,
        'session_creations': warmup['session_creations'],
        'output_sha256': reference_output_sha,
        'note': 'Populates the shared Core ML compilation cache before timing either variant.',
    }
    print('BLAZE_ROFORMER_CACHE_WARMUP ' + json.dumps(report['warmup']), flush=True)
    for repeat in range(args.runs):
        variants = [('baseline', DEFAULT_BASELINE_BYTES),
                    ('candidate', DEFAULT_CANDIDATE_BYTES)]
        if repeat % 2:
            variants.reverse()
        pair = {}
        for name, budget in variants:
            value = run_variant(args.models, cache, budget, args.contexts, signal)
            pair[name] = value
            if any(item != reference_output_sha for item in value['output_sha256']):
                raise ValueError('The session-cache candidate changed RoFormer output bytes.')
            print('BLAZE_ROFORMER_CACHE ' + json.dumps({'repeat': repeat, 'variant': name,
                                                       'seconds': value['seconds_by_context'],
                                                       'session_creations': value['session_creations'],
                                                       'session_reuses': value['session_reuses']}), flush=True)
        if pair['baseline']['output_sha256'] != pair['candidate']['output_sha256']:
            raise ValueError('Baseline and candidate RoFormer outputs differ.')
        if (pair['candidate']['session_creations'] >= pair['baseline']['session_creations']
                or pair['candidate']['session_reuses'] <= pair['baseline']['session_reuses']):
            raise ValueError('The larger cache did not reduce graph creation and reuse the retained layers.')
        report['runs'].append(pair)
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    for name in ('baseline', 'candidate'):
        samples = [value[name]['median_seconds_per_context'] for value in report['runs']]
        report.setdefault('summary', {})[name] = {
            'median_seconds_per_context': statistics.median(samples),
            'median_session_creations': statistics.median(
                value[name]['session_creations'] for value in report['runs']),
            'median_session_reuses': statistics.median(
                value[name]['session_reuses'] for value in report['runs']),
        }
    report['summary']['candidate_speedup_percent'] = round(
        100 * (1 - report['summary']['candidate']['median_seconds_per_context'] /
               report['summary']['baseline']['median_seconds_per_context']), 2)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print('BLAZE_ROFORMER_CACHE_SUMMARY ' + json.dumps(report['summary']), flush=True)


if __name__ == '__main__':
    main()
