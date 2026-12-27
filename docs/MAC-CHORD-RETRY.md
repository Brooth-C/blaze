# Mac chord recognition and rhythm retries

## What changed in Practice

On Apple Silicon, Blaze now runs baseline recognition alongside harmony
extraction and the five chord models. These paths read the same locally decoded
audio. They meet at the chord decoder, which still uses the original context
windows, model weights, summation order, vocabulary and precision. CPU-only
and profiling runs keep their sequential schedule.

If you stop rhythm after the full chord guide appears, choose **Finish rhythm**
to reuse the predictions. Rhythm starts again and the original decoder refines
the guide with the beat map. The already visible guide stays available during
this work. This is separate from the earlier, approximate major/minor preview.

Blaze keeps one interrupted job in memory for recordings up to ten minutes,
with a 16 MiB limit on prediction arrays. It retains the guide and arrays
without keeping audio or live model sessions in the checkpoint. On retry,
Blaze verifies the file contents and model identity before reusing anything.
A different analysis, clearing the cache, completion or closing Blaze can
discard the checkpoint. A partial result never becomes a completed saved
analysis. Reopening a fully analyzed song still uses the existing disk cache.

## How many models should run at once?

The [scheduling comparison](https://github.com/Brooth-C/blaze/actions/runs/52047589318)
tested the previous chord build and two alternatives on one macOS 26 runner.
Each row has its own model cache. The warm runs reused compiled models but had
to recognize all 150 seconds again. Memory is the largest process resident set
observed before rhythm inference, rounded to MiB.

| Schedule | First guide | Two warm guide times | Warm median | Peak memory |
| --- | ---: | ---: | ---: | ---: |
| Previous test build, baseline first | 13.215 s | 8.496 / 12.562 s | 10.529 s | 1,248 MiB |
| Overlap baseline, two models at a time | 10.355 s | 8.657 / 8.220 s | 8.439 s | 1,318 MiB |
| Overlap baseline, all five at once | 11.086 s | 7.766 / 10.948 s | 9.357 s | 2,783 MiB |

The selected schedule reduced the median by 20% against the previous build.
It also used about 1.43 GiB less peak process memory than running all five
together. The fastest individual run came from the five-model version, but
the paired schedule had a lower median and much less memory pressure.
All nine chord timelines matched. GPU utilization was not measured.

## Comparison with the public release

The [release comparison](https://github.com/Brooth-C/blaze/actions/runs/52048433687)
tested code from `b53a8fe` against 0.19.13 on one hosted Apple Silicon Mac
running macOS 26. Each trial generated a new application data directory and
used the same synthetic 150-second stereo WAV. The worker read and hashed the
file, verified the production models and published its full chord guide. The
harness stopped rhythm at that point, requested analysis again and allowed
rhythm to finish. It explicitly failed the new build if that retry called
either chord predictor or extracted harmony features again.

The first guide includes file handling and inference. The retry column measures
how long the worker takes to republish the full guide after stopping rhythm.
It does not measure screen refresh, the waveform preview or recognition of
new audio. The last column includes the remaining rhythm work and final save.
The order was release, new, new, release, release, new.

| Version and model cache | First full guide | Guide on retry | Retry through rhythm completion |
| --- | ---: | ---: | ---: |
| 0.19.13, cold | 16.950 s | 15.322 s | 27.3770 s |
| New, cold | 10.568 s | 0.063 s | 12.1589 s |
| 0.19.13, warm 1 | 14.531 s | 13.678 s | 24.9864 s |
| New, warm 1 | 9.365 s | 0.072 s | 12.1842 s |
| 0.19.13, warm 2 | 14.931 s | 14.996 s | 27.6244 s |
| New, warm 2 | 9.201 s | 0.071 s | 12.7256 s |
| **0.19.13, warm median** | **14.731 s** | **14.337 s** | **26.3054 s** |
| **New, warm median** | **9.283 s** | **0.0715 s** | **12.4549 s** |

The warm median wait fell 37% for a new analysis and 53% to finish a retry
including rhythm. The worker republished verified chords on retry about 200×
faster. The 100× target applies only to that reuse case. Rhythm itself still
took 11.5–12.1 seconds in the new runs.

The chord labels and boundaries, key, beat maps, rhythm and other metadata
matched for every guide and every final result across all six trials after
excluding elapsed time and checking numerical scores separately. The largest
absolute score difference observed was below 0.000005. The new job reproduced
its own initial guide exactly on every retry, including scores, after removing
elapsed time. Its highest measured process memory was 1,271 MiB, compared
with 1,292 MiB for the release.

The [test package](https://github.com/Brooth-C/blaze/actions/runs/52048440959)
is based on version 0.19.13 and identifies itself as that version. The app
package and performance tests used the same source changes. These benchmarks
used the production worker with the generated fixture from
`tools/create_chord_benchmark_fixture.py`. They measure a small sample on
hosted hardware. They do not establish the same timing on an 8 GB M3, on
a dense live recording or while another model is separating piano.

## How to approach 100× on unseen audio

For the public release's 14.731-second warm median, 100× means **147 ms** for
a full 150-second recording. The new code still needs about **63×** more
throughput to get there. Two measurements explain why simply assigning
more work to the GPU falls short.

* The [earlier stage profile](MAC-CHORD-LATENCY.md) measured 3.51 seconds
  outside the five-model stage in the release. Even that portion by itself
  exceeded the target. This build overlaps the baseline work with the
  ensemble, so those stage times can no longer be added together.
* On the current runner, input preparation and model checks alone took
  about 58 ms in the new warm trials. That leaves about 89 ms for decoding
  audio, extracting features, evaluating the models and finding transitions.
  The measured recognition work took about 9.2 seconds. Running all five
  models simultaneously increased memory use and the median wait.

For the next experiment, pipeline decoding and feature extraction and
benchmark their combined cost. Test a smaller single model trained to match
the five-model ensemble on licensed, labeled recordings. Compare chord
accuracy weighted by duration, transition timing, inversions, extensions,
silence and peak memory against the current decoder before enabling it.
Streaming a short window around playback can reduce the wait for the next
playable section. Measure that separately from finishing an entire song.

## Reproducing the checks

The [benchmark script](https://github.com/Brooth-C/blaze/blob/9df0c51baac0cddd092ac805f20544bc0146d8c5/bench_chords.py)
and [job configuration](https://github.com/Brooth-C/blaze/blob/9df0c51baac0cddd092ac805f20544bc0146d8c5/.github/workflows/chord-check.yml)
give the exact sequence. Use macOS 26 on Apple Silicon with the pinned model
bundle, native decoder, Python 3.12.10, NumPy 1.26.4 and ONNX Runtime 1.31.0.
Wait for the 'chords' stage before stopping rhythm. Repeat without clearing
the app's memory between attempts. Inspect the worker's `firstChordsSeconds`
for each trial and `resumed_chords` in the retry timing log. For invalidation,
change a byte in the input or change the model bundle and confirm a fresh
recognition job runs. Each independent trial must use new app data.
