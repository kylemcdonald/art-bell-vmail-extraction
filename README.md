# Art Bell VMail video extraction

This repository preserves and converts two Smith Micro VMail self-running
Win16 executable video clips from Art Bell's "Roswell Crash Anonymous Letters"
page:

https://artbellorg.com/roscrash.html

The original page describes the clips as executable video-mail files for two
high-voltage testing segments from the Art's Parts material. The files in
`src/` contain a proprietary VMail record stream with H.261 video records and
18-byte compressed audio records.

## Contents

- `src/artp1.exe`, `src/artp2.exe`: original self-running VMail executables.
- `convert_vmail_exe.py`: extracts and converts the H.261 video records.
- `decode_vmail_audio.py`: decodes the VMail audio by running the original
  Win16 decoder routines under Unicorn.
- `build.sh`: extracts video/audio, muxes MP4s with audio, then upscales and
  concatenates them.
- `converted/*.with_audio.mp4`: extracted clips with recovered audio.
- `converted/artp_4x_concat_bicubic.mp4`: 4x bicubic upscale of both clips
  concatenated in source order.

Intermediate H.261, WAV, metadata, and record dumps are intentionally not
tracked.

## Rebuild

Requirements:

- Python 3
- FFmpeg and FFprobe
- Bash

Run:

```bash
./build.sh
```

The script creates a local `.venv` and installs `unicorn` if the active Python
environment does not already provide it.

By default the concatenated output is upscaled 4x with bicubic interpolation.
You can override the interpolation algorithm:

```bash
INTERPOLATION=lanczos ./build.sh
```
