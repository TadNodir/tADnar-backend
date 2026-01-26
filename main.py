import os
import time
import uuid
import asyncio
import logging
from typing import Dict, Optional, Literal

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from rate_limit import RateLimitMiddleware
load_dotenv()

logger = logging.getLogger("tadnar")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO)

WAVESPEED_API_KEY = os.getenv("WAVESPEED_API_KEY", "")
WAVESPEED_BASE_URL = os.getenv("WAVESPEED_BASE_URL", "https://api.wavespeed.ai/api/v3")
DEFAULT_DURATION = int(os.getenv("DEFAULT_DURATION", "8"))
DEFAULT_RESOLUTION = os.getenv("DEFAULT_RESOLUTION", "720p")
DEFAULT_GENERATE_AUDIO = os.getenv("DEFAULT_GENERATE_AUDIO", "true").lower() == "true"
POLL_INTERVAL_SEC = float(os.getenv("POLL_INTERVAL_SEC", "2.0"))
MAX_POLL_SECONDS = int(os.getenv("MAX_POLL_SECONDS", "240"))  # 4 minutes
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").split(",")
GENERIC_JOB_ERROR = "Job failed. Please try again later."

if not WAVESPEED_API_KEY:
    # Do not crash at import time; allow local dev to start and fail on request.
    pass

app = FastAPI(title="tADnar Backend (V1)")

# 1) Rate limiting (recommended to run early)
app.add_middleware(
    RateLimitMiddleware,
    max_requests=5,
    window_seconds=60,
    paths=["/jobs"],
)

# 2) CORS
clean_origins = [o.strip() for o in ALLOWED_ORIGINS if o.strip()]
allow_credentials = "*" not in clean_origins
if "*" in clean_origins:
    # Browsers reject credentialed requests when allow_origins contains "*".
    logger.warning("ALLOWED_ORIGINS contains '*'; disabling allow_credentials for CORS.")
app.add_middleware(
    CORSMiddleware,
    allow_origins=clean_origins,
    allow_credentials=allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

JobStatus = Literal["queued", "running", "done", "failed"]

class CreateJobRequest(BaseModel):
    prompt: str = Field(min_length=10, max_length=1500)
    aspect_ratio: Literal["16:9", "9:16"] = "16:9"

class CreateJobResponse(BaseModel):
    jobId: str
    status: JobStatus

class JobResponse(BaseModel):
    jobId: str
    status: JobStatus
    videoUrl: Optional[str] = None
    error: Optional[str] = None

# In-memory store for V1 (replace with Postgres in V1.1)
JOBS: Dict[str, Dict] = {}

async def submit_wavespeed_job(prompt: str, aspect_ratio: str) -> str:
    """
    Submits a Veo3 task to WaveSpeed. Returns prediction/task id.
    Docs: POST /google/veo3
    """
    url = f"{WAVESPEED_BASE_URL}/google/veo3"
    headers = {"Authorization": f"Bearer {WAVESPEED_API_KEY}"}
    payload = {
        "prompt": prompt,
        "aspect_ratio": aspect_ratio,
        "duration": DEFAULT_DURATION,
        "resolution": DEFAULT_RESOLUTION,
        "generate_audio": DEFAULT_GENERATE_AUDIO,
    }

    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(url, json=payload, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"WaveSpeed submit failed: {r.status_code} {r.text}")

        payload = r.json()

        # WaveSpeed wraps everything in payload["data"]
        data = payload.get("data", {})
        task_id = data.get("id")
        if not task_id:
            raise RuntimeError(f"WaveSpeed submit missing id. Response: {payload}")
        return task_id

async def poll_wavespeed_result(task_id: str) -> str:
    """
    Polls until completed/failed. Returns video URL (outputs[0]).
    Docs: GET /predictions/{id}/result
    """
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

            payload = r.json()
            data = payload.get("data", {})

            status = (data.get("status") or "").lower()

            if status == "failed":
                err = data.get("error") or "WaveSpeed failed"
                raise RuntimeError(err)

            if status == "completed":
                outputs = data.get("outputs") or []
                if not outputs:
                    raise RuntimeError(f"WaveSpeed completed but no outputs. Response: {payload}")
                return outputs[0]
            # Fallback if status is unexpected
            await asyncio.sleep(POLL_INTERVAL_SEC)

async def run_job(job_id: str):
    JOBS[job_id]["status"] = "running"
    try:
        task_id = await submit_wavespeed_job(
            JOBS[job_id]["prompt"], JOBS[job_id]["aspect_ratio"]
        )
        JOBS[job_id]["task_id"] = task_id
        video_url = await poll_wavespeed_result(task_id)
        JOBS[job_id]["status"] = "done"
        JOBS[job_id]["videoUrl"] = video_url
    except Exception as e:
        logger.exception("Job %s failed: %s", job_id, e)
        JOBS[job_id]["status"] = "failed"
        # Avoid leaking internals to the client; keep details only in logs.
        JOBS[job_id]["error"] = GENERIC_JOB_ERROR

@app.post("/jobs", response_model=CreateJobResponse)
async def create_job(req: CreateJobRequest):
    if not WAVESPEED_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: WAVESPEED_API_KEY missing")

    job_id = str(uuid.uuid4())
    JOBS[job_id] = {
        "status": "queued",
        "prompt": req.prompt,
        "aspect_ratio": req.aspect_ratio,
        "videoUrl": None,
        "error": None,
        "task_id": None,
        "created_at": time.time(),
    }

    # Fire-and-forget background task in-process (OK for V1)
    asyncio.create_task(run_job(job_id))

    return CreateJobResponse(jobId=job_id, status="queued")

@app.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str):
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")

    return JobResponse(
        jobId=job_id,
        status=job["status"],
        videoUrl=job.get("videoUrl"),
        error=job.get("error"),
    )

@app.get("/healthz")
async def healthz():
    return {"ok": True}
