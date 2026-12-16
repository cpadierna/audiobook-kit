"""Speech-to-text for short clips.

We never transcribe the whole book -- only ~15 seconds after each candidate
pause. That keeps a 12-hour book to a couple of minutes of work.

Backends, picked automatically in this order:
  * mlx-whisper     -- fastest on Apple Silicon (uses the GPU)
  * faster-whisper  -- CPU, works anywhere
Both download their model from Hugging Face the first time and cache it.
"""
from __future__ import annotations

from typing import Protocol

import numpy as np


class Transcriber(Protocol):
    name: str

    def __call__(self, audio: np.ndarray) -> str: ...


class MlxWhisper:
    name = "mlx-whisper"

    def __init__(self, model: str = "small.en"):
        import mlx_whisper  # noqa: F401  (fail fast if missing)
        self._mlx = mlx_whisper
        self.repo = f"mlx-community/whisper-{model}-mlx"

    def __call__(self, audio: np.ndarray) -> str:
        r = self._mlx.transcribe(audio, path_or_hf_repo=self.repo, language="en",
                                 condition_on_previous_text=False, verbose=None)
        return r["text"].strip()


class FasterWhisper:
    name = "faster-whisper"

    def __init__(self, model: str = "small.en"):
        from faster_whisper import WhisperModel
        self.model = WhisperModel(model, device="cpu", compute_type="int8")

    def __call__(self, audio: np.ndarray) -> str:
        segments, _ = self.model.transcribe(audio, language="en", beam_size=1,
                                            condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segments)


def get_transcriber(model: str = "small.en", backend: str = "auto") -> Transcriber:
    order = {"auto": [MlxWhisper, FasterWhisper], "mlx": [MlxWhisper],
             "faster": [FasterWhisper]}[backend]
    errors = []
    for cls in order:
        try:
            return cls(model)
        except ImportError as e:
            errors.append(f"{cls.name}: {e}")
    raise RuntimeError("No Whisper backend installed. Run: pip install -e '.[mlx]'  "
                       "(Apple Silicon) or  pip install -e '.[cpu]'\n" + "\n".join(errors))
