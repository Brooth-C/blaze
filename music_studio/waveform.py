"""Bounded, real stereo envelopes for the local Mac arrangement view.

The display decoder never loads a recording into RAM. It writes a bounded,
low-rate temporary stream, then reduces that stream into at most 8,192 pairs
per channel. The low decode rate describes the envelope, not the source audio.
"""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import struct
import tempfile
import threading
import time
import wave

import numpy as np

DECODE_RATE = 4000
MAX_SECONDS = 7200
MAX_BYTES = 2 * 1024 ** 3
MAX_PEAKS = 8192
DECODE_TIMEOUT = 90
DISK_RESERVE = 128 * 1024 ** 2


def source_format(source):
    """Read actual RIFF format metadata without mistaking preview rate for it."""
    with Path(source).open('rb') as stream:
        header = stream.read(65536)
    if header[:4] != b'RIFF' or header[8:12] != b'WAVE':
        return {}
    offset = 12
    while offset + 8 <= len(header):
        tag, length = header[offset:offset + 4], struct.unpack_from('<I', header, offset + 4)[0]
        if tag == b'fmt ' and length >= 16 and offset + 24 <= len(header):
            encoding, channels, rate, _, _, bits = struct.unpack_from('<HHIIHH', header, offset + 8)
            if encoding == 65534 and length >= 40 and offset + 48 <= len(header):
                encoding = struct.unpack_from('<H', header, offset + 32)[0]
            if encoding in (1, 3) and 1 <= channels <= 64 and 1 <= rate <= 768000 and 1 <= bits <= 64:
                return {'sourceSampleRate': rate, 'sourceChannels': channels, 'sourceBits': bits,
                        'sourceEncoding': 'float' if encoding == 3 else 'pcm'}
            return {}
        offset += 8 + length + length % 2
    return {}


def _preview_chords(stereo, check):
    """Conservative, display-only triads from the waveform's existing 4 kHz PCM."""
    # Never store this sketch as an analysis. It has no rhythm, key, extensions
    # or model confidence. Skip long recordings to bound work on the open path.
    hop, width = DECODE_RATE // 4, 2048
    if len(stereo) < width or len(stereo) > DECODE_RATE * 600:
        return []
    signal = np.add(stereo[:, 0], stereo[:, 1], dtype=np.float64)
    signal *= .5
    return _preview_signal(signal, check, DECODE_RATE, hop, width)


def _preview_signal(signal, check, rate, hop, width):
    from .chords import ROOTS
    if len(signal) < width:
        return []
    lo = round(70 * width / rate)
    hi = min(width//2, round(1200 * width / rate) + 1)
    padded = np.pad(signal, (width//2-hop//2, width//2+hop//2))
    frames = np.lib.stride_tricks.sliding_window_view(padded, width)[::hop]
    frames = frames[:(len(signal)+hop-1)//hop]
    window = np.hanning(width)
    triads = (np.arange(12)[:, None, None] + np.array([[0, 4, 7], [0, 3, 7]])) % 12
    triads = triads.reshape(24, 3)
    labels = []
    for start in range(0, len(frames), 96):
        check()
        chunk = frames[start:start+96]
        magnitude = np.abs(np.fft.rfft(chunk * window, axis=1))
        # Assign local peaks to pitch classes with sub-bin interpolation.
        left, mid, right = magnitude[:, lo-1:hi-1], magnitude[:, lo:hi], magnitude[:, lo+1:hi+1]
        rows, bins = np.nonzero((mid > left) & (mid >= right) &
                                (mid > .08 * mid.max(axis=1, keepdims=True)))
        a, b, c = left[rows, bins], mid[rows, bins], right[rows, bins]
        hz = (bins + lo + .5 * (a-c)/(a-2*b+c)) * (rate/width)
        pitch = np.rint(69 + 12*np.log2(hz/440)).astype(int) % 12
        chroma = np.zeros((len(chunk), 12))
        np.maximum.at(chroma, (rows, pitch), b)
        chroma /= np.maximum(chroma.sum(axis=1, keepdims=True), 1e-10)
        support = chroma[:, triads]
        scores = support.sum(axis=2)
        best = scores.argmax(axis=1)
        winner = scores[np.arange(len(chunk)), best]
        runner_up = np.partition(scores, -2, axis=1)[:, -2]
        # Require all three tones, separation from the next chord, and
        # agreement in adjacent frames. Ambiguous passages stay blank.
        # The FFT also hears adjacent frames. Require sound inside this
        # interval to avoid extending a chord across a rest.
        middle = chunk[:, width//2-hop//4:width//2+hop//4]
        confident = ((np.max(np.abs(middle), axis=1) > 1e-4) & (winner > .62) &
                     (winner-runner_up > .08) &
                     (support[np.arange(len(chunk)), best].min(axis=1) > .09))
        labels.extend(np.where(confident, best, -1).tolist())

    events = []
    first = 0
    for end in range(1, len(labels)+1):
        label = labels[first]
        if end < len(labels) and labels[end] == label:
            continue
        if label >= 0 and end-first >= 2:
            events.append({'start': first*hop / rate,
                           'end': min(len(signal), end*hop) / rate,
                           'chord': ROOTS[label//2] + (':min' if label % 2 else ':maj')})
        first = end
    return events


class StaleWaveform(ValueError):
    """The selected recording or separation changed while preparing its view."""


class WaveformBusy(ValueError):
    """Another two waveform requests are already being decoded."""


def selection(studio, revision, job_id='', stem=''):
    """Capture only the current source or a completed stem owned by its session."""
    with studio.lock:
        if revision != str(studio.source_revision):
            raise StaleWaveform('The selected recording changed. Reload its waveform.')
        selected = studio.source
        if selected is None:
            raise ValueError('Open a recording to view its waveform.')
        manager = studio.stems
        owned_job = manager.selected_job() if manager else ''
        if job_id or stem:
            if not job_id or not stem or job_id != owned_job:
                raise ValueError('Choose a stem from the selected recording.')
            source = manager.file(job_id, stem)
        else:
            source = selected
        captured_revision = studio.source_revision
        # Session entries are immutable after completion. Validate their identity
        # in memory: this callback also runs for every envelope bin, so resolving
        # every saved path here would multiply filesystem work by thousands.
        registered = manager.sessions.get(job_id) if job_id else None
        session_count = len(manager.sessions) if job_id else 0

    def valid():
        with studio.lock:
            if studio.source_revision != captured_revision or studio.source != selected:
                return False
            if job_id:
                return (studio.stems is manager and len(manager.sessions) == session_count and
                        manager.sessions.get(job_id) is registered and
                        registered['files'].get(stem) == source)
            return True

    return source, valid, owned_job


def _direct_wave(source, check):
    """Read bounded PCM blocks once for stereo peaks, Quick audio and SHA-256."""
    from .quick_chords import _reduce_wave
    with source.open('rb') as stream:
        try:
            reader = wave.open(stream, 'rb')
        except (EOFError, wave.Error):
            return None
        with reader:
            channels, width, rate, frames = reader.getparams()[:4]
            if (channels not in (1, 2) or width != 2 or not 8000 <= rate <= 96000
                    or not 0 < frames <= rate * min(MAX_SECONDS, 600)):
                return None
            # wave leaves the stream at the first sample, including when
            # metadata precedes the data chunk. Include all metadata in the hash.
            header = stream.tell()
            if header > 65536:
                return None
            stream.seek(0)
            digest = hashlib.sha256(stream.read(header))
            count = min(frames, MAX_PEAKS)
            edges = np.arange(count+1, dtype=np.int64)*frames//count
            lows = np.full((channels, count), 32767, dtype=np.int16)
            highs = np.full_like(lows, -32768)

            def accumulate(start, data):
                samples = np.frombuffer(data, dtype='<i2').reshape(-1, channels).T.copy()
                first = edges.searchsorted(start, side='right') - 1
                end = edges.searchsorted(start + samples.shape[1])
                offsets = edges[first:end] - start
                offsets[0] = 0
                # A bin crossing a filter block boundary contributes twice.
                for op, peaks in ((np.minimum, lows), (np.maximum, highs)):
                    target = peaks[:, first:end]
                    op(target, op.reduceat(samples, offsets, axis=1), out=target)

            # One block in flight keeps memory bounded and overlaps the
            # reduction with the filter without changing summation order.
            pending = ()
            with ThreadPoolExecutor(max_workers=2) as pool:
                def consume(start, data):
                    nonlocal pending
                    for job in pending:
                        job.result()
                    pending = (pool.submit(digest.update, data), pool.submit(accumulate, start, data))

                audio = _reduce_wave(reader, check, consume)
                for job in pending:
                    job.result()
            while tail := stream.read(1024*1024):
                check()
                digest.update(tail)
            signal, hz, duration = audio
            signal.flags.writeable = False
            preview = _preview_signal(signal, check, hz, round(hz/4), 1024)
            peaks = np.stack((lows, highs), axis=-1) / 32768.
            if channels == 1:
                peaks = np.repeat(peaks, 2, axis=0)
            return dict(sourceSampleRate=rate, sourceChannels=channels, sourceBits=16,
                        sourceEncoding='pcm', duration=duration, decodeRate=rate,
                        channels=2, peaks=np.round(peaks, 6).tolist(), chordPreview=preview,
                        _prepared=(digest.hexdigest(), audio))


class _ExtraOutputUnavailable(Exception):
    pass


class Waveforms:
    def __init__(self, ffmpeg):
        self.ffmpeg = str(ffmpeg)
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)
        self.closed = threading.Event()
        self._prepared = None

    def latest_pcm(self):
        """Snapshot immutable audio. The caller must verify the digest before use."""
        with self.lock:
            return self._prepared

    def prepared_pcm(self, checksum):
        """One private recording, matched to the freshly pinned source bytes."""
        with self.lock:
            if self._prepared is not None and self._prepared[0] == checksum:
                return self._prepared
            return None

    def close(self):
        self.closed.set()
        with self.lock:
            self.cache.clear()
            self._prepared = None

    def _check(self, valid):
        if self.closed.is_set() or not valid():
            raise StaleWaveform('The selected recording changed. Reload its waveform.')

    def get(self, source, valid=lambda: True):
        self._check(valid)
        try:
            path = Path(source)
            stat = path.stat()
            if not path.is_file() or not 0 < stat.st_size <= MAX_BYTES:
                raise ValueError
            identity = (str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        except (OSError, TypeError, ValueError):
            raise ValueError('Choose a readable local recording smaller than 2 GB.') from None
        with self.lock:
            cached = self.cache.get(identity)
            if cached is not None:
                self.cache.move_to_end(identity)
        if cached is not None:
            self._check(valid)
            return dict(cached)
        if not self.slots.acquire(blocking=False):
            raise WaveformBusy('Waveforms are still loading. Try again shortly.')
        try:
            value = self._decode(path, valid)
            self._check(valid)
            final = path.stat()
            if (final.st_dev, final.st_ino, final.st_size, final.st_mtime_ns, final.st_ctime_ns) != identity[1:]:
                raise StaleWaveform('The recording changed. Reload its waveform.')
            # Remove the private samples before populating the public cache.
            prepared = value.pop('_prepared', None)
            with self.lock:
                if self.closed.is_set():
                    raise StaleWaveform('The recording is no longer open.')
                self._prepared = prepared
                self.cache[identity] = value
                self.cache.move_to_end(identity)
                while len(self.cache) > 12:
                    self.cache.popitem(last=False)
            return dict(value)
        except OSError:
            self._check(valid)
            raise ValueError('This recording could not be read for its waveform.') from None
        finally:
            self.slots.release()

    def _decode(self, source, valid):
        if source.suffix.lower() == '.wav' and source.stat().st_size <= 64 * 1024**2:
            direct = _direct_wave(source, lambda: self._check(valid))
            if direct is not None:
                return direct
        # Decode compressed audio once. Keep at most ten minutes (2.65 MB)
        # of signed mono samples. No chord analysis is needed to fill this slot.
        if (os.name == 'posix' and source.suffix.lower() in
                {'.m4a', '.mp3', '.aac', '.mp4', '.ogg', '.opus', '.webm', '.mov', '.flac'}
                and source.stat().st_size <= 64 * 1024**2):
            from .quick_chords import MONO_RATE
            try:
                with tempfile.TemporaryFile(prefix='blaze-mono-') as mono:
                    value = self._decode_stream(source, valid, mono)
                    size = mono.tell()
                    if 0 < size <= MONO_RATE * 2 * 600 and not size % 2:
                        self._check(valid)
                        with source.open('rb') as stream:
                            checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
                        mono.seek(0)
                        value['_prepared'] = (checksum, mono.read(size))
                    return value
            except (OSError, _ExtraOutputUnavailable):
                # Playback and the normal Quick decoder remain independent of
                # optional descriptor passing in the bundled media tool.
                self._check(valid)
        return self._decode_stream(source, valid)

    def _decode_stream(self, source, valid, mono=None):
        with tempfile.TemporaryFile(prefix='blaze-waveform-') as decoded:
            if shutil.disk_usage(tempfile.gettempdir()).free < DISK_RESERVE:
                raise ValueError('Free some disk space before loading the waveform.')
            command = [self.ffmpeg, '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                       '-threads', '1', '-filter_threads', '1', '-i', str(source),
                       '-map', '0:a:0', '-vn', '-t', str(MAX_SECONDS + 1), '-ac', '2',
                       '-ar', str(DECODE_RATE), '-c:a', 'pcm_f32le', '-f', 'f32le', 'pipe:1']
            extra = {}
            if mono is not None:
                from .quick_chords import mono_output
                # Only the display stream needs a short resampling filter.
                # The separately mapped chord stream retains its exact filter.
                command[-1:-1] = ['-af', f'aresample={DECODE_RATE}:filter_size=12']
                fd = mono.fileno()
                command.extend(mono_output(601, f'pipe:{fd}'))
                extra['pass_fds'] = (fd,)
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=decoded,
                                       stderr=subprocess.DEVNULL, **extra)
            deadline = time.monotonic() + DECODE_TIMEOUT
            try:
                while process.poll() is None:
                    self._check(valid)
                    if time.monotonic() > deadline:
                        raise ValueError('Loading the waveform took too long. Try a shorter recording.')
                    if decoded.tell() > (MAX_SECONDS + 1) * DECODE_RATE * 8:
                        raise ValueError('Choose a recording up to two hours long.')
                    if shutil.disk_usage(tempfile.gettempdir()).free < DISK_RESERVE:
                        raise ValueError('Free some disk space before loading the waveform.')
                    # Wake as soon as the decoder exits instead of always
                    # paying the rest of a polling interval on short songs.
                    try:
                        process.wait(timeout=.025)
                    except subprocess.TimeoutExpired:
                        pass
                self._check(valid)
                if process.returncode:
                    if mono is not None:
                        raise _ExtraOutputUnavailable()
                    raise ValueError('This recording has no readable audio track.')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=2)
            size = decoded.tell()
            if not size or size % 8:
                raise ValueError('This recording has no readable audio track.')
            frames = size // 8
            if frames > MAX_SECONDS * DECODE_RATE:
                raise ValueError('Choose a recording up to two hours long.')
            count = min(MAX_PEAKS, frames)
            # Reduce hundreds of envelope bins per call instead of reading
            # the temporary file 8,192 times. Keep identical bin boundaries.
            samples = np.memmap(decoded, mode='r', dtype='<f4', shape=(frames, 2))
            try:
                peaks = np.empty((2, count, 2), dtype=np.float64)
                boundaries = np.arange(count+1, dtype=np.int64)*frames//count
                for i in range(0, count, 256):
                    self._check(valid)
                    stop = min(count, i+256)
                    block = samples[boundaries[i]:boundaries[stop]]
                    if not np.isfinite(block).all():
                        raise ValueError('This recording contains invalid audio samples.')
                    starts = boundaries[i:stop]-boundaries[i]
                    peaks[:, i:stop, 0] = np.minimum.reduceat(block, starts, axis=0).T
                    peaks[:, i:stop, 1] = np.maximum.reduceat(block, starts, axis=0).T
                del block
                preview = _preview_chords(samples, lambda: self._check(valid))
            finally:
                del samples
            return dict(source_format(source), duration=frames / DECODE_RATE, decodeRate=DECODE_RATE,
                        channels=2, peaks=np.round(peaks, 6).tolist(), chordPreview=preview)
