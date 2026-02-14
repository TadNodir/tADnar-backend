import json
import os
import time
from typing import Optional

import httpx

from .audio_post import resolve_ffmpeg_path

ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "").strip()
ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
ELEVENLABS_MODEL_ID = os.getenv("ELEVENLABS_MODEL_ID", "eleven_multilingual_v2")
VOICE_SETTINGS_JSON = os.getenv("ELEVENLABS_VOICE_SETTINGS_JSON", "").strip()
ELEVENLABS_SPEED = os.getenv("ELEVENLABS_SPEED", "0.9").strip()


class ElevenLabsError(RuntimeError):
    pass


def _parse_speed() -> float:
    try:
        speed = float(ELEVENLABS_SPEED)
    except Exception:
        speed = 0.9
    return max(0.7, min(1.2, speed))


def _voice_settings() -> dict:
    speed = _parse_speed()
    if VOICE_SETTINGS_JSON:
        try:
            settings = json.loads(VOICE_SETTINGS_JSON)
            settings.setdefault("speed", speed)
            return settings
        except Exception:
            return {}
    return {
        "stability": 0.5,
        "similarity_boost": 0.5,
        "style": 0.0,
        "use_speaker_boost": True,
        "speed": speed,
    }


def _headers() -> dict:
    if not ELEVENLABS_API_KEY:
        raise ElevenLabsError("ELEVENLABS_API_KEY is not set")
    return {"xi-api-key": ELEVENLABS_API_KEY}


def synthesize_speech(text: str, out_path: str, voice_id: Optional[str] = None) -> dict:
    voice_id = voice_id or ELEVENLABS_VOICE_ID
    url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
    payload = {
        "text": text,
        "model_id": ELEVENLABS_MODEL_ID,
        "voice_settings": _voice_settings(),
    }

    last_err: Optional[Exception] = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=60) as client:
                resp = client.post(url, headers=_headers(), json=payload)
                if resp.status_code >= 400:
                    raise ElevenLabsError(f"ElevenLabs TTS failed: {resp.status_code}")
                audio_bytes = resp.content
            tmp_path = out_path
            with open(tmp_path, "wb") as f:
                f.write(audio_bytes)
            if not out_path.lower().endswith(".wav"):
                wav_path = os.path.splitext(out_path)[0] + ".wav"
            else:
                wav_path = out_path
            ffmpeg_path = resolve_ffmpeg_path()
            if not out_path.lower().endswith(".wav"):
                _convert_to_wav(ffmpeg_path, tmp_path, wav_path)
                os.remove(tmp_path)
            return {"audio_path": wav_path, "provider": "elevenlabs", "voice_id": voice_id}
        except Exception as exc:
            last_err = exc
            time.sleep(2 ** attempt)
    raise ElevenLabsError(str(last_err) if last_err else "ElevenLabs TTS failed")


def _convert_to_wav(ffmpeg_path: str, in_path: str, out_path: str) -> None:
    import subprocess

    subprocess.run(
        [ffmpeg_path, "-y", "-i", in_path, "-ac", "2", "-ar", "48000", out_path],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
