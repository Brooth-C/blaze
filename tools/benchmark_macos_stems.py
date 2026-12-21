"""Measure actual Mac file-to-WAV time and provider delegation, never guess GPU use.

Run on macOS26 Apple Silicon. First run uses a fresh private CoreML disk cache;
subsequent runs reuse it. Profile kernel durations are not wall-clock timings.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import resource
import signal
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def provider_summary(records):
    result = {}
    for record in records:
        if not record.get('profile'):
            continue
        for event in json.loads(Path(record['profile']).read_text()):
            provider = event.get('args', {}).get('provider')
            if event.get('cat') != 'Node' or not provider:
                continue
            entry = result.setdefault(provider, {'node_events': 0, 'sum_reported_microseconds': 0})
            entry['node_events'] += 1
            entry['sum_reported_microseconds'] += event.get('dur', 0)
    return result


def command(*args):
    return subprocess.check_output(args, text=True, timeout=10).strip()


def compare_wavs(reference, actual):
    """Compare our float WAVs in bounded blocks, including near-silent stems."""
    import numpy as np
    count, power, error, maximum = 0, 0., 0., 0.
    with Path(reference).open('rb') as left, Path(actual).open('rb') as right:
        header = left.read(58)
        if len(header) != 58 or header[:4] != b'RIFF' or right.read(58) != header:
            raise ValueError('CPU and candidate WAV formats or durations differ.')
        while True:
            a, b = left.read(65536 * 8), right.read(65536 * 8)
            if len(a) != len(b) or len(a) % 8:
                raise ValueError('CPU and candidate WAV lengths differ.')
            if not a:
                break
            a, b = np.frombuffer(a, dtype='<f4').astype('float64'), np.frombuffer(b, dtype='<f4').astype('float64')
            if not np.isfinite(a).all() or not np.isfinite(b).all():
                raise ValueError('A comparison WAV contains invalid samples.')
            delta = a-b
            count += len(a);power += float(np.dot(a, a));error += float(np.dot(delta, delta))
            maximum = max(maximum, float(np.abs(delta).max()))
    if not count:
        raise ValueError('Cannot compare empty WAVs.')
    return {'rms_error': math.sqrt(error/count), 'normalized_rms_error': math.sqrt(error/max(power, count*1e-12)),
            'max_abs_error': maximum, 'compared_samples': count}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--models', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--backend', choices=['cpu', 'coreml', 'mlx'], default='cpu')
    parser.add_argument('--mode', choices=['piano', 'piano-legacy'], default='piano')
    parser.add_argument('--piano-speed', choices=['quality', 'fast'], default='quality')
    parser.add_argument('--runs', type=int, choices=range(1, 6), default=2)
    parser.add_argument('--reference', type=Path, help='CPU benchmark.json for numeric output comparison')
    args = parser.parse_args()
    if (sys.platform != 'darwin' or platform.machine().lower() != 'arm64'
            or platform.mac_ver()[0].split('.')[0] != '26'):
        parser.error('Measure Blaze stems on macOS26 Apple Silicon only.')
    if args.mode == 'piano-legacy' and args.backend != 'cpu':
        parser.error('The legacy Spleeter baseline uses CPU execution.')
    if args.mode == 'piano-legacy' and args.piano_speed != 'quality':
        parser.error('The legacy Spleeter baseline does not support Fast separation.')
    source = args.source.resolve(strict=True)
    if not source.is_file() or not 0 < source.stat().st_size <= 2 * 1024**3:
        parser.error('Choose a local recording smaller than 2 GB.')
    if args.output.exists() and any(args.output.iterdir()):
        parser.error('Choose a new empty benchmark output directory.')
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ['BLAZE_STEM_BACKEND'] = 'cpu' if args.backend == 'mlx' else args.backend
    from music_studio.native_piano import NativePianoSeparator
    from music_studio.piano import PianoSeparator
    from music_studio.stem_runtime import StemRuntime
    from music_studio.mlx_piano import MlxPianoSeparator
    import onnxruntime as ort
    event = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: event.set())
    duration = float(command('ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-show_entries', 'format=duration',
                             '-of', 'default=nw=1:nk=1', str(source)))
    if not math.isfinite(duration) or not duration > 0:
        parser.error('The recording duration must be positive.')
    with source.open('rb') as stream:
        checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
    if args.reference:
        baseline = json.loads(args.reference.read_text())
        if (baseline.get('input_sha256') != checksum or baseline.get('mode') != args.mode
                or baseline.get('piano_speed', 'quality') != args.piano_speed
                or baseline.get('backend_requested') != 'cpu' or not baseline.get('runs') or baseline.get('error')):
            parser.error('Reference must be a successful CPU run of the same mode, speed and recording.')
    report = {'mode': args.mode, 'backend_requested': args.backend, 'ort': ort.__version__,
              'macos': platform.mac_ver()[0], 'chip': command('sysctl', '-n', 'machdep.cpu.brand_string'),
              'physical_memory_bytes': int(command('sysctl', '-n', 'hw.memsize')),
              'input_sha256': checksum, 'audio_seconds': duration,
              'notes': ['RSS is process-lifetime high-water, not a separate peak for each run.',
                        'No musical quality or superiority is inferred from these timings.'], 'runs': []}
    if args.mode == 'piano':
        report['piano_speed'] = args.piano_speed
    if args.backend == 'coreml':
        report['notes'].extend(['CoreML profile events prove delegation, not physical GPU utilization.',
                                'Cold/warm refers to this fresh private compilation cache.'])
    if args.backend == 'mlx':
        from importlib.metadata import version
        report['mlx_version'] = version('mlx')
        report['notes'].extend(['MLX peak allocation is process-lifetime high-water, not per-chunk memory.',
                                'MLX requires fused Metal attention and has no CPU fallback.'])
    try:
        for index in range(args.runs):
            implementation = MlxPianoSeparator if args.backend == 'mlx' else NativePianoSeparator
            engine = (implementation if args.mode == 'piano' else PianoSeparator)(args.models)
            if args.mode == 'piano':
                engine.piano_speed = args.piano_speed
            if args.mode == 'piano' and args.backend != 'mlx':
                engine.runtime = StemRuntime(backend=args.backend, cache=args.output/'coreml-cache',
                                             profile=args.output/'profiles'/str(index))
            before = command('sysctl', 'vm.swapusage')
            start = time.monotonic()
            paths = engine.separate(source, args.output/('run-' + str(index)), cancel_event=event,
                                    progress=lambda f, m: print(json.dumps({'run': index, 'progress': f, 'message': m}), flush=True))
            elapsed = time.monotonic() - start
            records = engine.runtime.records
            coverage = provider_summary(records)
            cache_state = (('fresh' if index == 0 else 'reused') if args.backend == 'coreml'
                           else ('first' if index == 0 else 'repeat'))
            run = {'run': index, 'cache_state': cache_state,
                   'file_to_wav_seconds': elapsed, 'time_over_audio_duration': elapsed/duration,
                   'process_lifetime_high_water_rss_bytes': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   'swap_before': before, 'swap_after': command('sysctl', 'vm.swapusage'),
                   'provider_events': coverage, 'graphs': records,
                   'onnx_sessions_created': len(records),
                   'onnx_session_reuses': sum(record.get('session_reuses', 0) for record in records),
                   'outputs': {name: path.stat().st_size for name, path in paths.items()}}
            if args.backend == 'mlx':
                run['mlx_execution'] = engine.mlx_records
                run['inference_windows'] = len(engine.mlx_records)
                run['silent_windows'] = engine.silent_chunks
            report['runs'].append(run)
            if args.reference:
                comparison = {name: compare_wavs(args.reference.parent/'run-0'/(name+'.wav'), path)
                              for name, path in paths.items()}
                run['cpu_output_comparison'] = comparison
                if any((m['normalized_rms_error'] > .01 and m['rms_error'] > 1e-5)
                       or m['max_abs_error'] > .01 for m in comparison.values()):
                    raise ValueError('Candidate output exceeded the CPU comparison tolerance; inspect the retained report.')
            if args.backend == 'coreml' and not coverage.get('CoreMLExecutionProvider', {}).get('node_events'):
                raise ValueError('No model nodes were recorded under CoreMLExecutionProvider.')
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        (args.output/'benchmark.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({'report': str(args.output/'benchmark.json'), 'runs': len(report['runs'])}), flush=True)


if __name__ == '__main__':
    main()
