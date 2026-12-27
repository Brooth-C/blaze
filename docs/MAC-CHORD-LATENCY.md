# Blaze chord finder speed report

See the [updated full guide and rhythm retry measurements](MAC-CHORD-RETRY.md) for the latest test build.

## What a player sees

On the Mac Practice screen, **Analyse chords** can now show a major or minor
chord immediately if the waveform is ready. The cards say **Preview · Checking
chords…** while the full model runs. When its guide arrives, it replaces the
estimates. Beat and meter analysis then refines the timing during playback.

The preview uses the 4 kHz stereo audio already decoded for the waveform.
Blaze looks for three supported pitch classes, a clear lead over the next
candidate and agreement across adjacent quarter-second frames. A weak or
ambiguous passage can leave the current card empty. Extensions, inversions,
fast changes, unusual tuning and dense arrangements can give a different
answer from the full model. The preview is display-only. It never supplies
corrections, exports, saved sessions, or the final model inputs.

For recordings longer than ten minutes, Blaze skips the extra preview work
during waveform loading. The existing recognition path remains available.
Previously completed or corrected guides take precedence over estimates.

## What was measured

The browser comparison ran Chromium against the authenticated local Practice
server on Linux using the production models on CPU. Each run used a fresh
app data directory and the same 150-second stereo fixture from
`tools/create_chord_benchmark_fixture.py`. The sequence was original, new,
new, original. The original code used the 0.19.13 chord and Practice paths.
The test clicked Analyse after waveform readiness, checked the first animation
frame displaying the expected opening C chord, waited for the advanced guide
and then waited for rhythm completion.

| Measurement | Original runs | New runs |
| --- | ---: | ---: |
| Page start to waveform ready | 6.15 / 2.60 s | 1.96 / 1.19 s |
| Click to first C on screen | 28.65 / 26.55 s | 13.5 / 27.0 ms |
| Click to full ensemble guide | 28.67 / 26.59 s | 22.43 / 20.66 s |
| Click to rhythm-aware completion | 60.86 / 50.36 s | 42.96 / 40.48 s |

The first visible chord beat the 100× target on this fixture **after waveform
loading**. That comparison includes a change in what appears first. The new
card contains a precomputed estimate, whereas the old card waited for the
ensemble. The first-frame measurement excludes display hardware latency.
Starting at page load, the estimate took about 1.22–1.97 seconds. All four
completed result payloads matched a reference run after removing elapsed
time. The small sample and variable CPU load limit conclusions about total
time. These runs do not measure the Mac GPU.

The preview matched the fixture generator at the center of 584 sounding
quarter-second intervals and left all 16 silent intervals blank. A regression
test covers separated notes and the exact boundaries of an internal rest.
This fixture uses sustained, in-tune triads. It cannot predict accuracy on
real piano recordings, and the full model can disagree with the preview.

In an earlier browser trial before the rest-boundary fix, time to a visible
estimate was 14.6–15.9 ms and time to the original first card was 14.49–31.77 s.
In that trial the full guide took 17.01–18.40 s with the change. CPU inference
still runs one model at a time. The server timings vary with system load.

## Full recognition on Apple Silicon

The [macOS 26 comparison](https://github.com/Brooth-C/blaze/actions/runs/52009698360)
used a hosted Apple Silicon runner. Each sample started a new process and
app data directory. A first run per version populated separate Core ML caches.
The two later samples for each version reused compiled models and had to
recognize the whole recording again. No saved analysis was reused.
The order was original, new, new, original, original, new. The worker timer
excludes waveform generation and browser rendering.

| Measurement | 0.19.13 | New build | Time saved |
| --- | ---: | ---: | ---: |
| First full guide with fresh model cache | 17.03 s | 14.50 s | 15% |
| Full guide with warm model cache, median | 16.56 s | 12.56 s | 24% |
| Five-model stage alone, warm median | 13.05 s | 8.71 s | 33% |
| Chords and rhythm with fresh model cache | 30.44 s | 26.66 s | 12% |
| Chords and rhythm, warm median | 30.82 s | 25.53 s | 17% |

| Individual warm samples | 0.19.13 | New build |
| --- | ---: | ---: |
| Full guide | 16.216 / 16.898 s | 11.750 / 13.361 s |
| Chords and rhythm | 30.021 / 31.622 s | 24.163 / 26.894 s |
| Waveform preparation | 386 / 389 ms | 457 / 408 ms |

The estimate moves work to waveform preparation. Warm preparation took
about 45 ms longer on average on this runner. Maximum observed process
resident memory across the three runs for each version rose from 1,249 to
1,279 MiB. These readings exclude any separate system services. The small
sample does not predict timing or memory pressure on an 8 GB M3 while
piano separation is running.

Blaze runs two independent Core ML chord models at a time, releases them,
and keeps the original order when summing their results. All five models,
their input windows, precision, chord vocabulary and decoder are unchanged.
This uses the existing CPU and GPU provider policy. GPU occupancy was not
measured. Profiling runs and CPU-only runs retain serial execution.

Both the first full guide sent to Practice and the final rhythm-aware
result matched across six runs for chord names, start and end times, tempo,
beat maps, score availability and other metadata after excluding elapsed
time. Scores themselves varied. The largest absolute difference against
the first reference was approximately 0.00000526, within the 0.00001 check.
Unmodified 0.19.13 also varied by up to 0.00000137. This is evidence from
one synthetic fixture, not a guarantee of identical results on every song.

## What it would take to reach 100× for a full guide

The warm target is **166 ms** for the entire 150-second recording.
In the original 16.56 seconds, the five-model stage used 13.05 seconds.
Even if that step took zero time, keeping the rest unchanged would leave
**3.51 seconds**, more than 21 times the budget. That includes 2.15 seconds
of baseline recognition, 1.03 seconds of harmony features, 0.21 seconds
of decoding and about 0.12 seconds of preparation and other work. The
maximum improvement from accelerating that one stage alone is about 4.7×.
Rhythm already runs after the guide, so removing it would save no time
before the first full guide.

1. **Reopened songs.** Keep reusing the saved guide when audio identity,
   analysis settings and model versions match. Measure cache hits separately.
2. **First play.** Compute features while decoding the recording, then
   prioritize the current playback window. Replace each provisional window
   only after the model has enough surrounding audio. Compare boundary
   transitions against whole-song decoding to catch timing jumps.
3. **New songs at full quality.** Benchmark a single smaller model trained
   to reproduce the ensemble, alongside a faster baseline and feature
   extractor. Preserve the existing model as the reference. Test on labeled,
   held-out piano and mixed recordings, including bass inversions, extensions,
   rapid changes and rests. Compare duration-weighted label accuracy and
   transition timing, plus cold and warm latency and peak memory on an 8 GB
   M3. A smaller model still needs this validation before it can replace
   the full guide.

## Running the comparison again

The [Mac job](https://github.com/Brooth-C/blaze/actions/runs/52009698360)
and its [measurement script](https://github.com/Brooth-C/blaze/blob/eb42b2363e79e0452029f88a598491c4e4975c44/bench_chords.py)
record the model setup, interleaving and output checks. The changes under test
are in `355596b`. The benchmark branch also contains a piano experiment,
which the chord test never invokes. The [Mac test package](https://github.com/Brooth-C/blaze/actions/runs/52009690859)
uses the chord changes on top of 0.19.13 alone.

To measure time to a visible chord, generate the fixture with
`python3 tools/create_chord_benchmark_fixture.py --output audio.wav`.
Run the local Mac Practice server with that recording and the production
models, using fresh app data for every trial. Wait for
`BlazeMacStudio.snapshot().waveformReady`, click `#practice-analyze`, and
poll on animation frames for the first C in `#practice-current-chord strong`.
Record the simultaneous text in `#practice-chord-help`. Then watch
`BlazeMacStudio.snapshot().guideReady` and the end of
`BlazeMacStudio.viewState().analysisBusy`. Check the worker completed
successfully. Keep the page-load time separate and never count a Preview
card as a finished guide.

For regression coverage, run `tests/Blaze-Mac-Waveform-Tests.py` and
`tests/Blaze-Analysis-Lazy-Tests.py` with Python, plus
`tests/Blaze-Mac-Chords-First-UI-Tests.cjs` with Node and Playwright.
These check all 24 triads, silence, ambiguous tones, cancellation,
model summation order, selection changes and the switch to verified chords.
