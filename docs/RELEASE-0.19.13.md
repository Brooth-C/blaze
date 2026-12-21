# Blaze for Mac 0.19.13

## Faster piano practice

- Choose **Settings → Advanced settings → Piano separation → Fast** to prepare piano and backing with fewer passes. A 2½-minute song uses nine windows instead of sixteen. The time saved depends on your Mac and the recording.
- Fast keeps the same piano model and precision. Less overlap can change the sound at transitions. **Best quality** remains the default.
- To redo a Fast separation, switch to Best quality, return to **Original**, then select **Piano** or **Backing**. You can keep playing and exporting the existing tracks while the new pair is being prepared.
- Saved practices load faster in larger libraries. Chord analysis reuses filter calculations, and background rhythm analysis uses less memory on the CPU.

## YouTube in Explore

- Paste a video link to preview the exact recording or choose **Practice** on a search result to load just the audio. Blaze checks the video ID again before playback.
- Replaying an unchanged cached recording keeps its saved chords and separated tracks.
- Search stays responsive while listening history saves. Failed searches offer **Try again**. Blaze also supports Opus conversion when AAC is unavailable.
- If YouTube requires sign-in, choose **Open in YouTube**. Browser playback cannot supply audio to Practice.

## Installation

Quit Blaze, extract **Blaze-Mac-arm64.zip** and move **Blaze.app** into Applications. This release is for Apple Silicon Macs.
