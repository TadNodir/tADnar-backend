import os
import time
import uuid
import asyncio
import logging
import re
from typing import Dict, Optional, Literal, Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query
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
SEARCHAPI_API_KEY = os.getenv("SEARCHAPI_API_KEY", "")
SEARCHAPI_BASE_URL = os.getenv("SEARCHAPI_BASE_URL", "https://www.searchapi.io/api/v1/search")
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
Confidence = Literal["high", "medium"]

class ResolvedBusinessPicked(BaseModel):
    name: Optional[str] = None
    website: Optional[str] = None
    domain: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    rating: Optional[float] = None
    reviews: Optional[int] = None
    confidence: Confidence

class ResolvedBusiness(BaseModel):
    source: Literal["searchapi_web"] = "searchapi_web"
    query: str
    picked: ResolvedBusinessPicked

class CreateJobRequest(BaseModel):
    prompt: Optional[str] = Field(default=None, min_length=10, max_length=1500)
    query: Optional[str] = Field(default=None, min_length=2, max_length=200)
    aspect_ratio: Optional[Literal["16:9", "9:16"]] = None

class CreateJobResponse(BaseModel):
    jobId: str
    status: JobStatus

class JobResponse(BaseModel):
    jobId: str
    status: JobStatus
    videoUrl: Optional[str] = None
    error: Optional[str] = None
    inputMode: Optional[Literal["prompt", "query"]] = None
    query: Optional[str] = None
    resolvedBusiness: Optional[ResolvedBusiness] = None
    finalPrompt: Optional[str] = None
    aspect_ratio: Optional[Literal["16:9"]] = None

# In-memory store for V1 (replace with Postgres in V1.1)
JOBS: Dict[str, Dict] = {}

def is_url_or_domain(q: str) -> bool:
    if not q:
        return False
    if " " in q:
        return False
    if q.startswith("http://") or q.startswith("https://"):
        return True
    return "." in q

def parse_domain(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    candidate = url.strip()
    if not candidate:
        return None
    if not candidate.startswith(("http://", "https://")):
        candidate = f"https://{candidate}"
    try:
        parsed = urlparse(candidate)
        host = parsed.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host or None
    except Exception:
        return None

async def fetch_homepage_and_extract_email(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        target = f"https://{target}"

    timeout = httpx.Timeout(6.0, connect=4.0)
    max_bytes = 512 * 1024
    mailto_re = re.compile(r"mailto:([^?\"'>\\s]+)", re.IGNORECASE)
    email_re = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", re.IGNORECASE)

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", target) as response:
                if response.status_code >= 400:
                    return None
                chunks = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        break
                    chunks.append(chunk)
                content = b"".join(chunks).decode("utf-8", errors="ignore")
    except Exception:
        return None

    mailto_match = mailto_re.search(content)
    if mailto_match:
        return mailto_match.group(1).strip()
    email_match = email_re.search(content)
    if email_match:
        return email_match.group(0).strip()
    return None

async def resolve_brand_via_searchapi(q: str) -> ResolvedBusiness:
    if not SEARCHAPI_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: SEARCHAPI_API_KEY missing")

    params = {"engine": "google", "q": q, "api_key": SEARCHAPI_API_KEY}
    timeout = httpx.Timeout(12.0, connect=6.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(SEARCHAPI_BASE_URL, params=params)
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="Search API request failed")
        data = resp.json()

    knowledge_graph = data.get("knowledge_graph") or {}
    organic_results = data.get("organic_results") or []

    picked: Dict[str, Any] = {
        "name": None,
        "website": None,
        "domain": None,
        "description": None,
        "category": None,
        "address": None,
        "phone": None,
        "email": None,
        "rating": None,
        "reviews": None,
        "confidence": "medium",
    }

    if knowledge_graph:
        picked["name"] = knowledge_graph.get("title") or knowledge_graph.get("name")
        picked["website"] = knowledge_graph.get("website")
        picked["phone"] = knowledge_graph.get("phone")
        picked["address"] = knowledge_graph.get("address")
        picked["category"] = knowledge_graph.get("type") or knowledge_graph.get("category")
        picked["description"] = knowledge_graph.get("description")
        rating = knowledge_graph.get("rating")
        reviews = knowledge_graph.get("reviews") or knowledge_graph.get("review_count")
        try:
            picked["rating"] = float(rating) if rating is not None else None
        except Exception:
            picked["rating"] = None
        try:
            picked["reviews"] = int(reviews) if reviews is not None else None
        except Exception:
            picked["reviews"] = None

        if not picked["website"] and organic_results:
            picked["website"] = organic_results[0].get("link")
            picked["description"] = picked["description"] or organic_results[0].get("snippet")
            picked["name"] = picked["name"] or organic_results[0].get("title")
    else:
        if not organic_results:
            raise HTTPException(status_code=404, detail="No results found")
        first = organic_results[0]
        picked["name"] = first.get("title")
        picked["website"] = first.get("link")
        picked["description"] = first.get("snippet")

    if not picked["website"] and is_url_or_domain(q):
        picked["website"] = q if q.startswith(("http://", "https://")) else f"https://{q}"

    picked["domain"] = parse_domain(picked["website"]) or (parse_domain(q) if is_url_or_domain(q) else None)
    if knowledge_graph or (picked["domain"] and is_url_or_domain(q) and picked["domain"] == parse_domain(q)):
        picked["confidence"] = "high"

    if knowledge_graph and knowledge_graph.get("email"):
        picked["email"] = knowledge_graph.get("email")
    else:
        picked["email"] = await fetch_homepage_and_extract_email(picked["website"])

    return ResolvedBusiness(query=q, picked=ResolvedBusinessPicked(**picked))

def build_ad_prompt(resolved: ResolvedBusiness) -> str:
    picked = resolved.picked
    name = picked.name or "This business"
    website = picked.website or ""
    category = picked.category or "business"
    description = picked.description or "premium service"

    prompt = (
        "8-second 16:9 premium cinematic commercial. "
        "High-end brand visuals, smooth camera movement, professional lighting. "
        "Adults only; no minors."
        "No on-screen text, captions, letters, numbers, logos, or typography of any kind. "
        "Beat 1 (0-2s) Hook: attention-grabbing opener tied to the category. "
        f"Beat 2 (2-6s) Value: show what {name} does ({category}) and the core benefit: {description}. "
        "Beat 3 (6-8s) CTA: strong call-to-action through visuals only (no text)."
    )

    if len(prompt) > 1200:
        prompt = prompt[:1190].rstrip() + "..."
    return prompt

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

    if req.prompt and req.query:
        raise HTTPException(status_code=400, detail="Provide either prompt or query, not both")
    if not req.prompt and not req.query:
        raise HTTPException(status_code=400, detail="Provide prompt or query")

    input_mode = "prompt" if req.prompt else "query"
    resolved_business: Optional[ResolvedBusiness] = None
    final_prompt: Optional[str] = None

    if req.query:
        resolved_business = await resolve_brand_via_searchapi(req.query)
        final_prompt = build_ad_prompt(resolved_business)
        prompt_text = final_prompt
        query_value = req.query
    else:
        prompt_text = req.prompt
        query_value = None

    job_id = str(uuid.uuid4())
    JOBS[job_id] = {
        "status": "queued",
        "prompt": prompt_text,
        "aspect_ratio": "16:9",
        "videoUrl": None,
        "error": None,
        "task_id": None,
        "created_at": time.time(),
        "inputMode": input_mode,
        "query": query_value,
        "resolvedBusiness": resolved_business,
        "finalPrompt": final_prompt,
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
        inputMode=job.get("inputMode"),
        query=job.get("query"),
        resolvedBusiness=job.get("resolvedBusiness"),
        finalPrompt=job.get("finalPrompt"),
        aspect_ratio=job.get("aspect_ratio"),
    )

@app.get("/healthz")
async def healthz():
    return {"ok": True}

@app.get("/v2/resolve", response_model=ResolvedBusiness)
async def resolve(q: str = Query(..., min_length=2, max_length=200)):
    return await resolve_brand_via_searchapi(q)
