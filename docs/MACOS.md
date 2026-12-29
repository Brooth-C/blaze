# Blaze for macOS

Explore finds songs and videos. Practice lets you follow chords, loop a passage
and isolate piano or backing. The models and decoder are bundled with the app.

## Install or update

[Download Blaze for Apple Silicon](https://github.com/Brooth-C/blaze/releases/latest/download/Blaze-Mac-arm64.zip)
for M1 and newer Macs. Extract the ZIP and move **Blaze.app** to Applications.
From 0.19.8 onwards, use **Blaze → Check for Updates…** for signed updates.
The bundle declares macOS 13 or newer. App validation runs on macOS 26.

The app is ad-hoc signed and has no Apple notarization. On first launch macOS
may require **System Settings → Privacy & Security → Open Anyway**.
Keep Gatekeeper enabled.

The [final Intel build](https://github.com/Brooth-C/blaze/releases/download/v4.5.0/Blaze-Mac-x86_64.zip)
remains available separately.

## Practise a song

1. Choose a recording from Explore or open a local file in Practice.
2. Start chord analysis. Play along as soon as the chords appear. Beat and
   meter analysis continues in the background and refines the timing in place.
3. Choose **Piano** or **Backing** to prepare the separate tracks. Keep
   practising with the original recording while the tracks are prepared.
4. Transpose the displayed chords independently. **Audio pitch** changes
   the sound. Use **Download WAV** for a recording, a single stem or a ZIP
   containing two separate WAV files. You can choose the export pitch.

For faster piano preparation, open **Settings → Advanced settings → Piano
separation** and choose **Fast**. It uses the same model with less overlap.
Transitions can sound different. **Best quality** is the default.

Changing this setting leaves a running separation alone. To redo a Fast
result, select **Best quality**, return to **Original**, then choose **Piano**
or **Backing**. Blaze reuses an existing Best quality pair in either mode.

Under **Advanced settings → Rhythm processor**, CPU is recommended for the
beat model. Core ML remains available. This setting applies to the next new
analysis and leaves saved results, chord recognition and separation settings intact.

In Explore, enter a search or paste a YouTube video link. Blaze checks the
recording ID before playing it. If a search fails, choose **Try again**.

To save a recording you have permission to download, click its download
button in Explore. Blaze selects **Audio → WAV** for that one recording.
Click **Download**, then **Practice** beside the completed file. If the
recording is already in the verified playback cache, WAV conversion runs
locally. You can still choose Video or another audio format before starting.

Blaze remembers the filename and file identity of new single-video WAV
downloads on this Mac. Even when the temporary playback copy expires,
paste the same link to reuse an unchanged WAV. A moved, replaced or edited
file needs to be opened manually.

### When search works but YouTube asks for verification

- **Practice with YouTube** (or **Watch here** after Play) opens the
  embedded player. Start playback, choose **Set A** and then **Set B** to
  repeat a passage. **Speed** shows the rates offered for this video.
  If the player requires sign-in, **Open in YouTube** opens your browser.
  Blaze doesn’t read browser cookies or use your browser sign-in.
- **Play saved audio** appears if video preparation fails and Blaze has a
  verified audio copy of that video on your Mac.
- **Practice** checks for a verified audio or video copy first. If YouTube
  blocks a new copy, choose **Open file…** to practise with a recording
  from your Mac. For your own uploads, you can
  [download a copy in YouTube Studio](https://support.google.com/youtube/answer/56100).
  Chords, stems and WAV export require a local recording. Embedded playback
  does not give Blaze the audio file.

Explore sends search terms to YouTube and YouTube Music and uses listening
history stored on your Mac for recommendations. Separation estimates the piano
already present in a recording and can leave some instrument bleed.

Settings, listening history, cached media and saved analyses live in
`~/Library/Application Support/Blaze`. Downloads default to `~/Downloads/Blaze`.

## Rebuild and third-party materials

The `.github/workflows/macos-app.yml` workflow builds Apple Silicon only and
tests the packaged app on macOS 26 only. Chord-analysis models are copied
from the checksum-pinned Windows release, not retrained. The BS-RoFormer, Spleeter piano and selected Mega instrument heads are separately
staged from checksum-pinned exports. The legacy four-stem SCNet API remains for compatibility.
`tools/stage_macos_studio.py` pins Node 22.20.0 and verifies the yt-dlp license files.
`tools/build_macos_downloader.py` packages yt-dlp 2026.12.12 with EJS 0.9.0,
excludes optional GPL libraries and verifies both embedded JavaScript files
against the installed EJS package. The build uses Python 3.12.10, PyInstaller 6.16.0,
pywebview 6.1, NumPy 1.26.4 and ONNX Runtime 1.31.0. The Cocoa bridge is isolated
from the shared interface and guards newer native classes at runtime.

Practice uses Rust for the ensemble's chord sequence search. The builder
compiles `music_studio/native/chord_decoder.rs` with the Apple Silicon Rust
toolchain and signs the library inside the app. There are no external crates.
The installed app needs no Rust toolchain. The existing NumPy decoder handles
ties that can change the winning chord or which candidates survive.

To test the decoder from the repository root on an Apple Silicon Mac running
macOS 26, install the build dependencies above and `rustc` 1.85 or newer, then run

```sh
python -c 'from tools.build_macos_studio import build_chord_decoder; build_chord_decoder()'
BLAZE_REQUIRE_NATIVE_CHORDS=1 python tests/Blaze-Native-Chords-Tests.py
```

Source runs without the compiled library use NumPy. The packaged app test
checks the library's architecture and signature and verifies that Practice
actually calls the decoder. The Mac chord benchmark compares both versions
on the same predictions and checks every decoded frame before reporting timings.

`tools/macos_decoder` builds FFmpeg 7.1.3 with LGPL-compatible options and exact
LAME/Ogg/Vorbis/Opus sources. GPL, nonfree and version3 components are disabled.
FFmpeg and FFprobe run as separate, independently replaceable executables.
Corresponding decoder sources, recipe, configuration and licenses are included
in the app's `Contents/Resources/licenses` folder. Source, model and dependency
notices retain their original licenses and are not covered by Blaze's own license.

CI checks the packaged app's native signature, architecture, audio conversions,
4K media decoding, local downloads, offline ensemble, edits/exports, Cocoa launch,
playback/seeking and layout. Mock tests alone do not establish native behavior,
and these checks do not establish annotated real-song chord accuracy.

The earlier [Mac terminal installer](https://github.com/Brooth-C/blaze/releases/download/v4.1.29/Blaze-Mac-Installer.zip)
remains available separately.
