# Native piano isolation and bounded Mac runtime

The standalone **Isolate piano** action now uses Mega53's original acoustic-piano
head (index33) instead of the Spleeter estimate. It retains the full modeled
frequency band and applies the original complex mask, preserving phase. The
second WAV is input minus piano; outputs retain source duration, stereo layout
and relative gain. It does not synthesize an instrument or merge digital piano,
keys and synth estimates into the piano track.

This is a candidate implementation for the M3/8 GB quality complaint. It has
not been auditioned against the user's original/output pair. No cleaner-sound,
faster-than-Spleeter or M3/8 GB performance claim is established by conversion
tests. Five-/nine-stem model selections remain unchanged pending that evaluation.

## Model and packaging

Original checkpoint and permission are pinned by `instrument_assets.py`:
`mvsep_mega_model_bs_roformer_53_stems_v1.ckpt`, SHA256
`c62820893bbf86d4e734f966bd142d9157cfc8bb8e79e9d8f9ea553f3ff3519f`.
The [creator's exact-weight MIT grant](https://github.com/ZFTurbo/Music-Source-Separation-Training/issues/245#issuecomment-5834608838)
permits conversion and commercial redistribution. Retain its notices and the
training-data limitation. No noncommercial or unverified six-stem weights are
added.

Only the new independent head is added to the bundle: **49,684,302 bytes**,
SHA256 `13a02c35968a6d8cd56ea4384f706b976cfa3d952b5e48ef3d502e6061ae1697`.
It shares the existing pinned front end and twelve transformer blocks. The
app does not load all 53 heads or include the 1.37 GB training checkpoint.
Fourteen graph stages execute sequentially, releasing their sessions rather
than retaining all runtime arenas on the ONNX CPU path. **Best quality** keeps
the existing 20-second windows with 50% overlap. The existing bounded streaming/cancellation/output cleanup and
background-job ownership contracts remain in use.

**Fast** keeps the same FP32 model and 20-second input size. It places the
fewest windows that cover the recording with at least two seconds of overlap.
The first and last windows share any extra padding. A 150-second recording
uses nine windows in Fast and sixteen in Best quality. Completely silent
windows can skip inference on Metal in either mode. These counts describe the
work scheduled, so the percentage difference does not predict elapsed time.
Changing the context around an audio sample can change the estimate, especially
at joins. Both WAVs keep the original duration and add back to the input
within floating-point rounding.

The MLX/Metal execution path is the default for piano isolation on Apple
Silicon. It uses the same full FP32 Mega53 piano head and shared trunk. Its
strict safetensors export contains **154,847,584 bytes** and is pinned to SHA256
`ab79a7c00899949975e7090abb16b6702c32f0bcc22df6fd459004e125bf4160`.
Fused Metal attention is required. Four optional Metal kernels reduce the
number of passes over GPU memory. They normalize the attention input and
final output, rotate queries and keys, combine the residual addition with
feed-forward normalization, and apply the stereo mask while checking its
coefficients and clearing DC. At model load, Blaze checks each kernel
independently against the original GPU operations byte for byte on small
probes. The residual check covers both the skip connection and the normalized
output. A compilation error or mismatch keeps the original MLX GPU operations
for that step.

MLX 0.32.3 uses a gather for single-integer indexing. The attention inputs
now use slice views. On an 8 GB Mac, four batches per axis across twelve
blocks previously required 288 separate gathers per 20-second window.
The 62-band pass reads values directly from the projection. For the
1,723-frame pass the rotation kernel also packs the unmodified values
into a third contiguous plane. Blaze checks that plane separately at load.
If the check fails, MLX packs the values separately and the verified
query and key rotation stays available.

These changes eliminate around 13.1 GB of logical copy output per window
after accounting for the third plane. This counts 12 blocks × 5 fewer
copied planes × 62 bands × 1,723 frames × 512 FP32 features. Physical
memory traffic, peak allocation and elapsed time require device measurements.

The Metal path packs the 62 frequency bands into ten groups of up to eight
adjacent bands of the same width. Each band retains its own weights, bias,
normalization and mask gate. The largest group produces a 26.9 MiB FP32
hidden tensor at 1,723 frames. The two widest bands run individually.
The MLX graph uses ten input matrix multiplications and twenty mask-head
multiplications per window, down from 62 and 124 respectively. MLX
`addmm` folds the bias into these projections and into the eight attention
gates. This removes 126 separate bias additions per 20-second window on an
8 GB Mac. The mask head evaluates its sigmoid and multiplication together
in frame order so the bands can be flattened without a separate reorder.
The CPU reference keeps the original arithmetic for comparison.

Blaze submits attention, residual normalization and the feed-forward
calculation together for each independent batch. The final batch includes
the join. A single Metal stream receives the next batch before the host waits
for the preceding one, even when switching axes. At most one batch can wait
behind the active batch. Blaze checks for cancellation before submitting work
and after each wait. The fused normalization kernels group four rows together,
with a separate 32-lane SIMD group for each row, including at the tail.

The 8 GB limit stays at 32,768 tokens. Blaze balances the independent
sequences over four batches per axis. The time pass uses 16, 16, 16 and 14
sequences of 1,723 frames. The frequency pass uses 448, 448, 448 and 379
sequences of 62 bands. Each full frequency batch fills 64-row matrix tiles.
That yields 96 asynchronous transformer submissions per window, down from
192 in 0.19.13. MLX still decides how to split those graphs into Metal commands.
The largest single FP32 query/key/value projection drops from 191.82 MiB
to 162.75 MiB. Use the device benchmark for overall memory and timing.
MLX checks the entire complex mask for finite values, applies it to the original
FP32 spectrum and clears both DC bins on that stream. The raw mask remains
available to model comparison tools.

The CPU decodes the source during model loading. During inference one worker
prepares the next spectrum and a second worker reconstructs and writes the
previous window. This keeps the original double-precision FFT and overlap
arithmetic. Only one window can be waiting for output. Blaze drains both workers
before releasing the source or publishing either WAV.

A whole padded window of bitwise zero samples can bypass inference because
applying any finite mask to a zero spectrum yields silence. Any nonzero sample
in either channel keeps the full inference path. There is no amplitude cutoff.

Blaze allows MLX to reuse up to 512 MiB of free buffers when Metal reports a
recommended working set of at least 4 GiB. It keeps the 256 MiB setting for
smaller or unavailable device reports and the CPU reference. Blaze restores
the previous cache setting when the job ends. The feed-forward subgraph is
compiled with each layer's FP32 parameters supplied
as inputs, allowing MLX to fuse its elementwise work without capturing a layer's
weights. Its original norm clamp and exact-erf GELU are retained. The cache is
cleared when the model closes, including failed/cancelled jobs. This is a cache
limit, not a cap on live tensor allocations or process memory. Set
`BLAZE_PIANO_BACKEND=onnx` before starting the Mac app to use the ONNX CPU
backend instead. This changes execution hardware, not the model's
piano-versus-pad behavior or separation quality. The packaged macOS 26 smoke
test uses bundled MLX when the runner exposes Metal, and the explicit ONNX CPU
override otherwise. For a Metal run, the package test checks the current launch's
`BLAZE_SEPARATION_TIMING` log entry. It requires a completed non-silent
inference, positive inference time and MLX memory use, and `metal_mask` enabled.
The package test requires `band_groups` to equal 10 and either an active
`fused_residual_norm` or an explicit `residual_norm_fallback` reason. The same
entry records `fused_attention_norm`, `fused_rotation`, `packed_time_values`,
and `fused_mask`.
These checks establish execution. Use Instruments Metal System Trace to measure
GPU occupancy and idle intervals. The separate Metal profile also requires an
exposed GPU. An M3/8 GB user-device check is still needed for local speed, memory pressure, and playback/chord
analysis concurrency. Other Mac ONNX model sessions use the GPU-capable Core ML
provider by default, as described below.

`tools/instruments/export_piano.py` verifies the original source revision,
checkpoint, config and head order, strictly loads the selected parameters, and
exports the native head. Its reference is evaluated before export surgery.
`verify_piano.py` checks the reviewed export pin and original-computation parity.
On deterministic latent input, both ORT1.20.1 and ORT1.31.0 produced maximum
absolute error **9.54e-7**, RMS approximately **5.27e-8**, and 99.9th percentile
error **2.98e-7**. This checks head conversion, not musical quality. Shared trunk
conversion uses the same previously pinned graphs.

The shared nineteen-graph instrument export also passed its original-reference
check under ORT1.31: RMS **9.63e-9**, 99.9th percentile **8.20e-8**, maximum
**9.54e-7**. Linux conversion/runtime-check peak RSS was about **2.80 GiB**.
This is not a Mac memory benchmark. Real native-piano inference produced finite
stereo WAVs with exact duration and additive reconstruction. A second export to
a different directory reproduced the pinned piano-head hash. Tests additionally
cover cancellation arriving during session creation, releasing the session and
profile before returning cancellation.
The packaged UI receipt identifies the actual native piano checkpoint/head and
is checked against its pins. Its finite smoke-test budget accounts for both
real nine-stem and new native-piano jobs; it is not a responsiveness benchmark.

The Mac CI workflow builds this artifact in a separate Linux **conversion** job
and downloads it into the model cache before Mac packaging. This is not a
Linux Mac-app build or native Mac validation. No unpublished release URL or
runtime model downloader is used. The stage and bundle builders require the
exact head manifest, size and checksum; a missing model fails explicitly rather
than silently running the old estimate. The app bundles license notices beside
the model. Mac application build/validation remains on macOS26 arm64. Existing
macOS15/Intel installer checks are retained; other platforms are unchanged.

For a local build, use the pinned CPU conversion dependencies listed in the CI
job, then:

```sh
python tools/instruments/export_piano.py --msst <pinned-msst-checkout> \
  --checkpoint <verified-mega53.ckpt> --output build/native-piano
python tools/instruments/verify_piano.py --assets build/native-piano
mkdir -p build/mac-assets/stem-models/native-piano
cp build/native-piano/head-piano.onnx build/mac-assets/stem-models/native-piano/
python tools/stage_macos_studio.py --work build/mac-assets --arch arm64
```

The complete Mac stager still supplies the existing chord, stem, decoder and
downloader dependencies. This does not replace the existing packaging workflow.

## GPU routing for the other models

On Apple Silicon, Blaze defaults to ONNX Runtime's Core ML provider with
`CPUAndGPU` for neural chord recognition, structured chord models, SCNet,
Spleeter, RoFormer and instrument models. Chord preprocessing and background
rhythm analysis use CPU by default. Advanced settings offers Core ML for
rhythm analysis. [Mac chord measurements](MAC-CHORD-PERFORMANCE.md) explain
the split. Piano isolation uses MLX/Metal. `BLAZE_STEM_BACKEND=cpu`
opts ONNX stem models into CPU inference. On other platforms, CPU
remains the default. The Mac workflow pins ORT 1.31.0 and fails on Apple Silicon
if the Core ML provider is missing instead of silently selecting CPU.

Core ML exposes `CPUAndGPU`, not a GPU-only compute unit. Supported graph
partitions can use GPU, while unsupported operators and audio decoding,
spectral transforms, and other surrounding DSP may run on CPU. The runtime sets
one CPU inference thread and disables whole-session retry, but Core ML still
chooses placement inside its compiled model. A registered provider is not proof
that a particular operator ran on the GPU. See the [ONNX Runtime Core ML
provider documentation](https://onnxruntime.ai/docs/execution-providers/CoreML-ExecutionProvider.html)
and [Apple's compute-unit reference](https://developer.apple.com/documentation/coreml/mlcomputeunits).

The ONNX Runtime Core ML path uses MLProgram, dynamic-shape support, CPUAndGPU
and eligible subgraph delegation. Loop control and unsupported operations may
remain on CPU. Compiled disk caches are isolated by model bytes, ORT version and
runtime settings. Verified ONNX bytes are passed in memory; model paths cannot
redirect external ONNX data. Large sessions are released after each graph.
RoFormer, instrument and Spleeter Core ML paths reuse at most two small verified
sessions within one separation job, admitting at most 32 MiB of serialized
weights. This does not bound Core ML's private buffers or total process RSS.
Admissions are sticky rather than LRU so cyclic graph execution cannot evict
the same useful sessions on every chunk. Completion, inference errors and
cancellation close retained sessions and their profiles. CPU session policy is
unchanged. Retained sessions use their checksum-verified immutable graphs;
the next job verifies each file again. Cache
directories live under `~/Library/Caches/Blaze/StemCoreML`; they are
rebuildable. The cache does not retain fourteen resident sessions or unbounded
GPU tensor arenas. Core ML
compilation cannot be interrupted by ORT's inference RunOptions, so a cold
cache may delay cancellation; inference itself uses the existing interruptible
runner.

The completed macOS26 hosted-runner comparison used a one-second synthetic
tone, which the pipeline pads to its fixed 20-second context. The virtual M1
runner had 7 GiB RAM. CPU execution took **144.8 seconds**, with a 3.16 GB
process high-water mark. CoreML took **550.5 seconds** on a fresh cache and
**879.9 seconds** on the second run; its process high-water mark was 5.92 GB
and it used swap. The compute-plan records assigned the inspected operations
to CPU. Core ML is now the ONNX default on Apple Silicon at the user's request,
but this virtual-runner result is a serious limitation: it was slower than CPU
and did not demonstrate GPU delegation. It is not a measurement of a physical
M3. Validate placement, speed and memory pressure on the M3 before claiming
the broader default improves performance. The separate MLX profile records its
Metal availability first and skips GPU claims if the hosted runner cannot
provide Metal.

The strict MLX evaluator was also compared with the original Torch graph on
CPU for normal, near-silent and silent spectra. Across the three cases, RMS
mask error ranged from **4.28e-9 to 1.38e-8**, and maximum absolute error was
below **3.28e-7**. That validates the FP32 parameter conversion and math; it
does not establish GPU speed or the quality of a musical separation. An M3
recording is still needed for actual speed and memory evidence.

## Measure on the user's Mac

Use the same authorized recording and staged model directory for all runs on
**M3 / 8 GB / macOS26**. The benchmark command rejects other platforms/OS
versions. Each output directory must be new; it includes WAVs and a report.

```sh
python tools/benchmark_macos_stems.py --source <recording> --models <stem_models> \
  --output build/piano-legacy --mode piano-legacy --backend cpu
python tools/benchmark_macos_stems.py --source <recording> --models <stem_models> \
  --output build/piano-native-cpu --mode piano --backend cpu
python tools/benchmark_macos_stems.py --source <recording> --models <stem_models> \
  --output build/piano-native-coreml --mode piano --backend coreml \
  --reference build/piano-native-cpu/benchmark.json
python tools/benchmark_macos_stems.py --source <recording> --models <stem_models> \
  --output build/piano-native-mlx --mode piano --backend mlx \
  --reference build/piano-native-cpu/benchmark.json
python tools/benchmark_macos_stems.py --source <recording> --models <stem_models> \
  --output build/piano-fast-mlx --mode piano --backend mlx --piano-speed fast
```

Compare the two MLX runs on the same file for time and memory. A numerical
CPU reference must use the same speed setting as the run it checks.

Reports include chip/OS/RAM, source hash, audio duration, complete decode-to-WAV
time, time/audio ratio, cumulative process high-water RSS and swap snapshots.
Core ML reports also include per-graph session creation records. Initial Core
ML compilation uses a new private cache; the next run reuses it. RSS is
process-lifetime high-water, not an isolated peak for each run. Compare
whole-app memory pressure and playback/chord-analysis behavior on the M3.

For a strict comparison against Blaze 0.19.13, run the following from a
checkout containing its release commit on macOS 26 with Metal. Point
`STEM_MODELS` to the directory containing the staged MLX piano weights.

```sh
mkdir -p build/piano-comparison
git show 83e952e05592c95089b98db1ba5ad3003a70bf93:music_studio/mlx_piano_model.py > build/piano-comparison/released.py
python tools/benchmark_macos_piano.py --assets "$STEM_MODELS/mlx-piano" \
  --baseline-model build/piano-comparison/released.py --batch-tokens 32768 \
  --output build/piano-comparison/strict.json
```

The benchmark verifies the evaluator and weights by SHA-256. It compares
every FP32 mask bit for bit, including warm-ups, then reports median inference
times for two ABBA rounds, peak MLX allocation and swap snapshots. The strict
mode skips the historical microbenchmarks. For a separate diagnostic run, add
`--sample-gpu` to sample the device-wide GPU activity counter twice a second.
Other apps contribute to this counter. Empty readings mean the counter was
unavailable or inference ended before a sample. Sampling can affect timings.

### Apple Silicon test build compared with 0.19.13

The [macOS 26 comparison](https://github.com/Brooth-C/blaze/actions/runs/51071555164)
used a 7 GiB Apple Paravirtual Metal device. Each version used the same
32,768-token limit and original FP32 weights. All 20 predictions matched
bit for bit on a fixed full-length input. Both WAV files also matched byte
for byte on a separate synthetic 14-second stereo clip with two overlapping
windows in Best quality mode.

| Measurement | 0.19.13 | Metal test build |
| --- | ---: | ---: |
| Stereo PCM to both WAVs, one run each | 27.61 s | 26.94 s |
| Warm inference per 20-second window, four timed runs each | 13.80 s median | 14.18 s median |
| Range of those warm runs | 12.30–23.11 s | 13.00–16.82 s |
| Highest active MLX allocation during timed predictions | 2,245 MiB | 2,224 MiB |

The PCM test includes loading, spectral transforms, inference, reconstruction
and writing both WAVs. It starts from decoded audio. The allocation figures
exclude cached free buffers and other process memory. Both versions reported
zero swap. The runner exposed no GPU activity counter. The variability and
mixed timings leave the effect on sustained speed and physical M3 utilization
open. The [packaged app check](https://github.com/Brooth-C/blaze/actions/runs/51065510631)
confirmed two non-silent windows on MLX/Metal with all four fused kernels.

For a model-only comparison against Blaze 0.19.10, use a checkout that
includes its release commit and run the following on macOS 26 with Metal.

```sh
python tools/benchmark_macos_piano.py --assets <stem_models>/mlx-piano \
  --batch-tokens 32768 --output build/piano-comparison/benchmark.json
```

Both versions use the 8 GB batch limit in this comparison. The top-level
`speedup` compares median warm model inference times through the raw mask.
After those trials, `metal_operations` compares the original and fused versions
of attention normalization, residual addition with normalization on both
axes, and stereo mask application separately. The `time_attention` and
`frequency_attention` measurements compare the previous gather path with
the current layout on the same projected inputs. Each includes rotation,
preparing the values and full fused attention. Each measurement identifies
the full batch tested and the batch sizes used across a window.
Each comparison checks byte equality before timing six samples per version
in alternating order. Skipped operations include the reason. Use the
file-to-WAV report above for timings that include loading, decoding and export.

The MLX report also includes the fused-backend allocation high-water mark,
spectral parity against the original CPU output and the exact weight hash.
The user-facing piano quality must be evaluated with the same song and passage
on both backends; numeric parity alone cannot diagnose pad bleed.

ORT profiles aggregate CPU and CoreML node events, including eligible loop-body
events. No CoreML events makes the requested GPU evaluation fail explicitly.
Kernel-event durations are sums and must not be presented as wall time.
CoreML events prove delegation, not actual Metal GPU utilization; native
Instruments and compute-plan evidence are still needed for that assertion.

PR/manual Mac CI profiles the CPU and MLX paths against the same
checksum-pinned assets and decoder used by packaging on macOS26. It verifies
Metal spectral parity, then compares the full-segment WAVs with the CPU run in
bounded blocks. The hosted runner reported an Apple M1 (Virtual), 7 GiB RAM and
an **Apple Paravirtual device**. On its one-second synthetic input, the CPU
run took **85.72 seconds** and MLX took **28.63 seconds**; the fixed 20-second
segment is why the one-second input still takes substantial time. MLX reported
a **3.33 GB Metal allocation high-water mark**, no swap and WAV RMS difference
of **8.30e-7**. This is a virtual-runner measurement, not an M3/8 GB result or a
musical-quality result. The profile records Metal availability and skips GPU
timing when the runner has no Metal device. Artifacts remain available if
parity, initialization or execution fails.

The diagnostic gate allows at most 1% normalized RMS error (or absolute RMS
below 1e-5 for near-silent estimates) and 0.01 maximum absolute sample error.
These are explicit evaluation tolerances, not an audibility guarantee. A
format, duration, finite-sample or tolerance failure retains the report and
fails the profile check rather than reporting successful acceleration.

Listen to volume-matched original/piano/accompaniment for attacks, sustain,
reverb, pad bleed and false piano on recordings without piano. Include acoustic
and electric piano as distinct cases. Numeric conversion tests and hosted
runner timings do not establish musical quality or M3 performance; keep the
CPU override available while collecting that evidence.
