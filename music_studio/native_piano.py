"""Full-band acoustic-piano estimate from the original Mega53 complex head.

One shared trunk and one independent piano estimator, not a family-energy
projection and not synthesized replacement audio. Accompaniment is the residual.
"""
import json
import numpy as np

from .instruments import InstrumentSeparator, FFT, HOP, SEGMENT
from .instrument_assets import MODELS
from .native_piano_assets import HEAD, manifest
from .roformer_transform import stft_bands_last, istft_bands_last
from .stems import check_cancel


def apply_complex_mask(spectrum, mask):
    """Preserve complex-mask arithmetic with one reusable product workspace."""
    frames_first = spectrum.strides[0] < spectrum.strides[1]
    if frames_first:
        spectrum, mask = spectrum.swapaxes(0, 1), mask.swapaxes(0, 1)
    dtype = np.result_type(spectrum.dtype, mask.dtype)
    result = np.empty(spectrum.shape, dtype=dtype)
    # Keep all six passes on a small working set, including the last partial tile.
    rows = 32
    scratch = np.empty((min(rows, len(spectrum)), spectrum.shape[1]), dtype=dtype)
    for start in range(0, len(spectrum), rows):
        tile = slice(start, start + rows)
        a, b = spectrum[tile, :, 0], spectrum[tile, :, 1]
        c, d = mask[tile, :, 0], mask[tile, :, 1]
        real, imag = result[tile, :, 0], result[tile, :, 1]
        work = scratch[:len(a)]
        np.multiply(a, c, out=real)
        np.multiply(b, d, out=work)
        np.subtract(real, work, out=real)
        np.multiply(a, d, out=imag)
        np.multiply(b, c, out=work)
        np.add(imag, work, out=imag)
    return result.swapaxes(0, 1) if frames_first else result


def piano_and_backing(audio, piano):
    """Preserve residual precision while packing directly into final FP32 stems."""
    estimates = np.empty((2, *piano.shape), dtype=np.float32)
    estimates[0] = piano
    np.subtract(audio, piano, out=estimates[1], dtype=np.result_type(audio.dtype, piano.dtype))
    return estimates


class NativePianoSeparator(InstrumentSeparator):
    outputs = ('piano', 'accompaniment')
    piano_speed = 'quality'
    other_index = 1
    processing_message = 'Separating the piano and preserving its detail…'
    completed_message = 'Your piano and accompaniment are ready.'

    def __init__(self, model_directory=None, ffmpeg='ffmpeg', runtime_backend=None):
        super().__init__(model_directory, ffmpeg, runtime_backend=runtime_backend)
        self.piano_directory = self.directory.parent / 'native-piano'

    def _window_plan(self, count):
        if self.piano_speed != 'fast':
            return super()._window_plan(count)
        segment = self.segment_samples
        if count <= segment:
            return 0, count, range(0, count, segment)
        # Keep the full 20-second input. Balance starts across the recording
        # so every join gets at least the model's two-second fade and no
        # trailing inference runs on a mostly empty window.
        max_stride = segment - segment // 10
        windows = 1 + (count - segment + max_stride - 1) // max_stride
        stride = min(max_stride, (count + windows - 1) // windows)
        total = (windows - 1) * stride + segment
        border = (total - count) // 2
        return border, total, range(0, windows * stride, stride)

    def _load(self, event):
        super()._load(event)
        check_cancel(event)
        try:
            if json.loads((self.piano_directory / 'manifest.json').read_text()) != manifest():
                raise ValueError('Incompatible piano manifest')
            if (self.piano_directory / HEAD['file']).stat().st_size != HEAD['bytes']:
                raise ValueError('Invalid piano model size')
        except (OSError, ValueError, TypeError) as error:
            raise ValueError('The native piano model is missing or damaged. Reinstall the complete Mac app.') from error

    def _mask(self, features, event):
        latent = features
        for index, name in enumerate(['front', *[f'block{i}' for i in range(12)]]):
            latent = self._graph(MODELS[name], latent, event)
            self.block_progress((index + 1) / 14)
        shared_directory = self.directory
        try:
            self.directory = self.piano_directory
            mask = self._graph(HEAD, latent, event)
        finally:
            self.directory = shared_directory
        self.block_progress(1)
        return mask

    def _features(self, audio):
        return stft_bands_last(audio, FFT, HOP)

    def _chunk(self, audio, event):
        masked = self._masked_spectrum(self._features(audio), event)
        return self._reconstruct(audio, masked, event)

    def _masked_spectrum(self, features, event):
        mask = self._mask(features, event)
        check_cancel(event)
        if mask.shape != (1, 1, 2050, 1723, 2) or not np.isfinite(mask).all():
            raise ValueError('The piano model returned an invalid complex mask.')
        masked = apply_complex_mask(features[0], mask[0, 0])
        masked[:2] = 0
        return masked

    def _reconstruct(self, audio, masked, event, executor=None):
        check_cancel(event)
        piano = istft_bands_last(masked, 2, FFT, HOP, SEGMENT, executor)
        return piano_and_backing(audio, piano)
