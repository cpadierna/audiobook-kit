# Third-party software

The downloadable app bundles these. Audiobook Kit itself is MIT-licensed (see LICENSE).

| Component | What it does here | License |
|---|---|---|
| [FFmpeg](https://ffmpeg.org) (`ffmpeg`, `ffprobe`) | decoding, encoding, chapters | GPL v2+ (these builds include GPL codecs). Run as separate programs, not linked. Binaries: [Martin Riedl's builds](https://ffmpeg.martin-riedl.de), source and build script: [git.martin-riedl.de/ffmpeg/build-script](https://git.martin-riedl.de/ffmpeg/build-script), FFmpeg source: [ffmpeg.org/download.html](https://ffmpeg.org/download.html) |
| [Python](https://www.python.org) via [python-build-standalone](https://github.com/astral-sh/python-build-standalone) | runtime | PSF License |
| [MLX](https://github.com/ml-explore/mlx), [mlx-whisper](https://github.com/ml-explore/mlx-examples) | on-device speech recognition | MIT |
| [Whisper](https://github.com/openai/whisper) model weights (downloaded on first use) | speech recognition model | MIT |
| [pywebview](https://github.com/r0x0r/pywebview) | native window | BSD-3-Clause |
| [Flask](https://flask.palletsprojects.com) | local UI server | BSD-3-Clause |
| [RapidFuzz](https://github.com/rapidfuzz/RapidFuzz) | fuzzy text matching | MIT |
| [NumPy](https://numpy.org) | audio buffers | BSD-3-Clause |
| [certifi](https://github.com/certifi/python-certifi) | HTTPS certificates | MPL-2.0 |
| [Alpine.js](https://alpinejs.dev) | UI | MIT |

Chapter data for Online lookup comes from [Audnexus](https://audnex.us) and Audible's public catalog.
