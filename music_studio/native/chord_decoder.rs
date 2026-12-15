//! Bounded beam Viterbi for Blaze's 20-candidate chord ensemble.
//! No model state or allocations cross the FFI boundary.
use std::slice;

const BEAM: usize = 20;

#[derive(Copy, Clone, Default)]
struct Candidate {
    label: i32,
    parent: u8,
    value: f64,
}

// The first history row contains the previous block's final beam, or -1
// sentinels at the beginning of the song. Each output row becomes the next
// input, so a block boundary does not reset the sequence.
fn advance(
    vocab: usize,
    emissions: &[f32],
    tops: &[isize],
    penalties: &[f32],
    history: &mut [i32],
    parents: &mut [u8],
    scores: &mut [f64],
) -> isize {
    let width = BEAM.min(vocab);
    let mut buffer = [Candidate::default(); 2 * BEAM];
    for (t, &penalty) in penalties.iter().enumerate() {
        let row = &emissions[t * vocab..(t + 1) * vocab];
        let previous = &history[t * width..(t + 1) * width];
        let mut len = 0;
        let mut best = 0;
        for i in 1..width {
            if scores[i] > scores[best] {
                best = i;
            }
        }
        let initial = previous[0] == -1;
        let change = if initial {
            0.0
        } else {
            scores[best] - f64::from(penalty)
        };
        if !initial {
            for (i, &label) in previous.iter().enumerate() {
                let Some(&emission) = row.get(label as usize) else {
                    return -1;
                };
                let stay = scores[i] >= change;
                buffer[len] = Candidate {
                    label,
                    parent: if stay { i } else { best } as u8,
                    value: (if stay { scores[i] } else { change }) + f64::from(emission),
                };
                len += 1;
            }
        }
        let top = &tops[t * width..(t + 1) * width];
        for (i, &id) in top.iter().enumerate() {
            let Some(&emission) = row.get(id as usize) else {
                return -1;
            };
            if top[..i].contains(&id) {
                return -1;
            }
            let label = id as i32;
            if !previous.contains(&label) {
                buffer[len] = Candidate {
                    label,
                    parent: best as u8,
                    value: change + f64::from(emission),
                };
                len += 1;
            }
        }
        let candidates = &mut buffer[..len];
        if len < width || candidates.iter().any(|c| !c.value.is_finite()) {
            return -1;
        }
        candidates.sort_unstable_by(|a, b| a.value.total_cmp(&b.value));
        let cut = len - width;
        let max = candidates[len - 1].value;
        // NumPy's unstable argsort has platform-dependent tie ordering. Only
        // ties at the cutoff or maximum can affect beam membership or argmax.
        // Leave this row uncommitted for the original NumPy step to resolve.
        if (cut > 0 && candidates[cut - 1].value == candidates[cut].value)
            || (len > 1 && candidates[len - 2].value == max)
        {
            return t as isize;
        }
        for (i, c) in candidates[cut..].iter().enumerate() {
            history[(t + 1) * width + i] = c.label;
            parents[t * width + i] = c.parent;
            scores[i] = c.value - max;
        }
    }
    penalties.len() as isize
}

/// Decode up to 128 frames. Returns the number committed, or -1 for invalid input.
///
/// # Safety
/// Callers supply aligned, contiguous, disjoint arrays. For k=min(20,vocab)
/// the buffers contain frames*vocab f32, frames*k isize, frames f32,
/// (frames+1)*k i32, frames*k u8, and k f64 respectively. All remain live
/// for this call. The last three are initialized and exclusively writable.
#[no_mangle]
pub unsafe extern "C" fn blaze_chords_v1(
    frames: usize,
    vocab: usize,
    emissions: *const f32,
    tops: *const isize,
    penalties: *const f32,
    history: *mut i32,
    parents: *mut u8,
    scores: *mut f64,
) -> isize {
    if !(1..=128).contains(&frames) || !(1..=i32::MAX as usize).contains(&vocab) {
        return -1;
    }
    let k = BEAM.min(vocab);
    // This library targets 64-bit hosts. Shapes and dtypes are checked by
    // the Python wrapper before entering this small unsafe boundary.
    unsafe {
        advance(
            vocab,
            slice::from_raw_parts(emissions, frames * vocab),
            slice::from_raw_parts(tops, frames * k),
            slice::from_raw_parts(penalties, frames),
            slice::from_raw_parts_mut(history, (frames + 1) * k),
            slice::from_raw_parts_mut(parents, frames * k),
            slice::from_raw_parts_mut(scores, k),
        )
    }
}

/// Select the highest-scoring candidates, marking rows with cutoff ties for
/// exact NumPy fallback. Returns 0 on success and -1 for invalid buffers.
///
/// # Safety
/// Buffers are aligned, contiguous and disjoint. The score matrix has
/// `frames*vocab` f32 elements, candidates has `frames*min(20,vocab)` usize
/// elements, and ambiguous has `frames` writable u8 elements.
#[no_mangle]
pub unsafe extern "C" fn blaze_top_candidates_v1(
    frames: usize,
    vocab: usize,
    scores: *const f32,
    candidates: *mut usize,
    ambiguous: *mut u8,
) -> isize {
    if !(1..=128).contains(&frames) || !(1..=i32::MAX as usize).contains(&vocab) {
        return -1;
    }
    let width = BEAM.min(vocab);
    unsafe {
        let rows = slice::from_raw_parts(scores, frames.saturating_mul(vocab));
        let chosen = slice::from_raw_parts_mut(candidates, frames.saturating_mul(width));
        let flags = slice::from_raw_parts_mut(ambiguous, frames);
        let mut partition = Vec::with_capacity(vocab);
        for frame in 0..frames {
            let row = &rows[frame * vocab..(frame + 1) * vocab];
            let destination = &mut chosen[frame * width..(frame + 1) * width];
            flags[frame] = 0;
            if width == vocab {
                for (index, output) in destination.iter_mut().enumerate() {
                    *output = index;
                }
                continue;
            }
            if row.iter().any(|score| !score.is_finite()) {
                flags[frame] = 1;
                continue;
            }
            partition.clear();
            partition.extend(
                row.iter()
                    .copied()
                    .enumerate()
                    .map(|(index, score)| (score, index)),
            );
            let cut = vocab - width;
            partition.select_nth_unstable_by(cut, |a, b| a.0.total_cmp(&b.0));
            let boundary = partition[cut].0;
            let greater = row.iter().filter(|&&score| score > boundary).count();
            let equal = row.iter().filter(|&&score| score == boundary).count();
            if greater < width && greater + equal > width {
                flags[frame] = 1;
                continue;
            }
            for (output, &(_, index)) in destination.iter_mut().zip(partition[cut..].iter()) {
                *output = index;
            }
            destination.sort_unstable();
        }
    }
    0
}
