import os
import time
import asyncio
import httpx

WAVESPEED_API_KEY = os.getenv("WAVESPEED_API_KEY", "")
WAVESPEED_BASE_URL = os.getenv("WAVESPEED_BASE_URL", "https://api.wavespeed.ai/api/v3")
POLL_INTERVAL_SEC = float(os.getenv("POLL_INTERVAL_SEC", "2.0"))
MAX_POLL_SECONDS = int(os.getenv("MAX_POLL_SECONDS", "240"))
DEFAULT_RESOLUTION = os.getenv("DEFAULT_RESOLUTION", "720p")
DEFAULT_GENERATE_AUDIO = os.getenv("DEFAULT_GENERATE_AUDIO", "true").lower() == "true"

VALID_DURATIONS = {4, 6, 8}


def _clamp_duration(duration: int) -> int:
    return duration if duration in VALID_DURATIONS else 8


async def submit_text_to_video(prompt: str, seed: int, duration: int, aspect_ratio: str = "16:9") -> str:
    if aspect_ratio != "16:9":
        aspect_ratio = "16:9"

    url = f"{WAVESPEED_BASE_URL}/google/veo3-fast"
    headers = {"Authorization": f"Bearer {WAVESPEED_API_KEY}"}
    payload = {
        "prompt": prompt,
        "seed": seed,
        "aspect_ratio": aspect_ratio,
        "duration": _clamp_duration(duration),
        "resolution": DEFAULT_RESOLUTION,
        "generate_audio": DEFAULT_GENERATE_AUDIO,
    }

    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, json=payload, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"WaveSpeed submit failed: {r.status_code} {r.text}")

        data = r.json().get("data", {})
        task_id = data.get("id")
        if not task_id:
            raise RuntimeError("WaveSpeed submit missing id")
        return task_id


async def poll_result(task_id: str) -> str:
    url = f"{WAVESPEED_BASE_URL}/predictions/{task_id}/result"
    headers = {"Authorization": f"Bearer {WAVESPEED_API_KEY}"}

    deadline = time.time() + MAX_POLL_SECONDS
    async with httpx.AsyncClient(timeout=60) as client:
        while True:
            if time.time() > deadline:
                raise RuntimeError("Timed out waiting for WaveSpeed result.")

            r = await client.get(url, headers=headers)
            if r.status_code >= 400:
                raise RuntimeError(f"WaveSpeed poll failed: {r.status_code} {r.text}")

            data = r.json().get("data", {})
            status = (data.get("status") or "").lower()
            if status == "failed":
                err = data.get("error") or "WaveSpeed failed"
                raise RuntimeError(err)
            if status == "completed":
                outputs = data.get("outputs") or []
                if not outputs:
                    raise RuntimeError("WaveSpeed completed but no outputs")
                return outputs[0]

            await asyncio.sleep(POLL_INTERVAL_SEC)


async def download_video(url: str, target_path: str) -> None:
    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.get(url)
        if resp.status_code >= 400:
            raise RuntimeError(f"Download failed: {resp.status_code}")
        with open(target_path, "wb") as f:
            f.write(resp.content)
