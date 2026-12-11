"""Time the released and current Beat This input paths on identical model features."""
import importlib.util
import json
import platform
import statistics
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from music_studio import rhythm
from music_studio.stem_runtime import StemRuntime
from tools.create_chord_benchmark_fixture import create

def main():
    out = Path('build/chord-pipeline')
    models = out / 'models'
    old = out / 'released_rhythm.py'
    old.write_bytes(subprocess.check_output(['git', 'show', 'd0134508371e0957ad09d47325e75e1e9c15881d:music_studio/rhythm.py']))
    spec = importlib.util.spec_from_file_location('music_studio.released_rhythm', old)
    released = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(released)
    source = out / 'rhythm-fixture.wav'
    create(source, 150)
    with wave.open(str(source)) as audio:
        # Deterministic mono input for both frontend implementations.
        pcm = np.frombuffer(audio.readframes(audio.getnframes()), '<i2').reshape(-1, 2)[::2].mean(axis=1).astype(np.float32) / 32768
    paths = {'released-coreml': (released, 'coreml'), 'candidate-coreml': (rhythm, 'coreml'), 'candidate-cpu': (rhythm, 'cpu')}
    reference_features = None
    timings = {name: [] for name in paths}
    reference = None
    first_logits = None
    for repeat in range(4):
        names = list(paths)
        # Rotate first position; reverse on alternating passes to limit order effects.
        order = names[repeat % 3:] + names[:repeat % 3]
        if repeat % 2:
            order.reverse()
        for name in order:
            module, backend = paths[name]
            detector = module.RhythmDetector(models)
            detector.runtime = StemRuntime(backend=backend,cache=out/'coreml-cache')
            start = time.perf_counter()
            for offset in range(0, pcm.size, 110592):
                detector.audio.feed(pcm[offset:offset+110592])
            mel = detector.audio.finish()
            frontend_seconds = time.perf_counter() - start
            if reference_features is None:
                reference_features = mel.copy()
            np.testing.assert_array_equal(mel, reference_features)
            detector.audio.finish = lambda: mel
            predict = detector._predict
            logits = []
            def collect(chunk):
                output = predict(chunk)
                logits.extend(x.copy() for x in output)
                return output
            detector._predict = collect
            try:
                start = time.perf_counter()
                result = detector.finish(150)
                elapsed = time.perf_counter() - start
            finally:
                detector.close()
            setup = sum(x['session_creation_seconds'] for x in detector.runtime.records)
            if reference is None:
                reference = result
                first_logits = logits
            assert len(logits)==len(first_logits)
            row = {'variant':name,'repeat':repeat,'mel_s':frontend_seconds,'total_s':elapsed,
                   'session_s':setup,'other_s':elapsed-setup,'same_result':result==reference,
                   'max_logit_error':max(float(np.max(np.abs(x-y))) for x,y in zip(logits,first_logits))}
            timings[name].append(row)
            print('RHYTHM_ROW '+json.dumps(row),flush=True)
    summary = {name:{k:statistics.median(r[k] for r in rows[1:]) for k in ('total_s','session_s','other_s')} |
               {'all_results_equal':all(r['same_result'] for r in rows)} for name,rows in timings.items()}
    print('RHYTHM_SUMMARY '+json.dumps(summary),flush=True)
    (out/'rhythm-timings.json').write_text(json.dumps({'os':platform.mac_ver()[0],'rows':timings,'summary':summary},indent=2))

if __name__=='__main__':
    main()
