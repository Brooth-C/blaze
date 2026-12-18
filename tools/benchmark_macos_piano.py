"""Compare the released and current piano evaluators on the same Metal device."""
import argparse
import hashlib
import json
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import time

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from music_studio.mlx_piano_assets import WEIGHTS
from music_studio.mlx_piano_model import (
    PianoModel, _batch_width, _normalize_attention, _residual_and_norm, _rotate_projected,
)

BASELINE = '4e4122045a9b42cfeb7a4abbc513094084811d94'  # Stable 0.19.10.


def compare_operations(mx, original, fused):
    """Time complete operations on an idle stream after a bitwise parity check."""
    expected, actual = original(), fused()
    mx.eval(expected, actual)
    def buffers(value):
        return value if isinstance(value, (list, tuple)) else (value,)

    if any(np.asarray(a).tobytes() != np.asarray(b).tobytes()
           for a, b in zip(buffers(expected), buffers(actual), strict=True)):
        raise ValueError('The fused Metal operation changed the FP32 result.')
    del expected, actual
    times = {'original': [], 'fused': []}
    for order in (('original', 'fused'), ('fused', 'original')) * 3:
        for name in order:
            operation = original if name == 'original' else fused
            start = time.perf_counter()
            result = operation()
            mx.eval(result)
            times[name].append((time.perf_counter() - start) * 1000)
            del result
    medians = {key: statistics.median(values) for key, values in times.items()}
    return {'median_ms': medians, 'speedup': medians['original'] / medians['fused']}


def profile_normalization(model, axis, batch, length):
    """Compare both normalizations on the same transposed input as the transformer."""
    mx = model.mx
    prefix = f'layers.0.{axis}.layers.0.'
    label = 'time' if axis == 0 else 'frequency'
    rng = np.random.default_rng(486 + axis)
    x = mx.array(rng.standard_normal((length, batch+1, 256), dtype=np.float32)).swapaxes(0, 1)[1:]
    profile = {}
    if model.attention_norm_kernel is not None:
        key = prefix+'0.norm.gamma'
        profile[label+'_norm'] = compare_operations(
            mx, lambda: model.norm(x, key),
            lambda: _normalize_attention(model.attention_norm_kernel, x, model.weights[key]))
    if model.residual_norm_kernel is not None:
        update = mx.array(rng.standard_normal(x.shape, dtype=np.float32))
        gamma = model.weights[prefix+'1.net.0.gamma']
        normalize = mx.compile(model._normalize)

        def original():
            residual = x + update
            return residual, normalize(residual, gamma)

        profile[label+'_residual_norm'] = compare_operations(
            mx, original, lambda: _residual_and_norm(model.residual_norm_kernel, x, update, gamma))
    return profile


def profile_attention_layout(model, axis, batch, length):
    """Include rotation, value layout and attention so strided reads count in the timing."""
    mx = model.mx
    key = f'layers.0.{axis}.layers.0.0.rotary_embed.freqs'
    rng = np.random.default_rng(739 + axis)
    projection = mx.array(rng.standard_normal((batch, length, 1536), dtype=np.float32))
    mx.eval(projection)

    def original():
        # Reproduce the three integer-index gathers used before view slicing.
        qkv = projection.reshape(batch, length, 3, 8, 64).transpose(2, 0, 3, 1, 4)
        if model.rotary_kernel is None:
            qk = model.rope(qkv[:2], key)
        else:
            qk = _rotate_projected(model.rotary_kernel, projection, *model._rotary_tables(length, key))
        return mx.fast.scaled_dot_product_attention(qk[0], qk[1], qkv[2], scale=.125, force_fused=True)

    def current():
        inputs = model._attention_inputs(projection, key)
        return mx.fast.scaled_dot_product_attention(*inputs, scale=.125, force_fused=True)

    return compare_operations(mx, original, current)


def profile_operations(model, spectrum, reference):
    """Use the two full 8 GB batches and one production stereo window."""
    mx = model.mx
    profile = {}
    with mx.stream(model.stream):
        if model.attention_norm_kernel is None:
            profile['normalization_skipped'] = model.attention_norm_fallback
        if model.residual_norm_kernel is None:
            profile['residual_norm_skipped'] = model.residual_norm_fallback
        for axis, (sequences, context) in enumerate(((62, 1723), (1723, 62))):
            batch = _batch_width(sequences, context, 32768)
            if model.attention_norm_kernel is not None or model.residual_norm_kernel is not None:
                profile.update(profile_normalization(model, axis, batch, context))
            label = 'time' if axis == 0 else 'frequency'
            measurement = profile_attention_layout(model, axis, batch, context)
            measurement['timed_batch_shape'] = [batch, context]
            measurement['window_batch_sizes'] = [min(batch, sequences-i) for i in range(0, sequences, batch)]
            profile[label+'_attention'] = measurement
        if model.mask_kernel is None:
            profile['mask_skipped'] = model.mask_fallback
        else:
            flat = mx.array(spectrum.transpose(0, 2, 1, 3).reshape(1, 1723, 4100))
            mask = mx.array(reference[0].transpose(0, 2, 1, 3).reshape(1, 1723, 4100))
            def fused_mask():
                output, valid = model._fused_mask(model.mask_kernel, flat, mask)
                if not valid:
                    raise ValueError('Fused mask rejected finite model coefficients.')
                return output
            profile['mask'] = compare_operations(mx, lambda: model._reference_mask(flat, mask), fused_mask)
    return profile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--assets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--batch-tokens', type=int, choices=(0,16384,32768,65536),
                        help='Apply the same independent batch limit to both versions (0 for full batching).')
    args = parser.parse_args()
    if (sys.platform != 'darwin' or platform.machine().lower() != 'arm64'
            or platform.mac_ver()[0].split('.')[0] != '26'):
        parser.error('Run the Metal comparison on macOS 26 Apple Silicon.')
    import mlx.core as mx
    if not mx.metal.is_available():
        parser.error('This comparison requires a real Metal execution device.')
    path = args.assets/WEIGHTS['file']
    with path.open('rb') as stream:
        if path.stat().st_size != WEIGHTS['bytes'] or hashlib.file_digest(stream, 'sha256').hexdigest() != WEIGHTS['sha256']:
            raise ValueError('Use the reviewed original FP32 weights.')
    # Execute only this fixed, reviewed release's evaluator, never a supplied ref.
    original = subprocess.check_output(['git', 'show', BASELINE+':music_studio/mlx_piano_model.py'], cwd=ROOT, text=True)
    namespace = {}
    exec(compile(original, '<released-piano-evaluator>', 'exec'), namespace)
    implementations = {'released': namespace['PianoModel'], 'candidate': PianoModel}
    spectrum = np.random.default_rng(5333).normal(0, .02, (1, 2050, 1723, 2)).astype('float32')
    report = {'baseline_commit': BASELINE, 'batch_tokens': args.batch_tokens,
        'chip': subprocess.check_output(
        ['sysctl', '-n', 'machdep.cpu.brand_string'], text=True).strip(),
        'macos': platform.mac_ver()[0], 'device': mx.metal.device_info(),
        'weights_sha256': WEIGHTS['sha256'], 'input_shape': list(spectrum.shape),
        'notes': ['Model inference only, not file-to-WAV time or a musical quality test.',
                  'Every fresh model is warmed before its timed sample; two ABBA rounds; no CPU fallback.',
                  'A virtual Metal device is not evidence of physical M3 performance.'], 'runs': []}
    reference = None
    try:
        order = ('released', 'candidate')+('released', 'candidate', 'candidate', 'released')*2
        for index, name in enumerate(order):
            model = implementations[name](path)
            try:
                if args.batch_tokens is not None:
                    model.batch_tokens = args.batch_tokens
                fused_rotation = getattr(model, 'rotary_kernel', None) is not None
                packed_time_values = getattr(model, 'pack_time_values', False)
                rotary_fallback = getattr(model, 'rotary_fallback', None)
                fused_norm = getattr(model, 'attention_norm_kernel', None) is not None
                fused_residual = getattr(model, 'residual_norm_kernel', None) is not None
                band_groups = len(model.band_groups) if hasattr(model, 'band_groups') else 62
                # Compilation/cache state belongs to this model instance.
                # Warming a discarded instance does not warm the next one.
                warm_start = time.monotonic()
                warm = model.predict(spectrum)
                if not np.isfinite(warm).all():
                    raise ValueError('The GPU warm-up returned invalid samples.')
                del warm
                mx.synchronize(model.stream)
                warm_seconds = time.monotonic()-warm_start
                swap_before = subprocess.check_output(['sysctl','-n','vm.swapusage'],text=True).strip()
                mx.reset_peak_memory()
                start = time.monotonic()
                actual = model.predict(spectrum)
                elapsed = time.monotonic()-start
                peak = mx.get_peak_memory()
                batch_tokens = getattr(model,'batch_tokens',0)
                swap_after = subprocess.check_output(['sysctl','-n','vm.swapusage'],text=True).strip()
            finally:
                model.close()
            if not np.isfinite(actual).all():
                raise ValueError('The model returned non-finite samples.')
            if reference is None:
                reference = np.array(actual,copy=True)
            delta = actual.astype('float64')-reference
            error = {'rms': float(np.sqrt(np.mean(delta*delta))), 'max_abs': float(np.abs(delta).max())}
            run = {'evaluator': name, 'warmup': index < 2, 'seconds': elapsed,
                   'fused_attention_norm': fused_norm, 'fused_residual_norm': fused_residual,
                   'band_groups': band_groups, 'packed_time_values': packed_time_values,
                   'fused_rotation': fused_rotation, 'rotary_fallback': rotary_fallback,
                   'instance_warmup_seconds': warm_seconds, 'sequence_batch_tokens': batch_tokens,
                   'swap_before': swap_before, 'swap_after': swap_after,
                   'peak_mlx_allocated_bytes': peak, 'baseline_mask_error': error}
            report['runs'].append(run)
            print(json.dumps(run), flush=True)
            if error['rms'] >= 1e-5 or error['max_abs'] >= 1e-3:
                raise ValueError('The candidate failed full-context numerical parity.')
            del actual, delta
        report['median_seconds'] = {name: statistics.median(r['seconds'] for r in report['runs']
            if r['evaluator'] == name and not r['warmup']) for name in implementations}
        report['speedup'] = report['median_seconds']['released']/report['median_seconds']['candidate']
        # Keep isolated profiling out of the model trials and the shipping app.
        model = PianoModel(path)
        try:
            report['metal_operations'] = profile_operations(model, spectrum, reference)
        finally:
            model.close()
    except Exception as error:
        report['error'] = str(error)
        raise
    finally:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
