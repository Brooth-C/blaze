# Blaze for Mac 0.19.9

- Start playing as soon as the first chord guide is ready. Beat and meter analysis finishes in the background without restarting playback.
- Practice uses a native Rust chord decoder and reuses calculations when refining the guide.
- Rhythm analysis now defaults to CPU based on [macOS 26 measurements](https://github.com/Brooth-C/blaze/actions/runs/48985931122). You can choose Core ML in Advanced settings. Chord and stem acceleration remain independent.
- Piano and backing preparation reuse audio buffers. The model weights and output formats stay the same.
- Progress and chord edits stay with the selected recording when switching songs.

On 0.19.8, choose **Blaze → Check for Updates…**. For older installations, download the Apple Silicon ZIP.
