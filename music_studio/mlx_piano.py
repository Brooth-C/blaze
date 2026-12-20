"""Fused-Metal backend used by default for piano isolation on Apple Silicon."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import threading
import time

import numpy as np

from .native_piano import NativePianoSeparator
from .instruments import FFT, HOP
from .roformer_transform import stft_bands_last
from .mlx_piano_assets import WEIGHTS, manifest
from .stems import check_cancel


class MlxPianoSeparator(NativePianoSeparator):
    def __init__(self, model_directory=None, ffmpeg='ffmpeg'):
        # MLX owns every neural layer here; do not initialize a redundant
        # Core ML runtime inherited from the ONNX implementation.
        super().__init__(model_directory, ffmpeg, runtime_backend='cpu')
        self.mlx_directory = self.directory.parent/'mlx-piano'
        self.model = None
        self.mlx_records = []
        self.silent_chunks = 0
        self.load_seconds = 0.

    def _load(self, event):
        started = time.monotonic()
        check_cancel(event)
        try:
            path = self.mlx_directory/WEIGHTS['file']
            if json.loads((self.mlx_directory/'manifest.json').read_text()) != manifest() or path.stat().st_size != WEIGHTS['bytes']:
                raise ValueError('Incompatible MLX piano assets')
            with path.open('rb') as stream:
                if hashlib.file_digest(stream,'sha256').hexdigest() != WEIGHTS['sha256']:
                    raise ValueError('Invalid MLX piano checksum')
        except (OSError, ValueError, TypeError) as error:
            raise ValueError('The MLX piano model is missing or damaged. Reinstall the complete Mac app.') from error
        check_cancel(event)
        from .mlx_piano_model import PianoModel
        self.model = PianoModel(path)
        self.load_seconds = time.monotonic()-started
        check_cancel(event)

    def _load_and_decode(self, source, decoded, event):
        # Keep MLX on the calling thread. If loading fails, stop FFmpeg before
        # releasing the temp directory without marking the user's job cancelled.
        stop = threading.Event()

        class DecodeCancellation:
            def is_set(self):
                return event.is_set() or stop.is_set()

        check_cancel(event)
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='piano-decode') as pool:
            frames = pool.submit(self._decode, source, decoded, DecodeCancellation())
            try:
                self._load(event)
                return frames.result()
            finally:
                stop.set()

    def _features(self, audio):
        return stft_bands_last(audio, FFT, HOP, frame_major=True)

    @contextmanager
    def _chunk_runner(self, read_audio, offsets, event, emit):
        # The owner submits all MLX work. One worker prepares the next FFT
        # while the other reconstructs the previous window and writes in order.
        def prepare(offset):
            check_cancel(event)
            audio = read_audio(offset)
            check_cancel(event)
            # The model multiplies the input spectrum by a finite mask.
            # Only an entirely zero padded window guarantees both stems are
            # silent. Inspect FP32 bits so even a subnormal note goes through.
            if not audio.view(np.uint32).any():
                return audio, None
            return audio, self._features(audio)

        pending = writing = None

        def check():
            check_cancel(event)
            if writing is not None and writing.done():
                writing.result()  # Surface write errors at the next model checkpoint.

        # The writer uses the FFT pool for the second channel, so drain it first.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix='piano-fft') as fft, \
             ThreadPoolExecutor(max_workers=1, thread_name_prefix='piano-wav') as writer:
            def finish(offset, audio, masked):
                check_cancel(event)
                if masked is None:
                    stems = np.zeros((len(self.outputs), *audio.shape), dtype=np.float32)
                else:
                    stems = self._reconstruct(audio, masked, event, fft)
                emit(offset, stems)

            def run(offset):
                nonlocal pending, writing
                check()
                audio, features = prepare(offset) if pending is None else pending.result()
                pending = None
                check()
                following = offset + offsets.step
                if following in offsets:
                    pending = fft.submit(prepare, following)
                if features is None:
                    self.silent_chunks += 1
                    masked = None
                else:
                    masked = self._masked_spectrum(features, event, check=check)
                del features
                # Never queue another output while the previous one is live.
                if writing is not None:
                    writing.result()
                check_cancel(event)
                writing = writer.submit(finish, offset, audio, masked)

            yield run
            if writing is not None:
                writing.result()

    def _masked_spectrum(self, features, event, *, check=None):
        start = time.monotonic()
        result = self.model.predict(features, check=check or (lambda: check_cancel(event)),
                                    progress=self.block_progress, apply_mask=True)
        if result.shape != (2050, 1723, 2) or result.dtype != np.float32:
            raise ValueError('The piano model returned an invalid spectrum.')
        self.mlx_records.append({'seconds': time.monotonic()-start,
                                 'process_lifetime_peak_allocated_bytes': self.model.mx.get_peak_memory(),
                                 'sequence_batch_tokens': self.model.batch_tokens,
                                 'metal_fused_attention_required': True,
                                 'metal_mask': self.model.gpu,
                                 'band_groups': len(self.model.band_groups),
                                 'fused_residual_norm': self.model.residual_norm_kernel is not None,
                                 'residual_norm_fallback': self.model.residual_norm_fallback,
                                 'fused_mask': self.model.mask_kernel is not None,
                                 'mask_fallback': self.model.mask_fallback,
                                 'fused_attention_norm': self.model.attention_norm_kernel is not None,
                                 'attention_norm_fallback': self.model.attention_norm_fallback,
                                 'fused_rotation': self.model.rotary_kernel is not None,
                                 'packed_time_values': self.model.pack_time_values,
                                 'rotary_fallback': self.model.rotary_fallback,
                                 'weights_sha256': WEIGHTS['sha256']})
        return result

    def separate(self, *args, **kwargs):
        started = time.monotonic()
        first_record = len(self.mlx_records)
        self.silent_chunks = 0
        self.load_seconds = 0.
        completed = False
        try:
            result = super().separate(*args, **kwargs)
            completed = True
            return result
        finally:
            if self.model is not None:
                self.model.close()
                self.model = None
            records = self.mlx_records[first_record:]
            print('BLAZE_SEPARATION_TIMING ' + json.dumps({
                'backend': 'mlx-metal', 'completed': completed,
                'piano_speed': self.piano_speed,
                'total_seconds': round(time.monotonic()-started, 3),
                'model_load_seconds': round(self.load_seconds, 3),
                'inference_seconds': round(sum(row['seconds'] for row in records), 3),
                'completed_chunks': len(records) + self.silent_chunks,
                'silent_chunks': self.silent_chunks,
                'metal_mask': bool(records) and all(row['metal_mask'] for row in records),
                'band_groups': records[0]['band_groups'] if records else 0,
                'fused_residual_norm': bool(records) and records[0]['fused_residual_norm'],
                'residual_norm_fallback': records[0]['residual_norm_fallback'] if records else None,
                'fused_mask': bool(records) and all(row['fused_mask'] for row in records),
                'mask_fallback': records[-1]['mask_fallback'] if records else None,
                'fused_attention_norm': bool(records) and records[0]['fused_attention_norm'],
                'attention_norm_fallback': records[0]['attention_norm_fallback'] if records else None,
                'fused_rotation': bool(records) and records[0]['fused_rotation'],
                'packed_time_values': bool(records) and records[0]['packed_time_values'],
                'sequence_batch_tokens': max((row['sequence_batch_tokens'] for row in records), default=0),
                'process_lifetime_peak_allocated_bytes': max((row['process_lifetime_peak_allocated_bytes'] for row in records), default=0),
            }), flush=True)
