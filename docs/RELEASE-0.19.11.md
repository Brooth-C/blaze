# Blaze for Mac 0.19.11

## Piano and backing separation

- Blaze prepares the next audio window and finishes earlier WAV output while the Apple Silicon GPU works on the current window.
- The Metal path processes frequency bands in groups and keeps masking on the GPU, reducing copies between processing stages.
- More evenly sized batches reduce peak attention buffer use on Macs with 8 GB of unified memory.

The piano model, full FP32 precision, 20-second windows and 50% overlap are unchanged. Practice still exports separate piano and backing WAV files.

To install manually, quit Blaze, extract the Apple Silicon ZIP and move Blaze.app into Applications.
