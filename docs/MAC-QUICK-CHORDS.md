# Blaze Mac chord finder performance

Open a song in **Practice** and choose **Quick chords** for a saved guide
and estimated key. Choose **Full analysis** for bass inversions, more chord
types and rhythm. A Quick guide can stay on screen while Full analysis runs.
Edits and cache entries belong to their analysis mode.

## Compared with public Blaze 0.19.13

**Quick chords reached 115.5× the release speed on WAV and 36.2× on MP3**
when timing waveform loading through publication of a whole-song guide. This
compares two different modes. For the same five-model output, the speedups
were **1.50× on WAV and 1.74× on MP3**. Quick chords did not exist in 0.19.13.

| 150-second recording | 0.19.13 Full | Updated Full | Updated Quick | Release to Quick |
| --- | ---: | ---: | ---: | ---: |
| WAV | 16.416 s | 10.942 s | 142 ms | 115.5× |
| AAC in M4A | Failed 3/3 | 9.295 s | 374 ms | No baseline |
| MP3 | 14.371 s | 8.277 s | 397 ms | 36.2× |

The [release comparison](https://github.com/Brooth-C/blaze/actions/runs/52126938837)
used the same synthetic 150-second exercise and one hosted Apple Silicon Mac
running macOS 26. The baseline was tag `macos-v0.19.13` at `83e952e`, and
the new code was `4032fa1`. Each format had three release attempts, three
updated Full trials and five Quick trials, interleaved. Each began in a new
process with empty application data. Operating system and compiled model
caches could persist. The timer covers the waveform service followed by the
worker through its first complete chord guide. Quick had also saved its result.
Full was stopped at publication, before rhythm finished.

All six updated Full timelines on WAV and MP3 matched the corresponding
release labels and boundaries exactly. On AAC, the release rejected a
zero-length final segment in every attempt. The updated frame counter uses
integer sample counts, avoiding a floating-point rounding error at the end.
All eight updated AAC attempts completed. A release speed ratio for this
input would be misleading.

| Recording | Release after load | Updated Quick after load | Updated Quick combined times in ms, sorted |
| --- | ---: | ---: | --- |
| WAV | 16.039 s | 54 ms | 127, 141, 142, 170, 171 |
| AAC in M4A | Failed | 24 ms | 367, 370, 374, 389, 454 |
| MP3 | 13.987 s | 28 ms | 323, 379, 397, 473, 513 |

The 100× MP3 budget was 144 ms. Preparing its waveform alone took a median
367 ms. Even eliminating classification entirely would miss that target with
the steps running in sequence. The next test should stream decoded audio into
the chord finder while building the waveform in parallel, then measure both
the first usable section and the complete guide.

## What this update changed within Quick chords

The [side-by-side test](https://github.com/Brooth-C/blaze/actions/runs/52125874644)
compared the previous Quick build `4dcd3fe` with `4032fa1` on one Apple Silicon
macOS 26 runner. These times include waveform preparation. Each median uses
five fresh Quick trials per version. The Full column uses three trials of
the previous optimized five-model build. This comparison isolates the gain
since Quick chords was introduced.

| 150-second recording | Previous Quick | Updated Quick | Time saved | Previous Full |
| --- | ---: | ---: | ---: | ---: |
| WAV | 373 ms | 100 ms | 73% | 9,757 ms |
| AAC in M4A | 463 ms | 424 ms | 9% | 10,142 ms |
| MP3 | 473 ms | 443 ms | 6% | 9,719 ms |

| Recording | Updated Quick waveform | Quick request after load | Combined times for all five trials, sorted |
| --- | ---: | ---: | --- |
| WAV | 52 ms | 43 ms | 79, 90, 100, 104, 139 ms |
| AAC in M4A | 401 ms | 30 ms | 385, 394, 424, 428, 433 ms |
| MP3 | 408 ms | 35 ms | 427, 430, 443, 446, 468 ms |

The median of the combined times can differ from the sum of the two stage
medians. WAV preparation was consistently faster. The compressed ranges overlap
and the smaller differences need more trials. MP3 request time alone was
essentially unchanged. A [first iteration](https://github.com/Brooth-C/blaze/actions/runs/52124763742)
reduced WAV time from 344 to 104 ms but had slightly worse combined compressed
medians than its control. The second version reuses a fixed filter buffer,
overlaps hash and peak work and uses a shorter resampling filter for drawing
compressed waveforms. Playback and the compressed chord stream use their
original settings.

## What stayed the same

All 15 updated Quick trials matched the previous Quick guide, including every
label, start and end time, duration, key, audio digest, analysis identity and
guide waveform. Each prepared signal also matched a separate decode sample for
sample. Tests cover cache isolation, edits, stale recordings, cancellation,
partial blocks and stereo peaks. A local differential check also compared 180
mono and stereo WAVs from 8 to 96 kHz with the prior Quick decoder.

The [test exercise](https://github.com/Brooth-C/blaze/blob/88ac34789ec508b916cc21ec83882e1057b14d0b/create_stress.py)
contains 120 generated changes, detuning, overtones, inversions and noise.
Quick matched 1,077 of 1,200 sampled labels for WAV, 1,076 for AAC and 1,078
for MP3. The exercise favors its eight supported chord families. These scores
cannot establish equivalent accuracy on real songs. The 125 ms grid can miss
fast changes, and Quick omits advanced harmony, bass inversions and beats.

### Why the times differ

A 150-second stereo WAV at 44.1 kHz contains 6,615,000 stereo frames. The
previous version started FFmpeg to make a 4 kHz display waveform. Quick chords
then copied the file and converted it again. Blaze now works one block at a time,
computing peaks and a SHA-256 digest while filtering the same samples. Each integer converts to floating point once before the
overlapping filters. The guide still uses the same filters, 125 ms analysis
grid and 96 chord labels. The display uses original stereo peaks and makes its
temporary triad preview from the filtered mono signal, so both the drawing
and preliminary preview can change.

The direct path covers mono and stereo 16-bit PCM WAVs from 8 to 96 kHz,
up to 64 MiB and ten minutes, with the first sample within the first 64 KiB.
Other formats keep the media decoder. For eligible compressed sources Blaze
retains the same low-rate audio that the decoder produced for Quick chords.
In both cases it verifies the file again on request. A match avoids a private
file copy and another decode. A mismatch goes through normal analysis. Only
one prepared track is retained. Its samples are excluded from the response
sent to the Practice screen.

### What it would take to achieve the same speed at full quality

The [earlier production trace](https://github.com/Brooth-C/blaze/actions/runs/52048433687)
measured 11.471 s inside the ensemble alone in one 14.918 s release guide.
A 100× target for that run allows 149 ms for **all** stages. That ensemble
alone took about 77 times the entire budget. Rhythm ran for another 12.469 s
after the guide was ready. Removing rhythm would shorten the final job but
would save none of the 14.918 s to that guide.

For the same chord vocabulary, the next experiment is a smaller model trained
to predict the ensemble's output. Compare it with all five models on held-out
recordings, including bass inversions and brief changes, before making it the
default. Check duration-weighted labels and timing errors separately. Running
all five together already [used more than twice the memory](MAC-CHORD-RETRY.md)
and lost to the two-at-a-time schedule on median time. For compressed songs,
measure a streaming in-process decoder against FFmpeg for exact sample counts,
leading silence, pitch and chord boundaries before changing decoders.

### Reproduce the measurements

With the source dependencies installed, run
`python3 tools/benchmark_quick_chords.py path/to/recording.wav --runs 5`.
The tool alternates direct requests and requests after waveform preparation.
It creates new app data every trial, verifies the saved result, and rejects
changes in any chord, time boundary, key, duration, analysis ID, audio digest
or guide waveform. It reports separate medians for the worker, including
verification and saving, and for the total including waveform loading. The
tool reuses one Python process and waits for the worker to exit. The hosted
comparison used a new Python process per trial and timed publication of the
first complete chord timeline. Neither includes app launch, file selection,
network transfers, UI rendering or playback.

The [Quick benchmark code](https://github.com/Brooth-C/blaze/blob/88ac34789ec508b916cc21ec83882e1057b14d0b/bench_chords.py)
and [release comparison workflow](https://github.com/Brooth-C/blaze/blob/4a297c96bedd083e5b2b96caf432c5bb3c71d923/.github/workflows/chord-check.yml)
record the trial order, encoding settings and verification steps.
The [Mac test package](https://github.com/Brooth-C/blaze/actions/runs/52125984594)
uses the 0.19.13 version string.
The [test download](https://github.com/Brooth-C/blaze/actions/runs/52125984594/artifacts/17982354450)
contains the Apple Silicon app ZIP. The inner ZIP has SHA-256
`31ae0e54efc35fb26b928e834feefcabd792c5d8abd4cecb7c0a3d16de4575af`.
Its app test clicks Quick chords, verifies
that the guide was saved and switches to Full analysis with background piano
separation. These measurements come from hosted Apple Silicon hardware.
They do not predict the exact latency of an M3 with 8 GB during separation.

### Earlier results

The [initial Quick report](https://github.com/Brooth-C/blaze/blob/4dcd3fec461228d428120be050ad4b2284f454e2/docs/MAC-QUICK-CHORDS.md)
records the simpler exercise, the AAC tail correction and the first shared
compressed decoder. The [full ensemble report](MAC-CHORD-RETRY.md) covers the
model schedule and repeat analysis after pausing rhythm. Saved results and
rhythm retries were excluded from this comparison.
