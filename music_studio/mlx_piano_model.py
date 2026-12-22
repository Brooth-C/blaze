"""Narrow FP32 Mega53 piano evaluator, using fused Metal attention.

Same parameter names and math as the reviewed MIT MSST architecture. No stock
loader, model discovery, random parameters, shorter context or precision change.
Spectral transforms and streaming remain owned by NativePianoSeparator.
"""
import math
from typing import NamedTuple

import numpy as np

BANDS = (2,)*24 + (4,)*12 + (12,)*8 + (24,)*8 + (48,)*8 + (128, 129)


# One thread per adjacent FP32 pair. Read Q/K directly from the projection
# [batch, time, 3*8*64] and write one contiguous plane per attention input.
# The long time pass also packs V, without rotating it, in this same dispatch.
_ROTATE_QK = """
    uint pair_id = thread_position_in_grid.x;
    uint t = thread_position_in_grid.y;
    uint b = thread_position_in_grid.z;
    uint batch = projection_shape[0];
    uint length = projection_shape[1];
    uint which = pair_id / 256;
    uint head = (pair_id / 32) % 8;
    uint d = (pair_id % 32) * 2;
    uint src = (b * length + t) * 1536 + pair_id * 2;
    uint dst = (((which * batch + b) * 8 + head) * length + t) * 64 + d;
    float a = projection[src];
    float z = projection[src + 1];
    if (which == 2) {
        rotated[dst] = a;
        rotated[dst + 1] = z;
        return;
    }
    float c = cosines[t * 64 + d];
    float s = sines[t * 64 + d];
    rotated[dst] = a * c + (-z) * s;
    rotated[dst + 1] = z * c + a * s;
"""


def _rotate_projected(kernel, projection, cosine, sine, *, pack_values=False):
    batch, length, _ = projection.shape
    planes = 3 if pack_values else 2
    return kernel(inputs=[projection, cosine, sine],
                  grid=(256 * planes, length, batch), threadgroup=(256, 1, 1),
                  output_shapes=[(planes, batch, 8, length, 64)],
                  output_dtypes=[projection.dtype])[0]


# Match MLX 0.32.3's 256-feature FP32 row reduction: 32 lanes, two
# groups of four adjacent values per lane, followed by simd_sum. Keep
# the eight inputs in registers through the scale and gain operations.
_NORM_LOAD = """
    uint lane = thread_position_in_grid.x;
    uint t = thread_position_in_grid.y;
    uint b = thread_position_in_grid.z;
    uint src = b * activations_strides[0] + t * activations_strides[1];
    uint dst = (b * activations_shape[1] + t) * 256;
    float values[8];
    float total = 0.0f;
    for (uint i = 0; i < 8; ++i) {
        uint feature = 4 * lane + (i % 4) + 128 * (i / 4);
        float v = activations[src + feature * activations_strides[2]];
"""
_NORM_SCALE = """
        values[i] = v;
        total += v * v;
    }
    float length = metal::precise::sqrt(metal::simd_sum(total));
    float denom = length < 1e-12f ? 1e-12f : length;
    for (uint i = 0; i < 8; ++i) {
        uint feature = 4 * lane + (i % 4) + 128 * (i / 4);
        normalized[dst + feature] = (values[i] / denom) * 16.0f * gain[feature];
    }
"""


_ATTENTION_NORM = _NORM_LOAD + _NORM_SCALE
# Four independent rows share a threadgroup. The x dimension still fills
# exactly one SIMD group, so simd_sum never crosses a row or changes order.
_NORM_GROUP = (32, 4, 1)
_RESIDUAL_NORM = _NORM_LOAD + """
        uint delta = b * update_strides[0] + t * update_strides[1];
        v += update[delta + feature * update_strides[2]];
        residual[dst + feature] = v;
""" + _NORM_SCALE


def _residual_and_norm(kernel, x, update, gamma):
    batch, length, _ = x.shape
    return kernel(inputs=[x, update, gamma], grid=(32, length, batch), threadgroup=_NORM_GROUP,
                  output_shapes=[x.shape, x.shape], output_dtypes=[x.dtype, x.dtype])


def _normalize_attention(kernel, x, gamma):
    batch, length, _ = x.shape
    return kernel(inputs=[x, gamma], grid=(32, length, batch), threadgroup=_NORM_GROUP,
                  output_shapes=[x.shape], output_dtypes=[x.dtype])[0]


def _metal_batch_tokens(info):
    # An incomplete device report should not opt an 8 GB Mac into a
    # whole-batch QKV projection larger than 600 MiB.
    memory = info.get('memory_size') or info.get('total_memory') or 0
    return 32768 if memory <= 8 * 1024**3 else 0


def _metal_cache_limit(info):
    # Three large projection buffers fit in 512 MiB at the 8 GB batch size.
    # Keep the smaller cache on devices with a low or unknown working set.
    working_set = info.get('max_recommended_working_set_size') or 0
    return (512 if working_set >= 4 * 1024**3 else 256) * 1024**2


def _batch_width(sequences, context, budget):
    """Balance independent sequences without splitting any attention context."""
    if not budget or sequences * context <= budget:
        return sequences
    capacity = max(1, budget // context)
    batches = math.ceil(sequences / capacity)
    balanced = math.ceil(sequences / batches)
    # MLX flattens [batch, context] for the projection GEMMs. Use full
    # 64-row tiles when that fits the same budget and batch count.
    step = 64 // math.gcd(context, 64)
    aligned = math.ceil(balanced / step) * step
    return aligned if aligned <= capacity else balanced


def weight_shapes():
    shapes = {'final_norm.gamma': (256,)}
    for i, frequency in enumerate(BANDS):
        n = frequency*4
        p = f'band_split.to_features.{i}'
        shapes.update({p+'.0.gamma': (n,), p+'.1.weight': (256, n), p+'.1.bias': (256,)})
        p = f'mask_estimators.0.to_freqs.{i}.0'
        shapes.update({p+'.0.weight': (512, 256), p+'.0.bias': (512,),
                       p+'.2.weight': (n*2, 512), p+'.2.bias': (n*2,)})
    for block in range(12):
        for axis in range(2):
            p = f'layers.{block}.{axis}.layers.0'
            shapes.update({p+'.0.rotary_embed.freqs': (32,), p+'.0.norm.gamma': (256,),
                           p+'.0.to_qkv.weight': (1536, 256), p+'.0.to_gates.weight': (8, 256),
                           p+'.0.to_gates.bias': (8,), p+'.0.to_out.0.weight': (256, 512),
                           p+'.1.net.0.gamma': (256,), p+'.1.net.1.weight': (1024, 256),
                           p+'.1.net.1.bias': (1024,), p+'.1.net.4.weight': (256, 1024),
                           p+'.1.net.4.bias': (256,)})
    return shapes


class _BandGroup(NamedTuple):
    gain: object
    encoder: object
    encoder_bias: object
    hidden: object
    hidden_bias: object
    output: object
    output_bias: object


def _pack_bands(mx, weights, limit):
    """Move validated band parameters into equally sized groups on the model stream."""
    groups = []
    start = 0
    while start < len(BANDS):
        end = start + 1
        while end < min(start + limit, len(BANDS)) and BANDS[end] == BANDS[start]:
            end += 1

        def pack(template, indices=range(start, end)):
            # Replace the individual allocations rather than keeping a second
            # copy of the piano head. Singletons need only a new batch axis.
            tensors = [weights.pop(template.format(i)) for i in indices]
            return mx.stack(tensors) if len(tensors) > 1 else tensors[0][None]

        encoder = 'band_split.to_features.{}.'
        head = 'mask_estimators.0.to_freqs.{}.0.'
        groups.append(_BandGroup(
            pack(encoder+'0.gamma'), pack(encoder+'1.weight'), pack(encoder+'1.bias'),
            pack(head+'0.weight'), pack(head+'0.bias'), pack(head+'2.weight'), pack(head+'2.bias')))
        start = end
    return tuple(groups)


def validate_weights(weights):
    expected = weight_shapes()
    if set(weights) != set(expected):
        raise ValueError('The MLX piano parameter set is incomplete or incompatible.')
    for key, shape in expected.items():
        if tuple(weights[key].shape) != shape or str(weights[key].dtype) not in ('float32', 'mlx.core.float32'):
            raise ValueError('The MLX piano parameter shape or precision is invalid: ' + key)


def numpy_mask(result):
    """Borrow an evaluated MLX buffer; NumPy retains its owner until release."""
    mask = np.array(result, copy=False)
    mask.setflags(write=False)
    return mask


class PianoModel:
    attention_norm_kernel = None
    attention_norm_fallback = None
    residual_norm_kernel = None
    residual_norm_fallback = None
    rotary_kernel = None
    rotary_fallback = None
    pack_time_values = False
    mask_kernel = None
    mask_fallback = None

    def __init__(self, path, *, require_gpu=True):
        import mlx.core as mx
        self.mx = mx
        self.gpu = require_gpu
        self.rotary_cache = {}
        if require_gpu and not mx.metal.is_available():
            raise ValueError('A Metal GPU is required for the MLX piano backend.')
        self.stream = mx.new_stream(mx.gpu if require_gpu else mx.cpu)
        # Batch independent sequences, never their attention/context dimension.
        device_info = mx.device_info(mx.gpu) if require_gpu else {}
        self.batch_tokens = _metal_batch_tokens(device_info) if require_gpu else 0
        # Cached free buffers are bounded; this is not a hard process-RSS cap.
        self.old_cache_limit = mx.set_cache_limit(_metal_cache_limit(device_info))
        try:
            with mx.stream(self.stream):
                self.weights = mx.load(str(path))
                validate_weights(self.weights)
                # Eight bands keep each 1,723-frame hidden result below 27 MiB.
                # The CPU reference keeps independent single-band projections.
                self.band_groups = _pack_bands(mx, self.weights, 8 if require_gpu else 1)
                mx.eval(*self.weights.values(), *(tensor for group in self.band_groups for tensor in group))
                if require_gpu:
                    self.attention_norm_kernel = self._checked_attention_norm()
                    self.residual_norm_kernel = self._checked_residual_norm()
                    self.rotary_kernel = self._checked_rotary_kernel()
                    self.mask_kernel = self._checked_mask_kernel()
            # Parameters stay inputs so every layer reuses the compiled graph.
            if require_gpu:
                self.mask_gate = mx.compile(self._mask_gate, shapeless=True)
            if self.residual_norm_kernel is None:
                self.feed_forward = mx.compile(self._feed_forward)
            else:
                self.project_normalized = mx.compile(self._project_normalized)
        except Exception:
            mx.clear_cache();mx.set_cache_limit(self.old_cache_limit)
            raise

    def norm(self, x, key):
        return self._normalize(x, self.weights[key])

    def _normalize(self, x, gain):
        mx = self.mx
        # Original F.normalize clamps the L2 norm, rather than adding epsilon
        # inside a mean square. Preserve that behavior, including quiet inputs.
        length = mx.sqrt(mx.sum(x*x, axis=-1, keepdims=True))
        return x/mx.maximum(length, 1e-12)*math.sqrt(x.shape[-1])*gain

    def _affine(self, x, weight, bias):
        # MLX Metal can add a broadcast bias in the matrix kernel. Preserve
        # the separate CPU reference and the leading band axis of 3-D weights.
        transposed = weight.swapaxes(-1, -2)
        if self.gpu:
            return self.mx.addmm(bias, x, transposed)
        return x @ transposed + bias

    def _encode_bands(self, flat):
        t = flat.shape[1]
        offset = 0
        encoded = []
        for group in self.band_groups:
            count, width = group.gain.shape
            end = offset + count * width
            # Keep the norm local to one band, even for the narrowest bins.
            rows = flat[0, :, offset:end].reshape(t, count, width)
            features = self._normalize(rows, group.gain).swapaxes(0, 1)
            encoded.append(self._affine(features, group.encoder, group.encoder_bias[:, None, :]))
            offset = end
        # The first attention pass consumes [band, time, feature] directly.
        return self.mx.concatenate(encoded, axis=0).swapaxes(0, 1)

    def _mask_gate(self, values, logits):
        return values * self.mx.sigmoid(logits)

    def _mask_head(self, x):
        mx = self.mx
        t = x.shape[0]
        start = 0
        masks = []
        for group in self.band_groups:
            end = start + group.gain.shape[0]
            bands = x[:, start:end].swapaxes(0, 1)
            hidden = mx.tanh(self._affine(bands, group.hidden, group.hidden_bias[:, None, :]))
            y = self._affine(hidden, group.output, group.output_bias[:, None, :])
            if self.gpu:
                # Gate in frame order so flattening the bands is a view. Each
                # band keeps its own logits until after the elementwise gate.
                a, b = mx.split(y.swapaxes(0, 1), 2, axis=-1)
                masked = self.mask_gate(a, b)
            else:
                a, b = mx.split(y, 2, axis=-1)
                masked = self._mask_gate(a, b).swapaxes(0, 1)
            masks.append(masked.reshape(1, t, -1))
            start = end
        return mx.concatenate(masks, axis=-1)

    def _checked_attention_norm(self):
        # A changed reduction order could affect quiet features. Probe both
        # contiguous rows and the sliced time/band views used by the model.
        mx = self.mx
        key = 'layers.0.0.layers.0.0.norm.gamma'
        try:
            kernel = mx.fast.metal_kernel(
                name='blaze_attention_norm', input_names=['activations', 'gain'],
                output_names=['normalized'], source=_ATTENTION_NORM, ensure_row_contiguous=False,
                header='#pragma clang fp contract(off)\n', compile_options={'math_mode': 'safe'})
            data = np.random.default_rng(167).standard_normal((11, 7, 256), dtype=np.float32)
            data[0] = 0
            data[1] *= 1e-15
            data[2] *= 6.25e-14
            rows = mx.array(data)
            for probe in (rows, rows.swapaxes(0, 1)[1:5]):
                expected = self.norm(probe, key)
                actual = _normalize_attention(kernel, probe, self.weights[key])
                mx.eval(expected, actual)
                if np.asarray(expected).tobytes() != np.asarray(actual).tobytes():
                    self.attention_norm_fallback = 'normalization mismatch'
                    return None
            return kernel
        except (RuntimeError, ValueError, TypeError, AttributeError) as error:
            self.attention_norm_fallback = 'kernel unavailable (' + type(error).__name__ + ')'
            return None

    def _checked_residual_norm(self):
        # The residual feeds both the skip connection and the next MLP.
        # Compare both results, including exact cancellation and quiet rows.
        mx = self.mx
        gamma = self.weights['layers.0.0.layers.0.1.net.0.gamma']
        try:
            kernel = mx.fast.metal_kernel(
                name='blaze_residual_norm', input_names=['activations', 'update', 'gain'],
                output_names=['residual', 'normalized'], source=_RESIDUAL_NORM, ensure_row_contiguous=False,
                header='#pragma clang fp contract(off)\n', compile_options={'math_mode': 'safe'})
            normalize = mx.compile(self._normalize)
            rng = np.random.default_rng(217)
            rows = rng.standard_normal((11, 7, 256), dtype=np.float32)
            rows[1] *= 1e-15
            rows = mx.array(rows)
            for x in (rows, rows.swapaxes(0, 1)[1:5]):
                change = mx.array(rng.standard_normal(x[2:].shape, dtype=np.float32))
                update = mx.concatenate([-x[:1], mx.zeros_like(x[1:2]), change])
                expected = x + update
                original = normalize(expected, gamma)
                actual, normalized = _residual_and_norm(kernel, x, update, gamma)
                mx.eval(expected, original, actual, normalized)
                if (np.asarray(expected).tobytes() != np.asarray(actual).tobytes()
                        or np.asarray(original).tobytes() != np.asarray(normalized).tobytes()):
                    self.residual_norm_fallback = 'residual normalization mismatch'
                    return None
            return kernel
        except (RuntimeError, ValueError, TypeError, AttributeError) as error:
            self.residual_norm_fallback = 'kernel unavailable (' + type(error).__name__ + ')'
            return None

    def linear(self, x, key, bias=True):
        weight = self.weights[key+'.weight']
        if bias:
            return self._affine(x, weight, self.weights[key+'.bias'])
        return x @ weight.T

    def _rotary_tables(self, length, key):
        mx = self.mx
        # The checkpoint's frequency values were stored in FP16. Loading them
        # into FP32 preserves those values; recomputing ideal base10000 does not.
        cached = self.rotary_cache.get(key)
        if cached is None or cached[0] != length:
            angles = mx.arange(length, dtype=mx.float32)[:, None]*self.weights[key][None, :]
            angles = mx.repeat(angles, 2, axis=-1)
            # One entry per checkpoint frequency key: changing context replaces
            # its table rather than accumulating tables for every chunk length.
            cached = (length, mx.cos(angles), mx.sin(angles))
            self.rotary_cache[key] = cached
        return cached[1:]

    def _checked_rotary_kernel(self):
        # A driver that contracts the two products into FMA may round
        # differently. Keep the original Metal operations on such devices.
        mx = self.mx
        key = 'layers.0.0.layers.0.0.rotary_embed.freqs'
        try:
            kernel = mx.fast.metal_kernel(
                name='blaze_rotate_qk', input_names=['projection', 'cosines', 'sines'],
                output_names=['rotated'], source=_ROTATE_QK,
                header='#pragma clang fp contract(off)\n', compile_options={'math_mode': 'safe'})
            probe = mx.array(np.random.default_rng(53).standard_normal((2, 17, 1536), dtype=np.float32))
            qkv = probe.reshape(2, 17, 3, 8, 64).transpose(2, 0, 3, 1, 4)
            reference = self.rope(qkv[:2], key)
            tables = self._rotary_tables(17, key)
            candidate = _rotate_projected(kernel, probe, *tables)
            mx.eval(reference, candidate)
            if np.asarray(reference).tobytes() != np.asarray(candidate).tobytes():
                self.rotary_fallback = 'rotation mismatch'
                return None
        except (RuntimeError, ValueError, TypeError, AttributeError) as error:
            # Custom kernel compilation is optional, fused GPU attention is required.
            self.rotary_fallback = 'kernel unavailable (' + type(error).__name__ + ')'
            return None

        # Check the extra plane independently. Keep the verified two-plane
        # kernel available even if this variant cannot be used.
        try:
            packed = _rotate_projected(kernel, probe, *tables, pack_values=True)
            expected = mx.concatenate([reference, qkv[2:]], axis=0)
            mx.eval(expected, packed)
            self.pack_time_values = np.asarray(expected).tobytes() == np.asarray(packed).tobytes()
        except (RuntimeError, ValueError, TypeError, AttributeError):
            self.pack_time_values = False
        return kernel

    def rope(self, x, key):
        mx = self.mx
        cosine, sine = self._rotary_tables(x.shape[-2], key)
        pairs = x.reshape(*x.shape[:-1], 32, 2)
        rotated = mx.stack((-pairs[..., 1], pairs[..., 0]), axis=-1).reshape(x.shape)
        return x*cosine+rotated*sine

    def _attention_inputs(self, projection, rotary_key):
        b, n, _ = projection.shape
        # On MLX 0.32.3, tensor[i] creates a Gather and a new allocation.
        # tensor[i, ...] is a Slice view, including for a transposed projection.
        if self.rotary_kernel is not None:
            # Time attention revisits V across 54 query tiles. Keep its rows
            # adjacent for those reads. Frequency attention uses only two tiles.
            packed = self.pack_time_values and n == 1723
            rotated = _rotate_projected(self.rotary_kernel, projection, *self._rotary_tables(n, rotary_key),
                                        pack_values=packed)
            if packed:
                return rotated[0, ...], rotated[1, ...], rotated[2, ...]
        else:
            qkv = projection.reshape(b, n, 3, 8, 64).transpose(2, 0, 3, 1, 4)
            rotated = self.rope(qkv[:2], rotary_key)
        v = projection[:, :, 1024:].reshape(b, n, 8, 64).swapaxes(1, 2)
        if self.gpu and n == 1723:
            v = self.mx.contiguous(v)
        return rotated[0, ...], rotated[1, ...], v

    def attention(self, x, key):
        mx = self.mx
        b, n, _ = x.shape
        gamma_key = key+'.norm.gamma'
        if self.attention_norm_kernel is None:
            normalized = self.norm(x, gamma_key)
        else:
            normalized = _normalize_attention(self.attention_norm_kernel, x, self.weights[gamma_key])
        projection = self.linear(normalized, key+'.to_qkv', False)
        q, k, v = self._attention_inputs(projection, key+'.rotary_embed.freqs')
        if self.gpu:
            # Fail if a fused kernel is unavailable. Never silently allocate
            # the full context-squared attention matrix on an 8 GB target.
            out = mx.fast.scaled_dot_product_attention(q, k, v, scale=.125, force_fused=True)
        else:
            # Reference-only CPU execution, with the same four-item bound as
            # the original ONNX export. It is not a user-facing GPU fallback.
            pieces = []
            for offset in range(0, b, 4):
                scores = (q[offset:offset+4] @ k[offset:offset+4].swapaxes(-1, -2))*.125
                piece = mx.softmax(scores, axis=-1) @ v[offset:offset+4]
                mx.eval(piece);pieces.append(piece)
            out = mx.concatenate(pieces, axis=0)
        # Metal full attention stores the heads next to each other for each
        # token. Gate in that order so flattening the heads is a view.
        gates = mx.sigmoid(self.linear(normalized, key+'.to_gates'))[..., None]
        out = (out.transpose(0, 2, 1, 3) * gates).reshape(b, n, 512)
        return self.linear(out, key+'.to_out.0', False)

    def _feed_forward(self, x, gamma, up, up_bias, down, down_bias):
        return self._project_normalized(x, self._normalize(x, gamma), up, up_bias, down, down_bias)

    def _project_normalized(self, x, normalized, up, up_bias, down, down_bias):
        mx = self.mx
        y = normalized @ up.T+up_bias
        y = .5*y*(1+mx.erf(y/math.sqrt(2)))
        return x+(y @ down.T+down_bias)

    def transformer(self, x, prefix, check, *, previous=None, handoff=False):
        mx = self.mx
        budget = getattr(self, 'batch_tokens', 0)
        batch = _batch_width(x.shape[0], x.shape[1], budget) if budget else x.shape[0]
        pieces = []
        for start in range(0, x.shape[0], batch):
            if x.shape[0] > batch:
                check()
            part = x[start:start+batch] if x.shape[0] > batch else x
            piece = self._transformer_block(part, prefix, check)
            pieces.append(piece)
            last = start + batch >= x.shape[0]
            if last and len(pieces) > 1:
                piece = mx.concatenate(pieces, axis=0)

            # Submit attention and feed-forward together. Queue one complete
            # batch ahead, including the join and the transition to a new axis.
            check()  # First-use tracing can take time. Recheck before dispatch.
            if handoff or not last or previous is not None:
                mx.async_eval(piece)
                check()
            if previous is not None:
                mx.eval(previous)
                check()
            previous = piece
        if not handoff:
            mx.eval(previous)
            check()
        return previous

    def _transformer_block(self, x, prefix, check):
        update = self.attention(x, prefix+'.0')
        if self.residual_norm_kernel is None:
            x = x + update
        else:
            x, normalized = _residual_and_norm(self.residual_norm_kernel, x, update,
                                                self.weights[prefix+'.1.net.0.gamma'])
        del update
        check()
        params = (self.weights[prefix+'.1.net.1.weight'], self.weights[prefix+'.1.net.1.bias'],
                  self.weights[prefix+'.1.net.4.weight'], self.weights[prefix+'.1.net.4.bias'])
        if self.residual_norm_kernel is not None:
            return self.project_normalized(x, normalized, *params)
        return self.feed_forward(x, self.weights[prefix+'.1.net.0.gamma'], *params)

    # A thread per complex stereo bin. Validate both components even when
    # clearing DC. A single output pass avoids materializing four products,
    # two sums, an interleaved buffer and a padded copy.
    _MASK_SOURCE = """
        uint pair_id = thread_position_in_grid.x;
        uint i = pair_id * 2;
        float c = coeff[i], d = coeff[i + 1];
        finite_pair[pair_id] = metal::isfinite(c) && metal::isfinite(d);
        float a = spectrum[i], b = spectrum[i + 1];
        bool dc = (pair_id % 2050) < 2;
        result[i] = dc ? 0.0f : a * c - b * d;
        result[i + 1] = dc ? 0.0f : a * d + b * c;
    """

    def _fused_mask(self, kernel, flat, mask):
        mx = self.mx
        pairs = flat.size // 2
        result, flags = kernel(inputs=[flat, mask], grid=(pairs, 1, 1), threadgroup=(256, 1, 1),
                               output_shapes=[(flat.shape[1], 2050, 2), (pairs,)],
                               output_dtypes=[mx.float32, mx.bool_])
        valid = mx.all(flags)
        output = result.swapaxes(0, 1)
        mx.eval(output, valid)
        return output, valid.item()

    def _checked_mask_kernel(self):
        mx = self.mx
        try:
            kernel = mx.fast.metal_kernel(
                name='blaze_complex_mask', input_names=['spectrum', 'coeff'],
                output_names=['result', 'finite_pair'], source=self._MASK_SOURCE,
                header='#pragma clang fp contract(off)\n', compile_options={'math_mode': 'safe'})
            rng = np.random.default_rng(713)
            flat, mask = [mx.array(rng.standard_normal((1, 3, 4100), dtype=np.float32)) for _ in range(2)]
            reference = self._reference_mask(flat, mask)
            output, valid = self._fused_mask(kernel, flat, mask)
            if valid and np.asarray(reference).tobytes() == np.asarray(output).tobytes():
                # Some shader settings can assume finite values. Check a DC
                # coefficient, whose bad value cannot propagate to the output.
                invalid = np.asarray(mask).copy()
                invalid[0, -1, 0] = np.nan
                if not self._fused_mask(kernel, flat, mx.array(invalid))[1]:
                    return kernel
            self.mask_fallback = 'mask mismatch'
        except (RuntimeError, TypeError, ValueError, AttributeError) as error:
            self.mask_fallback = 'kernel unavailable (' + type(error).__name__ + ')'
        return None

    def _apply_mask(self, flat, mask):
        """Keep the original FP32 multiply/add order on the current MLX stream."""
        mx = self.mx
        if (mask.shape != flat.shape or mask.dtype != mx.float32 or flat.dtype != mx.float32
                or flat.ndim != 3 or flat.shape[0] != 1 or flat.shape[2] != 4100):
            raise ValueError('The piano model returned an invalid complex mask.')
        if self.mask_kernel is not None:
            try:
                output, valid = self._fused_mask(self.mask_kernel, flat, mask)
            except (RuntimeError, ValueError, TypeError) as error:
                self.mask_fallback = 'dispatch failed (' + type(error).__name__ + ')'
                self.mask_kernel = None
            else:
                if not valid:
                    raise ValueError('The piano model returned an invalid complex mask.')
                return output
        return self._reference_mask(flat, mask)

    def _reference_mask(self, flat, mask):
        mx = self.mx
        # Validate the entire head, even the two stereo DC bins discarded below.
        valid = mx.all(mx.isfinite(mask))
        a, b = flat[0, :, 4::2], flat[0, :, 5::2]
        c, d = mask[0, :, 4::2], mask[0, :, 5::2]
        pairs = mx.stack((a*c - b*d, a*d + b*c), axis=-1)
        output = mx.pad(pairs, [(0, 0), (2, 0), (0, 0)]).swapaxes(0, 1)
        mx.eval(output, valid)
        if not valid.item():
            raise ValueError('The piano model returned an invalid complex mask.')
        return output

    def predict(self, spectrum, check=lambda: None, progress=lambda fraction: None, *, apply_mask=False):
        mx = self.mx
        if (spectrum.dtype != np.float32 or spectrum.ndim != 4 or spectrum.shape[:2] != (1, 2050)
                or not spectrum.shape[2] or spectrum.shape[3] != 2):
            raise ValueError('The MLX piano spectral input is incompatible.')
        with mx.stream(self.stream):
            check()
            t = spectrum.shape[2]
            # Reshape the frame-major NumPy view before crossing into MLX.
            flat = mx.array(spectrum.transpose(0, 2, 1, 3).reshape(1, t, 4100))
            x = self._encode_bands(flat)
            if self.gpu:
                mx.async_eval(x)
            else:
                mx.eval(x)
            check()
            if not apply_mask:
                del flat
            # Carry the scheduled array (not a lazy view) as the fence for
            # each following axis. Queue the mask head after the last pass.
            for block in range(12):
                for axis in (0, 1):
                    x = self.transformer(x.swapaxes(0, 1), f'layers.{block}.{axis}.layers.0', check,
                                         previous=x if self.gpu else None,
                                         handoff=self.gpu)
                progress((block+1)/13)
            if self.attention_norm_kernel is None:
                x = self.norm(x, 'final_norm.gamma')
            else:
                x = _normalize_attention(self.attention_norm_kernel, x, self.weights['final_norm.gamma'])
            if self.gpu:
                mx.async_eval(x)
            check()
            mask = self._mask_head(x)
            if apply_mask:
                result = self._apply_mask(flat, mask)
            else:
                # Verification and model benchmarks consume the original raw head.
                result = mask.reshape(1, 1, t, 2050, 2).transpose(0, 1, 3, 2, 4)
                mx.eval(result)
            check()
            progress(1)
            return numpy_mask(result)

    def close(self):
        try:
            self.mx.synchronize(self.stream)
        finally:
            try:
                self.attention_norm_kernel = None
                self.residual_norm_kernel = None
                self.project_normalized = None
                self.rotary_kernel = None
                self.mask_kernel = None
                self.mask_gate = None
                self.feed_forward = None
                self.band_groups = ()
                self.weights.clear()
                self.rotary_cache.clear()
            finally:
                try:
                    self.mx.clear_cache()
                finally:
                    self.mx.set_cache_limit(self.old_cache_limit)
