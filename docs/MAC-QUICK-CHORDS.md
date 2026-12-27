# Quick chords in Mac Practice

Choose **Quick chords** on a newly opened song to save a full-length chord
timeline and an estimated key when the tonal evidence supports one. Choose
**Full analysis** for a wider chord vocabulary, bass inversions, tempo, beats
and meter. You can run it after Quick chords. The two modes have separate
cache and correction identities. Edits made in one mode do not automatically
transfer to the other mode.

On the harder 150-second exercise, Quick chords returned a
new full-song guide in 23–88 ms once the waveform was ready. From waveform
loading to the guide, median time was 358–436 ms. The [final comparison](#final-build-with-waveform-loading)
reports both measurements. The 100× target was reached in some scenarios.
The gain depends on the input format, the starting point and the analysis mode.

## New recordings versus the public release

[Ten macOS 26 runs](https://github.com/Brooth-C/blaze/actions/runs/52088992070)
on a hosted Apple Silicon machine used the same 150-second, 44.1 kHz stereo
16-bit WAV. The recording contains sustained major and minor triads, attacks,
noise and four silent gaps. Each trial used a new process and empty application
data. The benchmark invoked the actual Studio worker without opening a
waveform or generating any preview. It measured time from the analysis
request to the first full-song guide in Studio, including input copying,
hashing and decoding. Quick chords also finished writing its result to disk
before publication. The benchmark reloaded that saved result to check it.

| Mode | Individual times in milliseconds | Median |
| --- | --- | ---: |
| 0.19.13, five-model guide before rhythm | 17,918 / 12,075 / 10,828 / 12,459 / 13,299 | 12,459 ms |
| Quick chords | 79 / 59 / 69 / 60 / 83 | 69 ms |

This is **180× faster to a saved chord-only guide on this WAV**. The worker
finished in 59–83 ms. It read and classified this recording from scratch.
The time excludes app launch, choosing the file and the next screen refresh.
Compiled model caches and operating system file caches may persist between
runs. These results do not predict a particular M3's response time.

Every Quick run matched the fixture's chord labels and rests at all 1,200
eighth-second sample points. That measures one simple generated exercise.
It does not establish equal quality on recorded music or equivalent output
to the five-model recognizer.

## Why the speed changed

Blaze no longer needs to run a neural network to get the Quick guide. For
ordinary mono and stereo 16-bit PCM WAVs, it filters and downsamples blocks
directly while retaining samples across block boundaries. It measures
spectral peaks eight times per second, groups them into 12 pitch classes,
scores templates for all 12 roots and suppresses isolated changes. Silence
and uncertain passages have explicit timeline entries. It can identify
major, minor, diminished, suspended second and fourth, dominant seventh,
major seventh and minor seventh chords. This CPU path avoids model startup
and accelerator transfers. Full analysis retains Core ML and all five models.

Quick chords trades rhythmic precision and chord vocabulary for latency.
The 125 ms grid can miss a fast change. Overtones, vocals, strong detuning
and missing chord tones can confuse classification. A suspended second and
a suspended fourth can use the same notes with different roots. Bass evidence
helps choose between them, but an inversion can reverse that choice.

## Harder test with multiple formats

A second [Mac comparison](https://github.com/Brooth-C/blaze/actions/runs/52089806267)
used a separate [synthetic exercise](https://github.com/Brooth-C/blaze/blob/42a1d2d1709725b7f937481b35c976a0cf8239bd/create_stress.py)
with 120 events, all eight supported chord families, detuning up to 24 cents,
overtones, noise, decaying notes and an inversion every third event. This is
a controlled test of the new vocabulary. It favors the small set of templates
used by Quick chords. It is not a real-song quality comparison.

Here the reference is the **optimized five-model test build** from the previous development branch. Both paths started without any prior audio decode or analysis.
Each result is the median of three runs on the same runner, timing the first
complete guide. Full analysis stopped when it published its chords before
rhythm. Quick chords had already saved its guide.

| 150-second input | Full analysis | Quick chords | Speed ratio | Quick exact labels |
| --- | ---: | ---: | ---: | ---: |
| Stereo PCM WAV | 9.433 s | 127 ms | 74× | 1,077 / 1,200 |
| AAC in M4A | 9.460 s | 310 ms | 30× | 1,076 / 1,200 |
| MP3 | 8.467 s | 289 ms | 29× | 1,078 / 1,200 |

The last column compares labels to the exercise at the center of each 125 ms
interval. Exact strings are required. Equivalent note sets with different
root names still count as misses. The model producing these guides differs
from Full analysis. Do not infer that the two modes have identical quality.

An [initial AAC run](https://github.com/Brooth-C/blaze/actions/runs/52089419590)
exposed a zero-length final segment in Full analysis. The AAC decoder emitted
3,307,520 samples at 22,050 Hz. The duration round trip produced
6,460.000000000001 windows, which rounded up to 6,461. Full analysis now counts
windows from integer samples. The AAC reference above includes this fix.

## Reusing the waveform decode

When opening a supported compressed recording, the app can now collect the
mono samples needed for Quick chords from the same FFmpeg process that draws
the waveform. Blaze stores at most one such recording in memory, up to ten
minutes and about 2.65 MB of 16-bit samples, for files up to 64 MiB. This
buffer stays out of the HTTP response. The worker rehashes the file before
using the samples. A missing buffer or changed file falls back to normal
decoding. A saved chord result is a separate, independent cache.

### Final build with waveform loading

In the [final benchmark](https://github.com/Brooth-C/blaze/actions/runs/52090937911)
each trial started with fresh app data. It loaded the same harder exercise
through the waveform service and then requested a new chord guide. No saved
guide was used. The comparison timed Quick chords and Full analysis on one
macOS 26 runner. Each column reports the median of three trials per mode and
format. The combined time is the median of the per-trial sums.

| Format | Full after load | Quick after load | Speed ratio | Waveform + Full | Waveform + Quick | Combined speed ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| PCM WAV | 8.536 s | 88 ms | 97× | 8.852 s | 436 ms | 20× |
| AAC in M4A | 7.822 s | 23 ms | 339× | 8.134 s | 371 ms | 22× |
| MP3 | 8.197 s | 24 ms | 343× | 8.429 s | 358 ms | 24× |

Quick chords still computes its own complete timeline after the request.
The compressed sample buffer saves a second decoder launch and a second
pass through the codec. All six compressed trials checked that reused samples
matched a standalone decode exactly, and would fail if the Quick worker
decoded the recording a second time. All three Quick label counts matched
the earlier test. The direct PCM WAV path does not use this buffer.

Individual Quick times in milliseconds were 81, 88 and 91 for WAV, 23, 20
and 31 for AAC, and 23, 24 and 37 for MP3. In these small samples the median
waveform preparation time was 344 ms for WAV, 352 ms for AAC and 334 ms for
MP3. The corresponding measurements for the reference were 264, 313 and
252 ms. Sharing preparation moves some work earlier. Even the unchanged WAV
loading step varied, so the observed differences include runner variability.

### What still stands between opening a file and a 100× speedup

The combined 100× budget would be around 81–89 ms. Waveform preparation
alone exceeds that budget. Next, measure decoder startup, sample conversion,
peak reduction and preview computation separately. Test an in-process decoder
that feeds peaks and chord features together. Show the first playable section
as it arrives and keep measuring completion for the entire recording.
For the direct WAV path, overlap the file copy and sample reduction while
verifying the same input bytes. Any changes to downsampling must pass the
sample and label checks before replacing the existing path.

A 100× improvement at the full model's accuracy remains unverified. For that
goal, compare a smaller model against the existing ensemble on held-out
recordings with labeled changes, slash chords and complex harmony. Measure
timing errors and duration-weighted chord accuracy as well as speed.

## Verification

The [Mac test package](https://github.com/Brooth-C/blaze/actions/runs/52090926462)
is an Apple Silicon test build with the 0.19.13 version string. The packaged
app check opens a local recording, runs Quick chords, confirms a guide was
saved and then runs the full ensemble with background piano separation.
The source checks cover all 96 supported root-position chord labels, rests,
uncertain audio, partial input blocks, cancellation, cache separation,
corrections and reuse of compressed samples. Browser checks cover guide
replacement, transposition, playback and saved practice.

The [comparison harness](https://github.com/Brooth-C/blaze/blob/65f477ed8e0c5d09aa3e0a8f6ca5fd70b9d3ce6e/bench_chords.py)
and [workflow](https://github.com/Brooth-C/blaze/blob/65f477ed8e0c5d09aa3e0a8f6ca5fd70b9d3ce6e/.github/workflows/chord-check.yml)
record the measurement order, encoder settings and checks. The reported
worker times exclude browser rendering, app startup and user interaction.
These tests used generated audio on hosted hardware. A physical M3 with
8 GB and real mixes still need separate measurements.
