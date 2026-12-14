"""Optional Rust beam decoder for the Apple Silicon Practice app."""
import ctypes
from functools import lru_cache
import os
from pathlib import Path
import sys

import numpy as np

from .structured import _sequence_step


BEAM = 20


@lru_cache(maxsize=1)
def _decoder():
    # Only load the library next to this module. Source runs without a built
    # library keep using NumPy. The Linux build is for differential tests.
    suffix = 'dylib' if sys.platform == 'darwin' else 'so'
    path = Path(__file__).with_name('libblaze_chords.' + suffix)
    try:
        decode = ctypes.CDLL(str(path.resolve())).blaze_chords_v1
    except (OSError, AttributeError):
        if os.environ.get('BLAZE_REQUIRE_NATIVE_CHORDS') == '1':
            raise
        return None

    def array(dtype, ndim, writable=False):
        flags = 'C_CONTIGUOUS,ALIGNED' + (',WRITEABLE' if writable else '')
        return np.ctypeslib.ndpointer(dtype=dtype, ndim=ndim, flags=flags)

    decode.argtypes = [ctypes.c_size_t, ctypes.c_size_t, array(np.float32, 2),
                       array(np.intp, 2), array(np.float32, 1), array(np.int32, 2, True),
                       array(np.uint8, 2, True), array(np.float64, 1, True)]
    decode.restype = ctypes.c_ssize_t
    return decode


@lru_cache(maxsize=1)
def _candidate_selector():
    """Load the companion bounded top-k selector from the same library."""
    _decoder()
    suffix = 'dylib' if sys.platform == 'darwin' else 'so'
    path = Path(__file__).with_name('libblaze_chords.' + suffix)
    try:
        select = ctypes.CDLL(str(path.resolve())).blaze_top_candidates_v1
    except (OSError, AttributeError):
        if os.environ.get('BLAZE_REQUIRE_NATIVE_CHORDS') == '1':
            raise
        return None

    def array(dtype, ndim, writable=False):
        flags = 'C_CONTIGUOUS,ALIGNED' + (',WRITEABLE' if writable else '')
        return np.ctypeslib.ndpointer(dtype=dtype, ndim=ndim, flags=flags)

    select.argtypes = [ctypes.c_size_t, ctypes.c_size_t, array(np.float32, 2),
                       array(np.intp, 2, True), array(np.uint8, 1, True)]
    select.restype = ctypes.c_ssize_t
    return select


def available():
    # A source checkout may still have the older decoder-only library.
    # Use the portable path unless both entry points are present.
    return _decoder() is not None and _candidate_selector() is not None


def top_candidates(scores, beam=BEAM):
    """Return exact top-k indices, using NumPy for cutoff ties/nonfinite rows."""
    select = _candidate_selector()
    if select is None:
        raise RuntimeError('The native chord candidate selector is unavailable.')
    if (scores.ndim != 2 or scores.dtype != np.float32 or
            not 1 <= len(scores) <= 128 or not 1 <= scores.shape[1] <= np.iinfo(np.int32).max or
            beam != BEAM):
        raise ValueError('Invalid chord candidate matrix.')
    width = min(beam, scores.shape[1])
    candidates = np.empty((len(scores), width), dtype=np.intp)
    ambiguous = np.empty(len(scores), dtype=np.uint8)
    if select(len(scores), scores.shape[1], scores, candidates, ambiguous) != 0:
        raise ValueError('The native chord candidate selector rejected its input.')
    for frame in np.flatnonzero(ambiguous):
        candidates[frame] = np.argpartition(scores[frame], -width)[-width:]
    return candidates


def decode_blocks(blocks, penalties, check):
    """Consume bounded score blocks, retaining only beam history for traceback."""
    decode = _decoder()
    if decode is None:
        raise RuntimeError('The native chord decoder is unavailable.')
    if penalties.ndim != 1 or penalties.dtype != np.float32:
        raise ValueError('Invalid chord change penalties.')
    count = len(penalties)
    vocabulary = None
    offset = 0
    for rows, tops in blocks:
        check()
        if rows.ndim != 2 or rows.dtype != np.float32 or not 1 <= len(rows) <= 128:
            raise ValueError('Invalid chord score block.')
        if vocabulary is None:
            vocabulary = rows.shape[1]
            if not 1 <= vocabulary <= np.iinfo(np.int32).max:
                raise ValueError('Invalid chord vocabulary.')
            width = min(BEAM, vocabulary)
            history = np.full((count + 1, width), -1, dtype=np.int32)
            parents = np.zeros((count, width), dtype=np.uint8)
            scores = np.zeros(width, dtype=np.float64)
            lookup = np.full(vocabulary, -2, dtype=np.int32)
            ranks = np.arange(width, dtype=np.int32)
        block_start = offset
        end = block_start + len(rows)
        if (rows.shape[1] != vocabulary or end > count or tops.shape != (len(rows), width)
                or tops.dtype != np.intp):
            raise ValueError('Inconsistent chord block dimensions.')
        while offset < end:
            start = offset - block_start
            advanced = decode(end - offset, vocabulary, rows[start:], tops[start:],
                              penalties[offset:end], history[offset:end + 1], parents[offset:end], scores)
            if not 0 <= advanced <= end - offset:
                raise ValueError('Invalid chord candidates.')
            offset += advanced
            if offset < end:
                # Preserve NumPy's exact argsort ordering at a tied beam boundary.
                # Resume the Rust loop from this row's resolved state.
                row = start + advanced
                previous = history[offset] if offset else history[0, :0]
                ids, values, links = _sequence_step(rows[row], tops[row], previous, scores,
                                                   penalties[offset], lookup, ranks)
                history[offset + 1] = ids
                scores[:] = values
                if offset:
                    parents[offset] = links
                offset += 1
    if offset != count:
        raise ValueError('Incomplete chord sequence.')
    path = np.empty(count, dtype=np.int32)
    if count:
        cursor = int(np.argmax(scores))
        for t in range(count - 1, -1, -1):
            path[t] = history[t + 1, cursor]
            cursor = int(parents[t, cursor])
        if os.environ.get('BLAZE_REQUIRE_NATIVE_CHORDS') == '1':
            print('BLAZE_CHORD_DECODER rust', flush=True)
    return path
