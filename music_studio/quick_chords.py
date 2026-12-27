"""Local, chord-only recognition for Mac Practice. No training or remote model."""
import hashlib
import math
import subprocess
import time
import wave

import numpy as np

from .chords import INTERVALS, ROOTS, estimate_key
from .engine import Analyzer, MAX_SECONDS


class QuickBundle:
    """Separate identities keep manual edits and the neural cache independent."""
    structured = None
    engine_version = 'quick1'
    metadata = {'name': 'Quick chords', 'version': '1',
                'sha256': hashlib.sha256(b'blaze-quick-harmony-1').hexdigest()}
    manifest = {'frontend': {'sha256': hashlib.sha256(b'blaze-quick-pcm-1').hexdigest()}}


# No assumptions about key, meter or beat spacing.
_QUALITIES = ('maj', 'min', 'dim', 'sus2', 'sus4', '7', 'maj7', 'min7')
_LABELS = tuple(root + ':' + q for q in _QUALITIES for root in ROOTS)
_TONES = np.array([[(root + interval) % 12 for interval in INTERVALS[q][:3]]
                   for q in _QUALITIES for root in range(12)])
_SEVENTHS = np.array([(root + INTERVALS[q][3]) % 12
                      for q in _QUALITIES if len(INTERVALS[q]) == 4 for root in range(12)])
_WIDTH = 1024
_WINDOW = np.hanning(_WIDTH)
_FPS = 8


def _pcm_wave(path, check):
    """Downsample common 16-bit PCM files directly, with a low-pass filter."""
    try:
        reader = wave.open(str(path), 'rb')
    except (EOFError, wave.Error):
        return None
    with reader:
        channels, width, rate, size = reader.getparams()[:4]
        if channels not in (1, 2) or width != 2 or not 8000 <= rate <= 96000:
            return None
        if not size or size > MAX_SECONDS * rate:
            raise ValueError('Choose a nonempty recording up to two hours long.')
        return _reduce_wave(reader, check)


def _reduce_wave(reader, check, consume=None):
    """Feed optional envelope work from the very same blocks as the FIR."""
    channels, _, rate, size = reader.getparams()[:4]
    step = round(rate / 2205)
    # Keep a filter halo across reads. The centre of the low-pass kernel
    # is aligned with the first input frame in each decimation interval.
    kernel = np.hanning(4 * step + 1)
    weights = np.repeat(kernel / (32768 * channels * kernel.sum()), channels).astype(np.float32)
    stride = channels * step
    block = step * 32768
    output = np.empty((size+step-1)//step, dtype=np.float32)
    # Carry the previous filter window in the same allocation. Read-only
    # raw blocks stay available to the parallel digest and peak workers.
    buffer = np.empty(min(block, size)*channels + 6*stride, dtype=np.float32)
    halo = 2 * stride
    buffer[:halo] = 0
    offset = 0
    for start in range(0, size, block):
        check()
        count = min(block, size-start)
        data = reader.readframes(count)
        if len(data) != count * channels * 2:
            raise ValueError('The WAV file is incomplete.')
        if consume is not None:
            consume(start, data)
        end = halo + count*channels
        buffer[halo:end] = np.frombuffer(data, dtype='<i2')
        if start + count == size:
            buffer[end:end+2*stride] = 0
            end += 2*stride
        samples = buffer[:end]
        windows = np.lib.stride_tricks.sliding_window_view(samples, len(weights))[::stride]
        np.einsum('ij,j->i', windows, weights, dtype=np.float32, out=output[offset:offset+len(windows)])
        offset += len(windows)
        if start + count < size:
            tail = samples[len(windows)*stride:]
            halo = len(tail)
            buffer[:halo] = tail
    if offset != len(output):
        raise ValueError('Incomplete waveform conversion.')
    return output, rate / step, size / rate


def _classify(frames, rate):
    """Score pitch templates, preferring low roots and well-supported sevenths."""
    magnitude = np.abs(np.fft.rfft(frames * _WINDOW, axis=1))
    lo, hi = math.ceil(45 * _WIDTH/rate), math.floor(960 * _WIDTH/rate)
    mid = magnitude[:, lo:hi]
    left, right = magnitude[:, lo-1:hi-1], magnitude[:, lo+1:hi+1]
    rows, bins = np.nonzero((mid > left) & (mid >= right) &
                            (mid > .09 * mid.max(axis=1, keepdims=True)))
    a, b, c = left[rows, bins], mid[rows, bins], right[rows, bins]
    hz = (bins + lo + .5 * (a-c)/(a-2*b+c)) * (rate/_WIDTH)
    notes = np.rint(69 + 12*np.log2(hz/440)).astype(int) % 12
    chroma = np.zeros((len(frames), 12))
    np.maximum.at(chroma, (rows, notes), b)
    chroma /= np.maximum(chroma.sum(axis=1, keepdims=True), 1e-12)
    bass = np.zeros_like(chroma)
    first = np.flatnonzero(np.diff(rows, prepend=-1))
    bass[rows[first], notes[first]] = .045
    root, third, fifth = (chroma[:, indexes] for indexes in _TONES.T)
    scores = root + third + fifth + np.tile(bass, (1, len(_QUALITIES)))
    scores[(root < .085) | (third < .075) | (fifth < .06)] = 0
    extra = chroma[:, _SEVENTHS]
    extension = scores[:, -len(_SEVENTHS):]
    supported = (extension > 0) & (extra >= .115)
    extension += extra - .115
    extension[~supported] = 0
    best = scores.argmax(axis=1)
    support = scores[np.arange(len(best)), best]
    best[support < .61] = -1
    centre = _WIDTH//2
    energy = np.max(np.abs(frames[:, centre-64:centre+64]), axis=1)
    best[energy < 1e-4] = -2
    return best


def timeline(signal, rate, duration, check):
    """Create a complete, non-overlapping chord timeline, including rests."""
    if duration < .25:
        raise ValueError('Choose a recording at least a quarter second long.')
    count = math.ceil(duration * _FPS)
    labels = np.empty(count, dtype=int)
    padded = np.pad(signal, _WIDTH//2 + math.ceil(rate/_FPS))
    windows = np.lib.stride_tricks.sliding_window_view(padded, _WIDTH)
    for start in range(0, count, 192):
        check()
        stop = min(start+192, count)
        centres = np.minimum((np.arange(start, stop)+.5)/_FPS, duration)
        indices = np.rint(centres*rate).astype(int) + math.ceil(rate/_FPS)
        labels[start:stop] = _classify(windows[indices], rate)
    # Reject one-frame flicker but keep rests, even at a phrase boundary.
    middle = labels[1:-1]
    previous, following = labels[:-2], labels[2:]
    flicker = (previous != middle) & (following != middle) & (middle != -2)
    middle[flicker] = np.where(previous[flicker] >= 0, previous[flicker], following[flicker])
    boundaries = np.flatnonzero(np.diff(labels)) + 1
    events = []
    first = 0
    for end in [*boundaries.tolist(), count]:
        index = labels[first]
        label = 'N' if index == -2 else 'X' if index == -1 else _LABELS[index]
        events.append({'start': first/_FPS, 'end': min(end/_FPS, duration), 'chord': label,
                       'model_score': None, 'edited': False})
        first = end
    return events


MONO_RATE = 2205


def mono_output(seconds, destination):
    """Match the sample clock whether decoding alone or with the waveform."""
    return ['-map', '0:a:0', '-vn', '-sn', '-dn', '-t', str(seconds),
            '-af', 'aresample=async=1:first_pts=0', '-ac', '1', '-ar', str(MONO_RATE),
            '-c:a', 'pcm_s16le', '-f', 's16le', destination]


def _mono_samples(data):
    return np.frombuffer(data, dtype='<i2').astype(np.float32)/32768., MONO_RATE, len(data)/(2*MONO_RATE)


class QuickAnalyzer(Analyzer):

    def _decode(self, path):
        pcm = _pcm_wave(path, self.check)
        if pcm is not None:
            return pcm
        self.check()
        command = [self.ffmpeg, '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                   '-threads', '2', '-i', str(path), *mono_output(MAX_SECONDS+1, 'pipe:1')]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL) as process:
            self.process = process
            try:
                self.check()
                data, _ = process.communicate(timeout=90)
                self.check()
            except BaseException as error:
                process.kill()
                if isinstance(error, subprocess.TimeoutExpired):
                    raise ValueError('Decoding took too long. Try a shorter recording.') from error
                raise
            finally:
                self.process = None
        if process.returncode or not data or len(data) % 2:
            raise ValueError('Could not read the audio track.')
        if len(data) > 2 * MAX_SECONDS * MONO_RATE:
            raise ValueError('Choose a recording up to two hours long.')
        return _mono_samples(data)

    def analyze(self, source, progress=lambda message: None):
        started = time.perf_counter()
        checksum = self._source_digest(source)
        progress('Finding chords…')
        return self._result(source, checksum, self._decode(source), started)

    def analyze_prepared(self, source, checksum, prepared, progress):
        """The worker has just hashed the open file. Never reopen it by name."""
        started = time.perf_counter()
        self.check()
        if prepared[0] != checksum:
            raise ValueError('The prepared samples belong to a different recording.')
        progress('Finding chords…')
        audio = prepared[1]
        return self._result(source, checksum, _mono_samples(audio) if isinstance(audio, bytes) else audio, started)

    def _result(self, source, checksum, audio, started):
        signal, rate, duration = audio
        events = timeline(signal, rate, duration, self.check)
        self.check()
        bins = np.linspace(0, len(signal), min(len(signal), 1024), endpoint=False, dtype=int)
        return dict(schema_version=1, engine_version=self.bundle.engine_version,
                    audio_file=source.name, source_sha256=checksum, duration=duration,
                    model=dict(self.bundle.metadata, frontend_sha256=self.bundle.manifest['frontend']['sha256']),
                    waveform=np.maximum.reduceat(np.abs(signal), bins).tolist(),
                    key=estimate_key(events), chords=events, beats=[], tempo_bpm=None,
                    confidence_kind='unscored', analysis_seconds=round(time.perf_counter()-started, 3))
