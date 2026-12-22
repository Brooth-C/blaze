"""Strict parameter contracts and source-preserving fused-piano ownership."""
import importlib.util
import hashlib
import json
import tempfile
import threading
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from music_studio.stems import SeparationCancelled
from music_studio.mlx_piano_model import PianoModel, _normalize_attention, _rotate_projected, validate_weights, weight_shapes, numpy_mask
from music_studio.mlx_piano import MlxPianoSeparator


class MlxTests(unittest.TestCase):
    def test_buffer_reuse_respects_the_reported_working_set(self):
        from music_studio.mlx_piano_model import _metal_cache_limit
        mib = 1024**2
        self.assertEqual(_metal_cache_limit({}), 256*mib)
        for size, limit in ((None, 256), (4095, 256), (4096, 512), (16384, 512)):
            info = {'max_recommended_working_set_size': size and size*mib}
            self.assertEqual(_metal_cache_limit(info), limit*mib)

    def test_missing_gpu_memory_keeps_the_small_mac_batch_limit(self):
        from music_studio.mlx_piano_model import _metal_batch_tokens
        for info in ({}, {'memory_size': 0}, {'memory_size': 8 * 1024**3}, {'total_memory': 8 * 1024**3}):
            self.assertEqual(_metal_batch_tokens(info), 32768)
        for key in ('memory_size', 'total_memory'):
            self.assertEqual(_metal_batch_tokens({key: 16 * 1024**3}), 0)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_grouped_bands_preserve_independent_encoder_and_stereo_masks(self):
        import mlx.core as mx
        from music_studio.mlx_piano_model import BANDS, _pack_bands

        devices = (mx.cpu, mx.gpu) if mx.metal.is_available() else (mx.cpu,)
        for device in devices:
            with self.subTest(device=device), mx.stream(mx.new_stream(device)):
                rng = np.random.default_rng(610)
                model = PianoModel.__new__(PianoModel)
                model.mx = mx
                model.weights = {
                    key: mx.array(rng.normal(0, .03, shape).astype(np.float32))
                    for key, shape in weight_shapes().items() if not key.startswith('layers.')
                }
                for limit, expected_count in ((1, 62), (8, 10)):
                    remaining = model.weights.copy()
                    model.band_groups = _pack_bands(mx, remaining, limit)
                    self.assertEqual(set(remaining), {'final_norm.gamma'})
                    self.assertEqual(len(model.band_groups), expected_count)
                    sizes = [group.gain.shape for group in model.band_groups]
                    self.assertLessEqual(max(count for count, _ in sizes), limit)
                    self.assertEqual([width for count, width in sizes for _ in range(count)],
                                     [4 * frequency for frequency in BANDS])

                    data = rng.standard_normal((1, 7, 4100), dtype=np.float32)
                    data[0, 0] = 0
                    data[0, 1] *= 1e-15
                    flat = mx.array(data)
                    # Keep the independent, unfused reference on the same device.
                    model.gpu = False
                    encoded, masks = [], []
                    offset = 0
                    for i, frequency in enumerate(BANDS):
                        end = offset + 4 * frequency
                        encoder = f'band_split.to_features.{i}'
                        x = model.norm(flat[..., offset:end], encoder+'.0.gamma')
                        band = model.linear(x, encoder+'.1')
                        encoded.append(band)
                        head = f'mask_estimators.0.to_freqs.{i}.0'
                        hidden = mx.tanh(model.linear(band, head+'.0'))
                        a, b = mx.split(model.linear(hidden, head+'.2'), 2, axis=-1)
                        masks.append(a * mx.sigmoid(b))
                        offset = end
                    expected = mx.stack(encoded, axis=-2)[0]
                    model.gpu = True
                    model.mask_gate = mx.compile(model._mask_gate, shapeless=True)
                    for actual, reference in ((model._encode_bands(flat), expected),
                                              (model._mask_head(expected), mx.concatenate(masks, axis=-1))):
                        self.assertEqual(actual.dtype, mx.float32)
                        np.testing.assert_allclose(np.asarray(actual), np.asarray(reference), atol=1e-6, rtol=1e-6)

    def test_fft_and_wav_overlap_inference_in_order_and_stop_at_last_chunk(self):
        engine = MlxPianoSeparator()
        owner = threading.get_ident()
        prepared = threading.Event()
        next_inference = threading.Event()
        reconstructing = threading.Event()
        offsets = range(0, 25, 10)
        seen, written = [], []

        def features(audio):
            offset = int(audio[0, 0]) - 1
            seen.append(offset)
            if offset == 10:
                prepared.set()
            return offset + 1

        def infer(spectrum, cancel, *, check):
            self.assertEqual(threading.get_ident(), owner)
            if spectrum == 1:
                self.assertTrue(prepared.wait(3))
                self.assertEqual(seen, [0, 10])
            elif spectrum == 11:
                self.assertTrue(reconstructing.wait(3))
                next_inference.set()
            return spectrum

        def reconstruct(audio, masked, event, executor):
            self.assertNotEqual(threading.get_ident(), owner)
            if masked == 1:
                reconstructing.set()
                self.assertTrue(next_inference.wait(3))
            return masked

        engine._features = features
        engine._masked_spectrum = infer
        engine._reconstruct = reconstruct
        def read(i):
            return np.full((2, 1), i+1, np.float32)

        with engine._chunk_runner(read, offsets, threading.Event(), lambda i, y: written.append((i, y))) as run:
            for i in offsets:
                run(i)
        self.assertEqual(written, [(0, 1), (10, 11), (20, 21)])
        self.assertEqual(seen, list(offsets))

    def test_only_bitwise_zero_stereo_windows_bypass_inference(self):
        engine = MlxPianoSeparator()
        silent = np.zeros((9, 2), np.float32).T
        quiet = silent.copy()
        quiet.view(np.uint32)[1, -1] = 1
        inputs = (silent, quiet, silent)
        engine._features = Mock(return_value='spectrum')
        engine._masked_spectrum = Mock(return_value='masked')
        engine._reconstruct = Mock(return_value='inferred')
        written = {}
        with engine._chunk_runner(inputs.__getitem__, range(3), threading.Event(), written.__setitem__) as run:
            for i in range(3):
                run(i)
        self.assertEqual(written[1], 'inferred')
        for output in (written[0], written[2]):
            self.assertEqual(output.shape, (2, 2, 9))
            self.assertEqual(output.dtype, np.float32)
            self.assertFalse(output.any())
        self.assertEqual(engine.silent_chunks, 2)
        engine._features.assert_called_once_with(quiet)
        engine._masked_spectrum.assert_called_once()
        self.assertIs(engine._reconstruct.call_args.args[0], quiet)

    def test_fft_worker_failure_stops_before_next_inference(self):
        engine = MlxPianoSeparator()
        engine._features = Mock(side_effect=[1, ValueError('invalid audio')])
        engine._masked_spectrum = Mock()
        engine._reconstruct = Mock()
        with self.assertRaisesRegex(ValueError, 'invalid audio'):
            with engine._chunk_runner(lambda _: np.ones((2, 1), np.float32), range(3), threading.Event(), Mock()) as run:
                run(0)
                run(1)
        engine._masked_spectrum.assert_called_once()

    def test_writer_failure_is_raised_even_on_the_last_window(self):
        engine = MlxPianoSeparator()
        engine._features = Mock()
        engine._masked_spectrum = Mock()
        engine._reconstruct = Mock()
        emit = Mock(side_effect=OSError('write failed'))
        for count in (1, 3):
            with self.subTest(count=count), self.assertRaisesRegex(OSError, 'write failed'):
                with engine._chunk_runner(lambda _: np.ones((2, 1), np.float32), range(count), threading.Event(), emit) as run:
                    for offset in range(count):
                        run(offset)
        self.assertEqual(emit.call_count, 2)

    def test_mlx_requests_a_masked_spectrum_and_rejects_a_raw_head(self):
        engine = MlxPianoSeparator()
        engine.model = Mock(gpu=True, batch_tokens=32768, mask_kernel=None, mask_fallback='mask mismatch',
                            band_groups=range(10), pack_time_values=True,
                            residual_norm_kernel=object(), residual_norm_fallback=None,
                            attention_norm_kernel=object(), attention_norm_fallback=None)
        engine.model.predict.return_value = np.broadcast_to(np.float32(0), (2050, 1723, 2))
        output = engine._masked_spectrum('input', threading.Event())
        self.assertIs(output, engine.model.predict.return_value)
        self.assertTrue(engine.model.predict.call_args.kwargs['apply_mask'])
        self.assertTrue(engine.mlx_records[0]['metal_mask'])
        self.assertEqual(engine.mlx_records[0]['band_groups'], 10)
        self.assertTrue(engine.mlx_records[0]['packed_time_values'])
        self.assertTrue(engine.mlx_records[0]['fused_residual_norm'])
        self.assertFalse(engine.mlx_records[0]['fused_mask'])
        self.assertEqual(engine.mlx_records[0]['mask_fallback'], 'mask mismatch')
        self.assertTrue(engine.mlx_records[0]['fused_attention_norm'])
        engine.model.predict.return_value = output[None, None]
        with self.assertRaisesRegex(ValueError, 'invalid spectrum'):
            engine._masked_spectrum('input', threading.Event())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_device_mask_matches_numpy_and_validates_discarded_bins(self):
        import mlx.core as mx
        from music_studio.native_piano import apply_complex_mask
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        rng = np.random.default_rng(429)
        devices = (mx.cpu, mx.gpu) if mx.metal.is_available() else (mx.cpu,)
        for device in devices:
            with mx.stream(mx.new_stream(device)):
                for scale in (1., 1e-15, 0.):
                    flat = rng.normal(0, scale, (1, 33, 4100)).astype(np.float32)
                    mask = rng.standard_normal(flat.shape, dtype=np.float32)
                    def unpack(value):
                        return value.reshape(33, 2050, 2).swapaxes(0, 1)
                    expected = apply_complex_mask(unpack(flat), unpack(mask))
                    expected[:2] = 0
                    actual = numpy_mask(model._apply_mask(mx.array(flat), mx.array(mask)))
                    self.assertEqual(actual.tobytes(), expected.tobytes())
                    self.assertFalse(actual.flags.writeable)
                mask[0, 1, 0] = np.nan
                with self.assertRaisesRegex(ValueError, 'invalid complex mask'):
                    model._apply_mask(mx.array(flat), mx.array(mask))

    def test_incomplete_extra_or_reduced_precision_weights_are_never_accepted(self):
        weights = {k: SimpleNamespace(shape=s,dtype='float32') for k,s in weight_shapes().items()}
        validate_weights(weights)
        key = 'mask_estimators.0.to_freqs.0.0.0.weight'
        original = weights.pop(key)
        with self.assertRaisesRegex(ValueError,'parameter set'):validate_weights(weights)
        weights[key] = original;weights['unreviewed'] = original
        with self.assertRaisesRegex(ValueError,'parameter set'):validate_weights(weights)
        del weights['unreviewed'];weights[key] = SimpleNamespace(shape=original.shape,dtype='float16')
        with self.assertRaisesRegex(ValueError,'precision'):validate_weights(weights)

    def test_failed_job_releases_the_loaded_gpu_model(self):
        engine = MlxPianoSeparator();model = Mock();engine.model = model
        with patch('music_studio.native_piano.NativePianoSeparator.separate',side_effect=ValueError('Controlled failure')):
            with self.assertRaisesRegex(ValueError,'Controlled failure'):engine.separate('input','output')
        model.close.assert_called_once();self.assertIsNone(engine.model)

    def test_mlx_load_uses_only_its_pinned_weights(self):
        payload = b'pinned model fixture'
        weights = {'file':'fixture.safetensors','bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest()}
        identity = {'weights':weights}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory);assets = root/'mlx-piano';assets.mkdir()
            (assets/weights['file']).write_bytes(payload)
            (assets/'manifest.json').write_text(json.dumps(identity))
            engine = MlxPianoSeparator.__new__(MlxPianoSeparator)
            engine.mlx_directory = assets;engine.model = None
            loaded = Mock()
            with patch('music_studio.mlx_piano.WEIGHTS',weights), \
                 patch('music_studio.mlx_piano.manifest',return_value=identity), \
                 patch('music_studio.native_piano.NativePianoSeparator._load',side_effect=AssertionError('MLX must not load the ONNX model set')), \
                 patch('music_studio.mlx_piano_model.PianoModel',return_value=loaded) as model_factory:
                engine._load(__import__('threading').Event())
            self.assertIs(engine.model,loaded)
            model_factory.assert_called_once_with(assets/weights['file'])
            loaded.assert_not_called()

    def test_cancellation_during_graph_setup_skips_the_whole_submission(self):
        model = PianoModel.__new__(PianoModel);model.mx = Mock()
        model.attention = Mock(return_value=np.ones(4))
        model.feed_forward = Mock()
        with self.assertRaises(SeparationCancelled):
            model.transformer(np.ones(4), 'layer', Mock(side_effect=SeparationCancelled('cancelled')))
        model.mx.async_eval.assert_not_called()
        model.mx.eval.assert_not_called()
        model.feed_forward.assert_not_called()

    def test_independent_batches_stop_before_submitting_more_work_when_cancelled(self):
        model=PianoModel.__new__(PianoModel);model.mx=Mock();model.batch_tokens=12
        model._transformer_block=Mock(return_value=np.zeros((3,4,256)))
        cancel = threading.Event()
        model.mx.async_eval.side_effect = lambda piece: cancel.set()

        def check():
            if cancel.is_set():
                raise SeparationCancelled('cancelled')

        with self.assertRaises(SeparationCancelled):
            model.transformer(np.zeros((8,4,256)),'layer',check)
        model._transformer_block.assert_called_once()
        model.mx.async_eval.assert_called_once()
        model.mx.concatenate.assert_not_called()

    def test_cancellation_during_first_feed_forward_trace_prevents_dispatch(self):
        model = PianoModel.__new__(PianoModel)
        model.mx = Mock()
        model.attention = lambda x, _: x
        model.weights = dict.fromkeys('layer.1.net.' + name for name in
                                      ('0.gamma', '1.weight', '1.bias', '4.weight', '4.bias'))
        cancel = threading.Event()

        def trace(x, *_):
            cancel.set()
            return x

        def check():
            if cancel.is_set():
                raise SeparationCancelled('cancelled')

        model.feed_forward = trace
        for handoff in (True, False):
            cancel.clear()
            with self.assertRaises(SeparationCancelled):
                model.transformer(np.ones((2, 4, 256)), 'layer', check, handoff=handoff)
            model.mx.async_eval.assert_not_called()
            model.mx.eval.assert_not_called()

    def test_one_batch_lookahead_drains_at_axis_boundary(self):
        model = PianoModel.__new__(PianoModel)
        model.mx = Mock()
        model.batch_tokens = 8
        model.attention = lambda x, _: x
        model.feed_forward = lambda x, *_: x
        model.weights = dict.fromkeys('layer.1.net.' + name for name in
                                      ('0.gamma', '1.weight', '1.bias', '4.weight', '4.bias'))
        model.transformer(np.ones((5, 4, 256)), 'layer', lambda: None)
        calls = model.mx.method_calls
        self.assertEqual([c[0] for c in calls], [
            'async_eval', 'async_eval', 'eval', 'concatenate', 'async_eval', 'eval', 'eval'])
        self.assertIs(calls[2].args[0], calls[0].args[0])
        self.assertIs(calls[5].args[0], calls[1].args[0])
        self.assertIs(calls[4].args[0], model.mx.concatenate.return_value)
        self.assertIs(calls[6].args[0], model.mx.concatenate.return_value)

    def test_queue_frequency_attention_before_waiting_on_time_output(self):
        for budget in (0, 8):
            with self.subTest(batch_tokens=budget):
                model = PianoModel.__new__(PianoModel)
                model.mx = Mock()
                model.mx.concatenate.side_effect = np.concatenate
                model.batch_tokens = budget
                model.attention = lambda x, _: x
                model.feed_forward = lambda x, *_: x
                model.weights = dict.fromkeys('layer.1.net.' + name for name in
                                              ('0.gamma', '1.weight', '1.bias', '4.weight', '4.bias'))
                x = np.ones((5, 4, 256))
                times = model.transformer(x, 'layer', lambda: None, handoff=True)
                self.assertIs(model.mx.async_eval.call_args.args[0], times)
                model.mx.reset_mock()
                out = model.transformer(times.swapaxes(0, 1), 'layer', lambda: None, previous=times)
                self.assertEqual([c[0] for c in model.mx.method_calls[:2]], ['async_eval', 'eval'])
                self.assertIs(model.mx.method_calls[1].args[0], times)
                np.testing.assert_array_equal(out, 4*x.swapaxes(0, 1))

    def test_full_context_metal_submits_one_graph_per_batch_with_bounded_lookahead(self):
        model = PianoModel.__new__(PianoModel)
        model.mx = Mock()
        model.batch_tokens = 32768
        model.attention = lambda x, _: 0.
        model.feed_forward = lambda x, *_: x
        model.weights = dict.fromkeys('layer.1.net.' + name for name in
                                      ('0.gamma', '1.weight', '1.bias', '4.weight', '4.bias'))
        # The queue only needs the time and band axes, not the feature data.
        model.mx.concatenate.side_effect = np.concatenate
        x = np.zeros((1723, 62, 1), dtype=np.float32)
        outstanding = [x]

        def submit(value):
            self.assertEqual(len(outstanding), 1)
            outstanding.append(value)

        def wait(value):
            self.assertEqual(len(outstanding), 2)
            self.assertIs(outstanding.pop(0), value)

        model.mx.async_eval.side_effect = submit
        model.mx.eval.side_effect = wait
        for _ in range(24):
            x = model.transformer(x.swapaxes(0, 1), 'layer', lambda: None, previous=x, handoff=True)
        self.assertEqual(model.mx.async_eval.call_count, 96)
        self.assertEqual(model.mx.eval.call_count, 96)
        self.assertEqual(len(outstanding), 1)
        self.assertIs(outstanding[0], x)

    def test_balanced_batches_never_add_passes_or_exceed_the_original_capacity(self):
        from music_studio.mlx_piano_model import _batch_width
        for sequences, context in ((62, 1723), (1723, 62), (7, 129), (1, 1), (23, 256)):
            self.assertEqual(_batch_width(sequences, context, 0), sequences)
            for budget in (1, context, context*3, 16384, 32768, 65536, sequences*context):
                capacity = max(1, budget // context)
                width = _batch_width(sequences, context, budget)
                self.assertGreaterEqual(width, 1)
                self.assertLessEqual(width, min(sequences, capacity))
                self.assertEqual(len(range(0, sequences, width)), len(range(0, sequences, capacity)))

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_gate_projection_fuses_bias_and_preserves_logits(self):
        from io import StringIO
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        model.gpu = True
        rng = np.random.default_rng(93)
        for device in ((mx.cpu, mx.gpu) if mx.metal.is_available() else (mx.cpu,)):
            with self.subTest(device=device), mx.stream(mx.new_stream(device)):
                weight = mx.array(rng.standard_normal((8, 256), dtype=np.float32) * .02)
                bias = mx.array(rng.standard_normal((8,), dtype=np.float32))
                model.weights = {'gate.weight': weight, 'gate.bias': bias}
                x = mx.array(rng.standard_normal((4, 62, 256), dtype=np.float32))
                logits = model.linear(x, 'gate')
                graph = StringIO()
                mx.export_to_dot(graph, logits)
                self.assertIn('AddMM', graph.getvalue())
                np.testing.assert_allclose(np.asarray(logits), np.asarray(x @ weight.T + bias),
                                           rtol=1e-6, atol=1e-6)

    def test_production_batches_bound_qkv_allocation_without_truncating_either_axis(self):
        model=PianoModel.__new__(PianoModel);model.mx=Mock();model.batch_tokens=32768
        model._transformer_block=Mock(side_effect=lambda value,*_,**kwargs:value)
        for batch,context,widths in ((62,1723,[16,16,16,14]), (1723,62,[448,448,448,379])):
            model._transformer_block.reset_mock()
            value=np.broadcast_to(np.arange(batch)[:,None,None],(batch,context,256))
            model.transformer(value,'layer',lambda:None)
            pieces=[call.args[0] for call in model._transformer_block.call_args_list]
            self.assertEqual([piece.shape[0] for piece in pieces], widths)
            self.assertEqual(sum(piece.shape[0] for piece in pieces),batch)
            self.assertTrue(all(piece.shape[1]==context for piece in pieces))
            self.assertLessEqual(max(piece.shape[0]*context*1536*4 for piece in pieces),163*1024**2)
            np.testing.assert_array_equal(np.concatenate([piece[:,0,0] for piece in pieces]),np.arange(batch))

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_gate_before_flattening_preserves_attention_head_order(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        model.gpu = True
        model.norm = lambda x, _: x
        model.rope = lambda x, _: x
        rng = np.random.default_rng(70)
        with mx.stream(mx.new_stream(mx.cpu)):
            for length in (62, 1723):
                # Metal SDPA returns a view with the heads adjacent in memory.
                out = mx.array(rng.standard_normal((2, length, 8, 64), dtype=np.float32))
                heads = out.transpose(0, 2, 1, 3)
                logits = mx.array(rng.standard_normal((2, length, 8), dtype=np.float32))
                gates = mx.sigmoid(logits).transpose(0, 2, 1)[..., None]
                expected = (heads * gates).transpose(0, 2, 1, 3).reshape(2, length, 512)

                def linear(x, key, bias=True):
                    if key.endswith('to_qkv'):
                        return mx.zeros((2, length, 1536))
                    if key.endswith('to_gates'):
                        return logits
                    return x

                model.linear = linear
                with patch('mlx.core.fast.scaled_dot_product_attention', return_value=heads):
                    actual = model.attention(mx.zeros((2, length, 256)), 'layer')
                self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_independent_batches_preserve_full_attention_context_and_fp32_outputs(self):
        import mlx.core as mx
        rng=np.random.default_rng(184)
        model=PianoModel.__new__(PianoModel);model.mx=mx;model.gpu=False;model.rotary_cache={}
        arrays={
            'layer.0.norm.gamma':np.ones(256,np.float32),
            'layer.0.to_qkv.weight':rng.normal(0,.02,(1536,256)).astype(np.float32),
            'layer.0.to_gates.weight':rng.normal(0,.02,(8,256)).astype(np.float32),
            'layer.0.to_gates.bias':np.zeros(8,np.float32),
            'layer.0.to_out.0.weight':rng.normal(0,.02,(256,512)).astype(np.float32),
            'layer.0.rotary_embed.freqs':(10000**(-np.arange(0,64,2,dtype=np.float32)/64)).astype(np.float16).astype(np.float32),
            'layer.1.net.0.gamma':np.ones(256,np.float32),
            'layer.1.net.1.weight':rng.normal(0,.02,(1024,256)).astype(np.float32),
            'layer.1.net.1.bias':np.zeros(1024,np.float32),
            'layer.1.net.4.weight':rng.normal(0,.02,(256,1024)).astype(np.float32),
            'layer.1.net.4.bias':np.zeros(256,np.float32),
        }
        devices=(mx.cpu,mx.gpu) if mx.metal.is_available() else (mx.cpu,)
        for device in devices:
            model.gpu=device==mx.gpu
            with mx.stream(mx.new_stream(device)):
                model.weights={key:mx.array(value) for key,value in arrays.items()}
                model.feed_forward=mx.compile(model._feed_forward)
                for batch,context in ((7,129),(17,62)):
                    for scale in (1.,1e-15,0.):
                        value=mx.array(rng.normal(0,scale,(batch,context,256)).astype(np.float32))
                        original=np.array(value,copy=True)
                        expected=np.array(model._transformer_block(value,'layer',lambda:None))
                        model.batch_tokens=context*3
                        if scale == 1.:
                            serial = np.concatenate([
                                np.array(model._transformer_block(value[i:i+3], 'layer', lambda: None))
                                for i in range(0, batch, 3)
                            ])
                        with patch.object(model,'_transformer_block',wraps=model._transformer_block) as block:
                            actual=np.array(model.transformer(value,'layer',lambda:None))
                        if scale == 1.:
                            self.assertEqual(actual.tobytes(), serial.tobytes())
                        self.assertEqual(actual.dtype,np.float32)
                        # Different Metal GEMM batch shapes may change FP32
                        # accumulation rounding, especially near cancellation.
                        # Keep this below 1e-6 absolute; the full checkpoint
                        # comparison independently gates model output parity.
                        np.testing.assert_allclose(actual,expected,atol=8*np.finfo(np.float32).eps,rtol=1e-6)
                        np.testing.assert_array_equal(np.array(value),original)
                        self.assertTrue(all(call.args[0].shape[0]<=3 and call.args[0].shape[1]==context for call in block.call_args_list))

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_async_transformer_matches_synchronous_math_without_flushing_buffers(self):
        import mlx.core as mx
        with mx.stream(mx.new_stream(mx.cpu)):
            model = PianoModel.__new__(PianoModel);model.mx = mx
            model.gpu = False
            model.attention = lambda x, _: x*.125
            random = np.random.default_rng(18)
            arrays = {'layer.1.net.0.gamma':np.ones(4,dtype='float32'),
                      'layer.1.net.1.weight':random.normal(0,.1,(8,4)).astype('float32'),
                      'layer.1.net.1.bias':np.zeros(8,dtype='float32'),
                      'layer.1.net.4.weight':random.normal(0,.1,(4,8)).astype('float32'),
                      'layer.1.net.4.bias':np.zeros(4,dtype='float32')}
            model.weights = {key:mx.array(value) for key,value in arrays.items()}
            model.feed_forward = mx.compile(model._feed_forward)
            for scale in (.1, 1e-15, 0):
                x = mx.array(random.normal(0,scale,(2,4)).astype('float32'))
                expected = x+model.attention(x,'layer.0');mx.eval(expected)
                y = model.linear(model.norm(expected,'layer.1.net.0.gamma'),'layer.1.net.1')
                y = .5*y*(1+mx.erf(y/2**.5))
                expected = expected+model.linear(y,'layer.1.net.4');mx.eval(expected)
                with patch('mlx.core.clear_cache') as clear:
                    actual = model.transformer(x,'layer',lambda: None)
                np.testing.assert_allclose(np.array(actual),np.array(expected),atol=1e-7,rtol=1e-6)
                clear.assert_not_called()
            # A second layer must use its own parameters, not the first trace's.
            model.weights['layer.1.net.4.bias'] = mx.full((4,), .25)
            changed = np.array(model.transformer(mx.zeros((2,4)),'layer',lambda: None))
            np.testing.assert_allclose(changed,.25,atol=1e-7)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_rope_retains_the_original_rounded_frequencies(self):
        import mlx.core as mx
        with mx.stream(mx.new_stream(mx.cpu)):
            model = PianoModel.__new__(PianoModel);model.mx = mx
            frequencies = (10000**(-np.arange(0,64,2,dtype='float32')/64)).astype('float16').astype('float32')
            model.weights = {'rotary':mx.array(frequencies)}
            model.rotary_cache = {}
            values = np.zeros((1,1,1025,64),dtype='float32');values[...,::2] = 1
            actual = np.array(model.rope(mx.array(values),'rotary'))
            angles = np.arange(1025,dtype='float32')[:,None]*frequencies[None,:]
            np.testing.assert_allclose(actual[0,0,:,::2],np.cos(angles),atol=1e-6)
            np.testing.assert_allclose(actual[0,0,:,1::2],np.sin(angles),atol=1e-6)
            paired = mx.stack((mx.array(values),mx.array(values)*.25))
            actual_pair = np.array(model.rope(paired,'rotary'))
            np.testing.assert_array_equal(actual_pair[0],actual)
            np.testing.assert_array_equal(actual_pair[1],actual*.25)
            first = model.rotary_cache['rotary']
            with patch('mlx.core.cos',side_effect=AssertionError('Repeated rotary cosine')), \
                 patch('mlx.core.sin',side_effect=AssertionError('Repeated rotary sine')):
                repeated=np.array(model.rope(mx.array(values),'rotary'))
            self.assertEqual(repeated.tobytes(),actual.tobytes())
            self.assertIs(model.rotary_cache['rotary'],first)
            # Context changes replace only this key; they never use a stale table.
            shorter=mx.array(values[:,:,:62])
            angles=mx.repeat(mx.arange(62,dtype=mx.float32)[:,None]*model.weights['rotary'][None,:],2,axis=-1)
            pairs=shorter.reshape(*shorter.shape[:-1],32,2)
            rotated=mx.stack((-pairs[...,1],pairs[...,0]),axis=-1).reshape(shorter.shape)
            reference=np.array(shorter*mx.cos(angles)+rotated*mx.sin(angles))
            changed=np.array(model.rope(shorter,'rotary'))
            self.assertEqual(changed.tobytes(),reference.tobytes())
            self.assertEqual(len(model.rotary_cache),1)
            self.assertEqual(model.rotary_cache['rotary'][0],62)
            model.weights['alternate']=model.weights['rotary']*.5
            alternate=np.array(model.rope(shorter,'alternate'))
            self.assertFalse(np.array_equal(alternate,changed))
            self.assertEqual(len(model.rotary_cache),2)
            self.assertEqual(np.array(model.rope(shorter,'rotary')).tobytes(),changed.tobytes())



    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_rotary_probe_rejects_compile_failure_and_wrong_results(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        model.rotary_cache = {}
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {'layers.0.0.layers.0.0.rotary_embed.freqs': mx.ones(32)}
            with patch('mlx.core.fast.metal_kernel', side_effect=RuntimeError('unavailable')):
                self.assertIsNone(model._checked_rotary_kernel())
            self.assertIn('RuntimeError', model.rotary_fallback)
            wrong = Mock(return_value=[mx.zeros((2, 2, 8, 17, 64))])
            with patch('mlx.core.fast.metal_kernel', return_value=wrong):
                self.assertIsNone(model._checked_rotary_kernel())
            self.assertEqual(model.rotary_fallback, 'rotation mismatch')
            self.assertEqual(wrong.call_args.kwargs['grid'], (512, 17, 2))

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_attention_inputs_borrow_the_rotated_planes_without_gathering(self):
        from io import StringIO
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx, model.gpu = mx, True
        model.rotary_cache = {}
        key = 'layers.0.0.layers.0.0.rotary_embed.freqs'
        rng = np.random.default_rng(358)
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {key: mx.ones(32)}
            for batch, length in ((5, 62), (1, 1723)):
                projection = mx.array(rng.standard_normal((batch, length, 1536), dtype=np.float32))
                qkv = projection.reshape(batch, length, 3, 8, 64).transpose(2, 0, 3, 1, 4)
                qk = model.rope(qkv[:2], key)
                reference = mx.concatenate([qk, qkv[2:]], axis=0)
                mx.eval(reference, qk)
                for mode in ('packed', 'rotation only', 'original MLX'):
                    pack = mode == 'packed' and length == 1723
                    owner = reference if pack else qk
                    model.pack_time_values = mode == 'packed'
                    model.rotary_kernel = None if mode == 'original MLX' else Mock(return_value=[owner])
                    inputs = model._attention_inputs(projection, key)
                    graph = StringIO()
                    mx.export_to_dot(graph, *inputs)
                    self.assertNotIn('Gather', graph.getvalue())
                    if model.rotary_kernel is not None:
                        args = model.rotary_kernel.call_args.kwargs
                        self.assertEqual(args['grid'], (768 if pack else 512, length, batch))
                        self.assertEqual(args['output_shapes'], [owner.shape])
                    for index, value in enumerate(inputs):
                        array = np.asarray(value)
                        self.assertEqual(array.tobytes(), np.asarray(reference)[index].tobytes())
                        if index == 2 and length == 62:
                            self.assertTrue(np.shares_memory(array, np.asarray(projection)))
                        elif model.rotary_kernel is not None and (index < 2 or pack):
                            self.assertTrue(np.shares_memory(array, np.asarray(owner)))
                        if index == 2 and length == 1723:
                            self.assertTrue(array.flags.c_contiguous)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_faulty_value_plane_keeps_the_verified_rotation(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        model.rotary_cache = {}
        key = 'layers.0.0.layers.0.0.rotary_embed.freqs'
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {key: mx.ones(32)}

            def kernel(*, inputs, output_shapes, **kwargs):
                projection = inputs[0]
                b, n, _ = projection.shape
                qkv = projection.reshape(b, n, 3, 8, 64).transpose(2, 0, 3, 1, 4)
                rotated = model.rope(qkv[:2], key)
                if output_shapes[0][0] == 3:
                    rotated = mx.concatenate([rotated, -qkv[2:]], axis=0)
                return [rotated]

            with patch('mlx.core.fast.metal_kernel', return_value=kernel):
                self.assertIs(model._checked_rotary_kernel(), kernel)
            self.assertFalse(model.pack_time_values)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX required')
    def test_metal_rotary_matches_reference_for_both_attention_axes(self):
        import mlx.core as mx
        if not mx.metal.is_available():
            self.skipTest('Requires Metal')
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        model.rotary_cache = {}
        rng = np.random.default_rng(367)
        key = 'layers.0.0.layers.0.0.rotary_embed.freqs'
        with mx.stream(mx.new_stream(mx.gpu)):
            frequencies = 10000 ** (-np.arange(0, 64, 2, dtype=np.float32) / 64)
            model.weights = {key: mx.array(frequencies.astype(np.float16).astype(np.float32))}
            kernel = model._checked_rotary_kernel()
            self.assertIsNotNone(kernel, model.rotary_fallback)
            model.rotary_kernel = kernel
            model.gpu = True
            self.assertTrue(model.pack_time_values)
            for length in (62, 1723):
                projection = mx.array(rng.standard_normal((2, length, 1536), dtype=np.float32))
                qkv = projection.reshape(2, length, 3, 8, 64).transpose(2, 0, 3, 1, 4)
                expected = model.rope(qkv[:2], key)
                actual = _rotate_projected(kernel, projection, *model._rotary_tables(length, key))
                self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())
                original = mx.fast.scaled_dot_product_attention(
                    expected[0], expected[1], qkv[2], scale=.125, force_fused=True)
                inputs = model._attention_inputs(projection, key)
                current = mx.fast.scaled_dot_product_attention(*inputs, scale=.125, force_fused=True)
                self.assertEqual(np.asarray(inputs[2]).tobytes(), np.asarray(qkv[2]).tobytes())
                self.assertEqual(np.asarray(current).tobytes(), np.asarray(original).tobytes())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_numpy_mask_view_retains_owner_precision_and_values_after_cache_cleanup(self):
        import gc
        import mlx.core as mx
        from music_studio.native_piano import apply_complex_mask
        with mx.stream(mx.new_stream(mx.cpu)):
            rng=np.random.default_rng(175)
            value=mx.array(rng.normal(size=(1,1,37,41,2)).astype(np.float32)).transpose(0,1,3,2,4)
            mx.eval(value)
            original=np.array(value,copy=True);mask=numpy_mask(value)
            self.assertEqual(mask.dtype,original.dtype)
            self.assertEqual(mask.tobytes(),original.tobytes())
            self.assertFalse(mask.flags.owndata)
            self.assertFalse(mask.flags.writeable)
            with self.assertRaises(ValueError):mask[0,0,0,0,0]=0
            spectrum=rng.normal(size=mask.shape[2:]).astype(np.float32)
            expected=apply_complex_mask(spectrum,original[0,0])
            del value;gc.collect();mx.clear_cache()
            self.assertEqual(mask.tobytes(),original.tobytes())
            self.assertEqual(apply_complex_mask(spectrum,mask[0,0]).tobytes(),expected.tobytes())

    def test_close_releases_cached_rotary_tables(self):
        model=PianoModel.__new__(PianoModel);model.mx=Mock();model.stream=object()
        model.weights={'weight':object()};model.rotary_cache={'rotary':(1723,object(),object())}
        model.old_cache_limit=123;model.feed_forward=object()
        model.attention_norm_kernel = model.mask_kernel = object()
        model.residual_norm_kernel = model.project_normalized = object()
        model.band_groups = (object(),)
        model.mask_gate = object()
        model.close()
        self.assertEqual(model.band_groups, ())
        self.assertIsNone(model.mask_gate)
        self.assertIsNone(model.residual_norm_kernel)
        self.assertIsNone(model.project_normalized)
        self.assertIsNone(model.attention_norm_kernel)
        self.assertIsNone(model.mask_kernel)
        self.assertEqual(model.rotary_cache,{})
        self.assertEqual(model.weights,{})
        model.mx.clear_cache.assert_called_once()
        model.mx.set_cache_limit.assert_called_once_with(123)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_norm_preserves_original_quiet_input_epsilon(self):
        import mlx.core as mx
        with mx.stream(mx.new_stream(mx.cpu)):
            model = PianoModel.__new__(PianoModel);model.mx = mx;model.weights = {'norm':mx.ones(4)}
            result = np.array(model.norm(mx.full((1,4),1e-15),'norm'))
            np.testing.assert_allclose(result,np.full((1,4),.002),atol=1e-8)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_attention_norm_requires_parity_for_strided_and_quiet_inputs(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        key = 'layers.0.0.layers.0.0.norm.gamma'
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {key: mx.ones(256)}
            with patch('mlx.core.fast.metal_kernel', side_effect=RuntimeError('unavailable')):
                self.assertIsNone(model._checked_attention_norm())
            self.assertIn('RuntimeError', model.attention_norm_fallback)

            def wrong_on_slice(*, inputs, grid, threadgroup, output_shapes, output_dtypes):
                x, gamma = inputs
                self.assertIs(gamma, model.weights[key])
                self.assertEqual(grid, (32, x.shape[1], x.shape[0]))
                self.assertEqual(threadgroup, (32, 4, 1))
                self.assertEqual(output_shapes, [x.shape])
                self.assertEqual(output_dtypes, [mx.float32])
                rows = np.asarray(x)
                if rows.flags.c_contiguous:
                    return [model.norm(x, key)]
                self.assertTrue(np.any(rows == 0))
                self.assertTrue(np.any((np.abs(rows) > 0) & (np.abs(rows) < 1e-14)))
                return [mx.zeros_like(x)]

            with patch('mlx.core.fast.metal_kernel', return_value=wrong_on_slice) as factory:
                self.assertIsNone(model._checked_attention_norm())
            self.assertFalse(factory.call_args.kwargs['ensure_row_contiguous'])
            self.assertEqual(model.attention_norm_fallback, 'normalization mismatch')

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_residual_norm_checks_both_outputs_before_enabling(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {'layers.0.0.layers.0.1.net.0.gamma': mx.ones(256)}
            with patch('mlx.core.fast.metal_kernel', side_effect=RuntimeError('unavailable')):
                self.assertIsNone(model._checked_residual_norm())
            self.assertIn('RuntimeError', model.residual_norm_fallback)
            normalize = mx.compile(model._normalize)

            def kernel(*, inputs, grid, threadgroup, output_shapes, output_dtypes):
                x, update, gamma = inputs
                self.assertEqual(grid, (32, x.shape[1], x.shape[0]))
                self.assertEqual(threadgroup, (32, 4, 1))
                self.assertEqual(output_shapes, [x.shape, x.shape])
                self.assertEqual(output_dtypes, [mx.float32, mx.float32])
                y = x + update
                outputs = [y, normalize(y, gamma)]
                if bad is not None and not np.asarray(x).flags.c_contiguous:
                    outputs[bad] = mx.zeros_like(y)
                return outputs

            with patch('mlx.core.fast.metal_kernel', return_value=kernel):
                for bad in (0, 1, None):
                    model.residual_norm_fallback = None
                    result = model._checked_residual_norm()
                    if bad is None:
                        self.assertIs(result, kernel)
                    else:
                        self.assertIsNone(result)
                        self.assertIn('mismatch', model.residual_norm_fallback)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_residual_norm_feeds_both_branches_of_the_compiled_block(self):
        import mlx.core as mx
        rng = np.random.default_rng(156)
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        with mx.stream(mx.new_stream(mx.cpu)):
            model.weights = {'layer.1.net.'+name: mx.array(rng.standard_normal(shape, dtype=np.float32)*.05)
                             for name, shape in [('0.gamma', (256,)), ('1.weight', (32, 256)), ('1.bias', (32,)),
                                                 ('4.weight', (256, 32)), ('4.bias', (256,))]}
            model.attention = lambda x, _: x*.25
            model.feed_forward = mx.compile(model._feed_forward)
            model.project_normalized = mx.compile(model._project_normalized)
            x = mx.array(rng.standard_normal((11, 5, 256), dtype=np.float32)).swapaxes(0, 1)
            model.batch_tokens = 22
            expected = model.transformer(x, 'layer', lambda: None)

            def residual(*, inputs, **kwargs):
                rows, update, gain = inputs
                result = rows + update
                return result, model._normalize(result, gain)

            model.residual_norm_kernel = Mock(side_effect=residual)
            actual = model.transformer(x, 'layer', lambda: None)
            self.assertEqual(model.residual_norm_kernel.call_count, 3)
            np.testing.assert_allclose(np.asarray(actual), np.asarray(expected), atol=1e-7, rtol=1e-6)

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX required')
    def test_metal_residual_norm_full_and_tail_batches(self):
        import mlx.core as mx
        from music_studio.mlx_piano_model import _residual_and_norm
        if not mx.metal.is_available():
            self.skipTest('Requires Metal')
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        rng = np.random.default_rng(703)
        with mx.stream(mx.new_stream(mx.gpu)):
            gamma = mx.array(rng.standard_normal(256, dtype=np.float32))
            model.weights = {'layers.0.0.layers.0.1.net.0.gamma': gamma}
            normalize = mx.compile(model._normalize)
            kernel = model._checked_residual_norm()
            if kernel is None and model.residual_norm_fallback == 'residual normalization mismatch':
                self.skipTest('This device retained the original compiled normalization after the FP32 check')
            self.assertIsNotNone(kernel, model.residual_norm_fallback)
            for count, length in ((16, 1723), (14, 1723), (448, 62), (379, 62)):
                x = mx.array(rng.standard_normal((length, count+1, 256), dtype=np.float32)).swapaxes(0, 1)[1:]
                update = mx.array(rng.standard_normal(x.shape, dtype=np.float32))
                expected = x + update
                actual, scaled = _residual_and_norm(kernel, x, update, gamma)
                self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())
                self.assertEqual(np.asarray(scaled).tobytes(), np.asarray(normalize(expected, gamma)).tobytes())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX required')
    def test_metal_attention_norm_matches_both_axes_with_sliced_input(self):
        import mlx.core as mx
        if not mx.metal.is_available():
            self.skipTest('Requires Metal')
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        key = 'layers.0.0.layers.0.0.norm.gamma'
        rng = np.random.default_rng(712)
        with mx.stream(mx.new_stream(mx.gpu)):
            model.weights = {key: mx.array(rng.standard_normal(256, dtype=np.float32))}
            kernel = model._checked_attention_norm()
            self.assertIsNotNone(kernel, model.attention_norm_fallback)
            for count, length in ((16, 1723), (14, 1723), (448, 62), (379, 62)):
                values = rng.standard_normal((length, count+2, 256), dtype=np.float32)
                values[0] = 0.
                values[1] *= 1e-15
                x = mx.array(values).swapaxes(0, 1)[1:-1]
                expected = model.norm(x, key)
                actual = _normalize_attention(kernel, x, model.weights[key])
                self.assertEqual(np.asarray(actual).tobytes(), np.asarray(expected).tobytes())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference requested in its environment')
    def test_requested_gpu_does_not_fall_back_to_cpu_or_random_weights(self):
        with patch('mlx.core.metal.is_available',return_value=False):
            with self.assertRaisesRegex(ValueError,'Metal GPU'):PianoModel('missing.safetensors')

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX numeric reference required')
    def test_mask_kernel_rejects_wrong_results_and_reverts_to_mlx(self):
        import mlx.core as mx
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        with mx.stream(mx.new_stream(mx.cpu)):
            with patch('mlx.core.fast.metal_kernel', side_effect=RuntimeError('unavailable')):
                self.assertIsNone(model._checked_mask_kernel())
            wrong = Mock(return_value=[mx.zeros((3, 2050, 2)), mx.ones((6150,), dtype=mx.bool_)])
            with patch('mlx.core.fast.metal_kernel', return_value=wrong):
                self.assertIsNone(model._checked_mask_kernel())
            self.assertEqual(model.mask_fallback, 'mask mismatch')
            self.assertEqual(wrong.call_args.kwargs['grid'], (6150, 1, 1))
            x = mx.ones((1, 2, 4100))
            reference = model._apply_mask(x, x)
            model.mask_kernel = Mock(side_effect=RuntimeError('failed dispatch'))
            actual = model._apply_mask(x, x)
            self.assertIsNone(model.mask_kernel)
            self.assertEqual(np.asarray(actual).tobytes(), np.asarray(reference).tobytes())

    @unittest.skipUnless(importlib.util.find_spec('mlx'), 'MLX required')
    def test_fused_metal_mask_matches_full_window_and_rejects_nonfinite_dc(self):
        import mlx.core as mx
        if not mx.metal.is_available():
            self.skipTest('Requires Metal')
        model = PianoModel.__new__(PianoModel)
        model.mx = mx
        rng = np.random.default_rng(37)
        with mx.stream(mx.new_stream(mx.gpu)):
            x = mx.array(rng.standard_normal((1, 1723, 4100), dtype=np.float32))
            mask = mx.array(rng.standard_normal(x.shape, dtype=np.float32))
            reference = model._apply_mask(x, mask)
            model.mask_kernel = model._checked_mask_kernel()
            self.assertIsNotNone(model.mask_kernel, model.mask_fallback)
            actual = model._apply_mask(x, mask)
            self.assertIsNotNone(model.mask_kernel, model.mask_fallback)
            self.assertEqual(np.asarray(actual).tobytes(), np.asarray(reference).tobytes())
            bad = np.ones((1, 2, 4100), np.float32)
            bad[0, -1, 3] = np.inf
            with self.assertRaisesRegex(ValueError, 'invalid complex mask'):
                model._apply_mask(x[:, :2], mx.array(bad))


if __name__ == '__main__':unittest.main()
