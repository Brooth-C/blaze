# Blaze for Mac 0.19.14

## YouTube in Explore

- Back-to-back searches reuse the search helper for up to a minute. Each query gets a fresh YouTube session. Switching between All and Videos can reuse matching results.
- Playback starts as soon as the selected file is ready. Blaze still checks the YouTube video ID before opening it. Practice on a video result prepares audio only.
- Search retrieves metadata and thumbnails. Playback requires an explicit selection and remains subject to YouTube availability.

## Quick chords in Practice

- Choose **Quick chords** for a fast, editable guide to common chords. Choose **Full analysis** for more chord types, bass inversions, tempo and beats. Each mode keeps its own edits.
- Blaze reuses audio from waveform preparation after checking that the file is unchanged. Full analysis shows chords before rhythm finishes and can reuse predictions after stopping rhythm.
- Fixed an end-of-recording timing error affecting some AAC files.

## Installation

Quit Blaze, extract **Blaze-Mac-arm64.zip**, and drag **Blaze.app** into Applications. This release is for Apple Silicon Macs.
