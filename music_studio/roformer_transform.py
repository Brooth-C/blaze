"""torch.stft / torch.istft reimplemented in numpy, bit-for-bit in intent.

The RoFormer graphs are exported without their STFT ends (ONNX has neither
`istft` nor a complex dtype), so the caller owns the transform. These two
functions are the exact configuration the reference uses: periodic Hann,
`center=True` with reflect padding, `normalized=False`, one-sided.
"""
from __future__ import annotations

from functools import lru_cache

import numpy as np


@lru_cache(maxsize=8)
def hann_periodic(win_length: int) -> np.ndarray:
    """torch.hann_window(win_length, periodic=True)."""
    return 0.5 * (1.0 - np.cos(2.0 * np.pi * np.arange(win_length) / win_length))


def _stft_frames(audio: np.ndarray, n_fft: int, hop_length: int) -> np.ndarray:
    """Compute in NumPy's native [channel, frame, frequency] FFT layout."""
    window = hann_periodic(n_fft)
    padded = np.pad(audio, ((0, 0), (n_fft // 2, n_fft // 2)), mode="reflect")
    frames = np.lib.stride_tricks.sliding_window_view(padded, n_fft, axis=1)[:, ::hop_length, :]
    return np.fft.rfft(frames * window, axis=2)


def stft(audio: np.ndarray, n_fft: int, hop_length: int) -> np.ndarray:
    """[C, N] real -> contiguous [C, n_fft//2+1, T] complex."""
    return np.ascontiguousarray(_stft_frames(audio, n_fft, hop_length).transpose(0, 2, 1))


def _overlap_add(frames: np.ndarray, hop_length: int, out_length: int) -> np.ndarray:
    """frames [n_fft, T] -> signal [out_length], summed at hop stride."""
    n_fft, n_frames = frames.shape
    signal = np.zeros(out_length)
    for t in range(n_frames):
        start = t * hop_length
        signal[start : start + n_fft] += frames[:, t]
    return signal


@lru_cache(maxsize=4)
def overlap_envelope(n_fft: int, hop_length: int, n_frames: int) -> np.ndarray:
    """Reuse the same window normalisation across channels, stems and chunks."""
    window = hann_periodic(n_fft)
    frames = np.broadcast_to((window**2)[:, None], (n_fft, n_frames))
    envelope = _overlap_add(frames, hop_length, n_fft + hop_length * (n_frames - 1))
    envelope.setflags(write=False)
    return envelope


def istft(spec: np.ndarray, n_fft: int, hop_length: int, length: int) -> np.ndarray:
    """[n_fft//2+1, T] complex -> [length] real (WOLA, center padding removed)."""
    window = hann_periodic(n_fft)
    n_frames = spec.shape[1]
    expected = n_fft + hop_length * (n_frames - 1)
    signal = np.zeros(expected)
    # Keep FFT temporaries bounded, while adding frames in the exact original
    # order. Summing groups first would change floating-point overlap results.
    for first in range(0, n_frames, 256):
        frames = np.fft.irfft(spec[:, first:first+256], n=n_fft, axis=0) * window[:, None]
        if n_fft % hop_length == 0:
            # Earlier frames contribute higher window offsets at the same sample.
            width = frames.shape[1] * hop_length
            for part in range(n_fft - hop_length, -1, -hop_length):
                start = first * hop_length + part
                target = signal[start:start + width].reshape(-1, hop_length)
                target += frames[part:part + hop_length].T
        else:
            for index in range(frames.shape[1]):
                offset = (first + index) * hop_length
                signal[offset:offset + n_fft] += frames[:, index]
    envelope = overlap_envelope(n_fft, hop_length, n_frames)
    # Slice BEFORE dividing: the first and last n_fft/2 samples have partial
    # window coverage (the envelope is exactly 0 at sample 0 for a periodic
    # Hann), and those are precisely the samples `center=True` throws away.
    start = n_fft // 2
    stop = min(start + length, expected)
    out = signal[start:stop] / envelope[start:stop]
    if out.size < length:  # torch zero-pads when `length` runs past the signal
        out = np.pad(out, (0, length - out.size))
    return out


def stft_bands_last(audio: np.ndarray, n_fft: int, hop_length: int, *, frame_major=False) -> np.ndarray:
    """[C, N] -> [1, (F*C), T, 2] float32 -- the graph's `spec` input layout.

    Mirrors the reference's `rearrange(spec, 'b s f t c -> b (f s) t c')`:
    channel is the FASTEST-varying axis, interleaved inside frequency.
    """
    # Pack directly from FFT layout; copying a complex128 frequency-first
    # spectrogram would create a full-size temporary just before this packing.
    window = hann_periodic(n_fft)
    padded = np.pad(audio, ((0, 0), (n_fft // 2, n_fft // 2)), mode="reflect")
    windows = np.lib.stride_tricks.sliding_window_view(padded, n_fft, axis=1)[:, ::hop_length, :]
    # A complex64 view casts real and imaginary parts together into the final
    # float32 buffer, preserving the graph's interleaved component layout.
    channels, frames, _ = windows.shape
    frequencies = n_fft // 2 + 1
    # MLX consumes and emits one contiguous row per frame. Keep the same
    # logical axes for all callers, including the frequency-major ONNX path.
    if frame_major:
        packed = np.empty((1, frames, frequencies * channels, 2), dtype=np.float32).swapaxes(1, 2)
    else:
        packed = np.empty((1, frequencies * channels, frames, 2), dtype=np.float32)
    view = packed.view(np.complex64).reshape(frequencies, channels, frames)
    # Bound windowed audio and complex128 FFT temporaries independently of
    # chunk duration. Each frame keeps the original FFT and rounding path.
    for start in range(0, frames, 256):
        spec = np.fft.rfft(windows[:, start:start+256] * window, axis=2)
        view[:, :, start:start+256] = spec.transpose(2, 0, 1)
    return packed


def istft_bands_last(
    spec: np.ndarray, channels: int, n_fft: int, hop_length: int, length: int, executor=None
) -> np.ndarray:
    """[(F*C), T, 2] float -> [C, length] real. Inverse of `stft_bands_last`."""
    n_freqs = spec.shape[0] // channels
    per_channel = spec.reshape(n_freqs, channels, spec.shape[1], 2).transpose(1, 0, 2, 3)
    # The models already emit adjacent native float32 real/imaginary pairs.
    # Borrow those bytes directly during reconstruction to avoid allocating a
    # second full complex spectrogram while separation and chords run together.
    if per_channel.dtype == np.float32 and per_channel.strides[-1] == per_channel.itemsize:
        complex_spec = per_channel.view(np.complex64)[..., 0]
    else:
        complex_spec = per_channel[..., 0] + 1j * per_channel[..., 1]
    if executor is not None and channels == 2:
        # Share the immutable window normalization from the first stereo pair.
        overlap_envelope(n_fft, hop_length, complex_spec.shape[-1])
        right = executor.submit(istft, complex_spec[1], n_fft, hop_length, length)
        left = istft(complex_spec[0], n_fft, hop_length, length)
        return np.stack((left, right.result()))
    return np.stack(
        [istft(complex_spec[c], n_fft, hop_length, length) for c in range(channels)]
    )
