"""Local known-voice identification.

This is speaker identification, not speech-to-text.  A short user utterance
is turned into a normalized speaker embedding with pyannote's WeSpeaker
model and compared with locally enrolled profiles using cosine similarity.

Privacy choices:
  * only the embedding is stored, never the enrollment audio;
  * profiles live in a git-ignored file with owner-only permissions;
  * model weights are downloaded from the Hugging Face cache after the
    operator has logged in and accepted the gated model conditions.

pyannote.audio 3.4 predates two current dependency conventions: it passes
the removed ``use_auth_token`` keyword to huggingface_hub, and it asks
PyTorch to load its official checkpoint with ``weights_only=True`` even
though the checkpoint contains pyannote metadata.  We avoid the first by
downloading the checkpoint ourselves, and the second is scoped to the
trusted official checkpoint load below.
"""

import json
import os
import threading
import time
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_PROFILE_PATH = BASE_DIR / "voice_profiles.json"
DEFAULT_MODEL = "pyannote/wespeaker-voxceleb-resnet34-LM"
DEFAULT_THRESHOLD = 0.50
DEFAULT_MARGIN = 0.10
DEFAULT_CONFIRM_THRESHOLD = 0.72
DEFAULT_LOW_THRESHOLD = 0.35
DEFAULT_LOW_MARGIN = 0.12
DEFAULT_LOW_SECOND_MAX = 0.35


def _unit(vector):
    """Return a finite, unit-length float32 vector."""
    arr = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if not np.isfinite(norm) or norm <= 1e-9:
        raise ValueError("empty or invalid speaker embedding")
    return arr / norm


def _clean_name(name):
    name = " ".join(str(name or "").split()).strip()
    if not name:
        raise ValueError("a profile name is required")
    if len(name) > 40:
        raise ValueError("profile names must be 40 characters or shorter")
    if any(ch in name for ch in "\r\n\t"):
        raise ValueError("profile names cannot contain control whitespace")
    return name


class SpeakerIdentifier:
    """Enroll and identify known speakers from short WAV utterances."""

    def __init__(self, config=None, embedder=None, profile_path=None):
        self.config = dict(config or {})
        self.profile_path = Path(
            profile_path
            or self.config.get("voice_profile_path")
            or DEFAULT_PROFILE_PATH
        ).expanduser()
        if not self.profile_path.is_absolute():
            self.profile_path = BASE_DIR / self.profile_path
        self.model_id = str(
            self.config.get("voice_id_model") or DEFAULT_MODEL
        ).strip()
        try:
            self.threshold = float(
                self.config.get("voice_id_threshold", DEFAULT_THRESHOLD)
            )
        except (TypeError, ValueError):
            self.threshold = DEFAULT_THRESHOLD
        try:
            self.margin = float(
                self.config.get("voice_id_margin", DEFAULT_MARGIN)
            )
        except (TypeError, ValueError):
            self.margin = DEFAULT_MARGIN
        try:
            self.confirm_threshold = float(
                self.config.get("voice_id_confirm_threshold",
                                DEFAULT_CONFIRM_THRESHOLD)
            )
        except (TypeError, ValueError):
            self.confirm_threshold = DEFAULT_CONFIRM_THRESHOLD
        try:
            self.low_threshold = float(
                self.config.get("voice_id_low_threshold",
                                DEFAULT_LOW_THRESHOLD)
            )
        except (TypeError, ValueError):
            self.low_threshold = DEFAULT_LOW_THRESHOLD
        try:
            self.low_margin = float(
                self.config.get("voice_id_low_margin", DEFAULT_LOW_MARGIN)
            )
        except (TypeError, ValueError):
            self.low_margin = DEFAULT_LOW_MARGIN
        try:
            self.low_second_max = float(
                self.config.get("voice_id_low_second_max",
                                DEFAULT_LOW_SECOND_MAX)
            )
        except (TypeError, ValueError):
            self.low_second_max = DEFAULT_LOW_SECOND_MAX
        self.threshold = max(0.0, min(1.0, self.threshold))
        self.margin = max(0.0, min(1.0, self.margin))
        self.confirm_threshold = max(0.0, min(1.0, self.confirm_threshold))
        self.low_threshold = max(0.0, min(1.0, self.low_threshold))
        self.low_margin = max(0.0, min(1.0, self.low_margin))
        self.low_second_max = max(0.0, min(1.0, self.low_second_max))
        self._embedder = embedder
        self._inference = None
        self._load_lock = threading.Lock()
        self._infer_lock = threading.Lock()

    # ---- persistence ---------------------------------------------------
    def _load_profiles(self):
        try:
            raw = json.loads(self.profile_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except Exception as exc:
            raise ValueError(
                f"cannot read voice profiles {self.profile_path}: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise ValueError(f"invalid voice profile file: {self.profile_path}")
        stored_model = raw.get("model")
        if stored_model and stored_model != self.model_id:
            raise ValueError(
                "voice profiles were made with a different embedding model "
                f"({stored_model!r}); re-enroll them with {self.model_id!r}"
            )
        profiles = raw.get("profiles") or {}
        if not isinstance(profiles, dict):
            raise ValueError(f"invalid profiles in {self.profile_path}")
        clean = {}
        for name, item in profiles.items():
            if not isinstance(item, dict):
                continue
            try:
                embedding = _unit(item.get("embedding"))
            except (TypeError, ValueError):
                continue
            clean[str(name)] = {
                "embedding": embedding,
                "samples": max(1, int(item.get("samples") or 1)),
                "updated": item.get("updated"),
            }
        return clean

    def _save_profiles(self, profiles):
        payload = {
            "version": 1,
            "model": self.model_id,
            "profiles": {
                name: {
                    "embedding": [round(float(v), 7) for v in item["embedding"]],
                    "samples": int(item.get("samples") or 1),
                    "updated": item.get("updated") or time.time(),
                }
                for name, item in profiles.items()
            },
        }
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.profile_path.with_name(self.profile_path.name + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.profile_path)

    def list_profiles(self):
        """Return a public, non-embedding summary of enrolled profiles."""
        return {
            name: {
                "samples": int(item.get("samples") or 1),
                "updated": item.get("updated"),
            }
            for name, item in sorted(self._load_profiles().items())
        }

    def remove(self, name):
        name = _clean_name(name)
        profiles = self._load_profiles()
        if name not in profiles:
            return False
        del profiles[name]
        self._save_profiles(profiles)
        return True

    # ---- enrollment / matching ----------------------------------------
    def enroll(self, name, wav_paths, replace=True):
        """Add one or more clean, single-speaker WAVs to a profile."""
        name = _clean_name(name)
        paths = [Path(p).expanduser() for p in (wav_paths or [])]
        if not paths:
            raise ValueError("at least one WAV file is required")
        vectors = []
        for path in paths:
            if not path.is_file():
                raise FileNotFoundError(str(path))
            vectors.append(self._embed(path))
        new_mean = _unit(np.mean(np.stack(vectors), axis=0))
        profiles = self._load_profiles()
        old = profiles.get(name)
        if old is not None and not replace:
            old_samples = max(1, int(old.get("samples") or 1))
            combined = _unit(
                old["embedding"] * old_samples + new_mean * len(vectors)
            )
            samples = old_samples + len(vectors)
        else:
            combined = new_mean
            samples = len(vectors)
        profiles[name] = {
            "embedding": combined,
            "samples": samples,
            "updated": time.time(),
        }
        self._save_profiles(profiles)
        return {
            "name": name,
            "samples": samples,
            "path": str(self.profile_path),
        }

    def identify(self, wav_path):
        """Return the best known speaker, or an explicit unknown result."""
        profiles = self._load_profiles()
        if not profiles:
            return {
                "available": False,
                "name": None,
                "score": 0.0,
                "confidence": "none",
                "reason": "no_profiles",
            }
        embedding = self._embed(wav_path)
        ranked = sorted(
            (
                (float(np.dot(embedding, item["embedding"])), name)
                for name, item in profiles.items()
            ),
            reverse=True,
        )
        best_score, best_name = ranked[0]
        second_score = ranked[1][0] if len(ranked) > 1 else 0.0
        margin = best_score - second_score
        accepted = best_score >= self.threshold
        if len(ranked) > 1:
            accepted = accepted and margin >= self.margin
        low_accepted = False
        if not accepted:
            low_accepted = (
                best_score >= self.low_threshold
                and (len(ranked) == 1 or margin >= self.low_margin)
                and second_score <= self.low_second_max
            )
            accepted = low_accepted
        if accepted:
            reason = "matched"
            confidence = ("high" if best_score >= self.confirm_threshold
                          else "tentative")
        elif best_score >= self.threshold:
            reason = "ambiguous"
            confidence = "none"
        else:
            reason = "below_threshold"
            confidence = "none"
        return {
            "available": True,
            "name": best_name if accepted else None,
            "best_name": best_name,
            "second_name": ranked[1][1] if len(ranked) > 1 else None,
            "score": round(best_score, 4),
            "second_score": round(second_score, 4),
            "margin": round(margin, 4),
            "threshold": self.threshold,
            "confirm_threshold": self.confirm_threshold,
            "low_confidence": low_accepted,
            "confidence": confidence,
            "reason": reason,
        }

    # ---- pyannote embedding backend -----------------------------------
    def _embed(self, wav_path):
        if self._embedder is not None:
            return _unit(self._embedder(str(wav_path)))
        self._ensure_inference()
        with self._infer_lock:
            embedding = self._inference(str(wav_path))
        return _unit(embedding)

    def _ensure_inference(self):
        with self._load_lock:
            if self._inference is not None:
                return
            try:
                import torch
                from huggingface_hub import hf_hub_download
                from pyannote.audio import Inference, Model
            except ImportError as exc:
                raise RuntimeError(
                    "pyannote.audio is not installed; install "
                    "pyannote.audio==3.4.0 and torchaudio==2.7.1"
                ) from exc

            checkpoint = hf_hub_download(
                repo_id=self.model_id,
                filename="pytorch_model.bin",
            )
            real_load = torch.load

            def trusted_load(*args, **kwargs):
                # The official pyannote checkpoint contains task metadata
                # and TorchVersion objects. It is downloaded from the gated
                # model repository the operator accepted, so use legacy
                # trusted loading for this one local file only.
                kwargs["weights_only"] = False
                return real_load(*args, **kwargs)

            torch.load = trusted_load
            try:
                model = Model.from_pretrained(checkpoint)
            finally:
                torch.load = real_load

            inference = Inference(model, window="whole")
            device = str(self.config.get("voice_id_device") or "auto")
            if device == "auto":
                device = "cuda" if torch.cuda.is_available() else "cpu"
            try:
                inference.to(torch.device(device))
            except Exception:
                inference.to(torch.device("cpu"))
            self._inference = inference
