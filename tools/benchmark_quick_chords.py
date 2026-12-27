"""Time Mac Practice Quick chords on a local recording, with and without waveform preparation."""
import argparse
import contextlib
import io
import json
from pathlib import Path
import shutil
from statistics import median
import sys
import tempfile
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.server import Studio
from music_studio.waveform import Waveforms


def trial(source, ffmpeg, prepare):
    with tempfile.TemporaryDirectory() as tmp:
        studio = Studio(tmp, ffmpeg, source)
        studio.presentation = 'mac'
        studio.waveforms = Waveforms(ffmpeg)
        try:
            started = perf_counter()
            if prepare:
                studio.waveforms.get(source)
            ready = perf_counter()
            log = io.StringIO()
            with contextlib.redirect_stdout(log):
                studio.analyze('quick')
                studio.worker.join(300)
                if studio.worker.is_alive():
                    studio.cancel_analysis()
                    raise TimeoutError('Quick chords exceeded five minutes.')
            finished = perf_counter()
            task = studio.state['analysisTask']
            if task['status'] != 'done':
                raise RuntimeError(task.get('error') or 'Quick chords did not complete a fresh analysis.')
            result = studio.state['result']
            keys = ('chords', 'key', 'duration', 'source_sha256', 'analysis_id', 'waveform')
            saved = studio.store.load(result['analysis_id'])
            if not saved or any(saved[k] != result[k] for k in keys):
                raise ValueError('Saved guide differs from the displayed result.')
            timing = {'request_ms': (finished-ready)*1000, 'total_ms': (finished-started)*1000}
            if prepare:
                timing['waveform_ms'] = (ready-started)*1000
                timing['samples_available'] = studio.waveforms.prepared_pcm(result['source_sha256']) is not None
            for line in log.getvalue().splitlines():
                if line.startswith('BLAZE_ANALYSIS_JOB_TIMING '):
                    stages = json.loads(line.split(' ', 1)[1])
                    for stage in ('preparation', 'cache_lookup', 'inference', 'save'):
                        timing[stage+'_ms'] = stages[stage+'_seconds']*1000
            return {k: result[k] for k in keys}, timing
        finally:
            studio.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--ffmpeg', default=shutil.which('ffmpeg') or 'ffmpeg')
    parser.add_argument('--runs', type=int, default=5, help='Number of trials per mode')
    args = parser.parse_args()
    if args.runs < 1:
        parser.error('Specify at least one trial.')
    reference = None
    rows = {'standalone': [], 'with_waveform': []}
    for index in range(args.runs):
        for prepare in ((False, True) if index % 2 == 0 else (True, False)):
            result, timing = trial(args.source.resolve(), args.ffmpeg, prepare)
            if reference is None:
                reference = result
            elif result != reference:
                changed = [key for key in reference if reference[key] != result[key]]
                raise ValueError('Quick results differed in ' + ', '.join(changed))
            rows['with_waveform' if prepare else 'standalone'].append(timing)
    report = {'duration_seconds': reference['duration'], 'events': len(reference['chords'])}
    for name, trials in rows.items():
        medians = {key: round(median(row[key] for row in trials), 3)
                   for key in trials[0] if key.endswith('_ms')}
        report[name] = {'medians': medians, 'trials': trials}
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
