import os
import shutil
import time
import uuid
import asyncio
import logging
import re
import math
from typing import Dict, Optional, Literal, Any, List
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query, UploadFile, File, Form, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv
from rate_limit import RateLimitMiddleware

from project_store import Project, Segment, JobStatus as ProjectJobStatus, save_project, load_project, update_job_status, get_job_status
from seed import derive_seed
from prompt_builder import build_segment_prompt
from wavespeed_client import submit_text_to_video as submit_wavespeed_v2, poll_result as poll_wavespeed_v2, download_video as download_wavespeed_v2
from renderer import render_final_video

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
REQUIRE_FFMPEG = os.getenv("REQUIRE_FFMPEG", "true").lower() == "true"


def _resolve_ffmpeg_path() -> Optional[str]:
    env_path = os.getenv("FFMPEG_PATH", "").strip()
    if env_path:
        if os.path.isfile(env_path):
            return env_path
        resolved = shutil.which(env_path)
        if resolved:
            return resolved
    resolved = shutil.which("ffmpeg")
    if resolved:
        return resolved
    try:
        from imageio_ffmpeg import get_ffmpeg_exe

        return get_ffmpeg_exe()
    except Exception:
        return None


FFMPEG_PATH = _resolve_ffmpeg_path()
ADMIN_API_KEY = os.getenv("ADMIN_API_KEY", "")
UPLOAD_MAX_MB = int(os.getenv("UPLOAD_MAX_MB", "25"))
CLEANUP_MAX_AGE_HOURS = int(os.getenv("CLEANUP_MAX_AGE_HOURS", "72"))
UPLOAD_RATE_LIMIT = int(os.getenv("UPLOAD_RATE_LIMIT", "10"))
UPLOAD_RATE_WINDOW = int(os.getenv("UPLOAD_RATE_WINDOW", "60"))
GENERIC_JOB_ERROR = "Job failed. Please try again later."

if not WAVESPEED_API_KEY:
    # Do not crash at import time; allow local dev to start and fail on request.
    pass

app = FastAPI(title="tADnar Backend (V1 + V2 Projects)")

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
    jobType: Optional[str] = None
    projectId: Optional[str] = None
    segmentIndex: Optional[int] = None
    outputPath: Optional[str] = None

# V2 Project models
class ProjectCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    duration_seconds: int = Field(ge=6, le=600)
    base_seed: Optional[int] = None

    company_name: str
    website: str
    phone: Optional[str] = None
    email: Optional[str] = None
    address: Optional[str] = None
    address_source: Optional[Literal["knowledge_graph"]] = None

    offer_headline: Optional[str] = None
    offer_benefits: Optional[str] = None
    offer_cta: Optional[str] = None
    visual_style: Optional[str] = None

class ProjectCreateResponse(BaseModel):
    project_id: str
    segment_count: int

class GenerateRequest(BaseModel):
    force: Optional[bool] = False
    dry_run: Optional[bool] = False

class RefineRequest(BaseModel):
    prompt_delta: str = Field(min_length=3, max_length=500)
    dry_run: Optional[bool] = False

class VariationRequest(BaseModel):
    new_base_seed: Optional[int] = None
    dry_run: Optional[bool] = False

class RenderRequest(BaseModel):
    banner_headline: Optional[str] = None
    banner_cta: Optional[str] = None
    logo_path: Optional[str] = None
    crossfade_sec: Optional[float] = None
    keep_generated_audio: Optional[bool] = True
    music_path: Optional[str] = None
    voiceover_path: Optional[str] = None
    dry_run: Optional[bool] = False

class UploadResponse(BaseModel):
    path: str
    filename: str
    content_type: Optional[str] = None

# In-memory store for V1 (replace with Postgres in V1.1)
JOBS: Dict[str, Dict] = {}
# In-memory jobs for project-based V2 (TODO: replace with persistent queue)
PROJECT_JOBS: Dict[str, Dict] = {}
UPLOAD_REQUESTS: Dict[str, List[float]] = {}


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

    # Primary source: first valid organic result.
    first_organic = None
    for item in organic_results:
        if not isinstance(item, dict):
            continue
        if item.get("title") or item.get("link") or item.get("snippet"):
            first_organic = item
            break

    if first_organic:
        picked["name"] = first_organic.get("title") or first_organic.get("source")
        picked["website"] = first_organic.get("link")
        picked["description"] = first_organic.get("snippet")
        picked["domain"] = first_organic.get("domain")
        picked["confidence"] = "high"
    elif not knowledge_graph:
        raise HTTPException(status_code=404, detail="No results found")

    # Secondary fallback: knowledge_graph only when organic is missing fields.
    if not picked["name"]:
        picked["name"] = knowledge_graph.get("title") or knowledge_graph.get("name")
    if not picked["website"]:
        picked["website"] = knowledge_graph.get("website")
    if not picked["description"]:
        picked["description"] = knowledge_graph.get("description")
    if not picked["category"]:
        picked["category"] = knowledge_graph.get("type") or knowledge_graph.get("category")
    if not picked["phone"]:
        picked["phone"] = knowledge_graph.get("phone")
    if not picked["address"]:
        picked["address"] = knowledge_graph.get("address")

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

    if not picked["website"] and is_url_or_domain(q):
        picked["website"] = q if q.startswith(("http://", "https://")) else f"https://{q}"

    picked["domain"] = picked["domain"] or parse_domain(picked["website"]) or (parse_domain(q) if is_url_or_domain(q) else None)
    if first_organic or (picked["domain"] and is_url_or_domain(q) and picked["domain"] == parse_domain(q)):
        picked["confidence"] = "high"

    if knowledge_graph and knowledge_graph.get("email"):
        picked["email"] = knowledge_graph.get("email")
    else:
        picked["email"] = await fetch_homepage_and_extract_email(picked["website"])

    return ResolvedBusiness(query=q, picked=ResolvedBusinessPicked(**picked))


def build_ad_prompt(resolved: ResolvedBusiness) -> str:
    picked = resolved.picked
    name = picked.name or "This business"
    category = picked.category or "business"
    description = picked.description or "premium service"

    prompt = (
        "8-second 16:9 premium cinematic commercial. "
        "High-end brand visuals, smooth camera movement, professional lighting. "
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
    Docs: POST /google/veo3-fast
    """
    url = f"{WAVESPEED_BASE_URL}/google/veo3-fast"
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


@app.get("/jobs/{job_id}")
async def get_job(job_id: str):
    job = JOBS.get(job_id)
    if job:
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

    project_job = PROJECT_JOBS.get(job_id)
    if project_job:
        return JobResponse(
            jobId=job_id,
            status=project_job["status"],
            jobType=project_job.get("type"),
            projectId=project_job.get("project_id"),
            segmentIndex=project_job.get("segment_index"),
            outputPath=project_job.get("output_path"),
            error=project_job.get("error"),
        )

    persisted = get_job_status(job_id)
    if persisted:
        return JobResponse(
            jobId=job_id,
            status=persisted["status"],
            jobType="project",
            projectId=persisted["project_id"],
        )

    raise HTTPException(status_code=404, detail="Job not found")


@app.get("/healthz")
async def healthz():
    return {"ok": True, "ffmpeg": bool(FFMPEG_PATH), "ffmpeg_path": FFMPEG_PATH}


@app.on_event("startup")
async def cleanup_startup():
    _cleanup_old_files(os.path.join("data", "assets", "tmp"), CLEANUP_MAX_AGE_HOURS)
    _cleanup_old_files(os.path.join("data", "assets", "renders"), CLEANUP_MAX_AGE_HOURS)
    _cleanup_old_files(os.path.join("data", "assets", "uploads", "logo"), CLEANUP_MAX_AGE_HOURS)
    _cleanup_old_files(os.path.join("data", "assets", "uploads", "music"), CLEANUP_MAX_AGE_HOURS)
    _cleanup_old_files(os.path.join("data", "assets", "uploads", "voiceover"), CLEANUP_MAX_AGE_HOURS)


@app.get("/resolve", response_model=ResolvedBusiness)
async def resolve(q: str = Query(..., min_length=2, max_length=200)):
    return await resolve_brand_via_searchapi(q)


def _safe_ext(filename: str) -> str:
    base = os.path.basename(filename)
    _, ext = os.path.splitext(base)
    return ext.lower() if ext else ""


def _require_api_key(x_api_key: Optional[str]) -> None:
    if not ADMIN_API_KEY:
        return
    if not x_api_key or x_api_key != ADMIN_API_KEY:
        raise HTTPException(status_code=401, detail="Unauthorized")


def _cleanup_old_files(path: str, max_age_hours: int) -> None:
    if max_age_hours <= 0:
        return
    if not os.path.isdir(path):
        return
    cutoff = time.time() - (max_age_hours * 3600)
    for name in os.listdir(path):
        fp = os.path.join(path, name)
        try:
            if os.path.isfile(fp) and os.path.getmtime(fp) < cutoff:
                os.remove(fp)
        except Exception:
            continue


def _rate_limit_upload(client_ip: str) -> None:
    now = time.time()
    timestamps = UPLOAD_REQUESTS.get(client_ip, [])
    timestamps = [t for t in timestamps if now - t < UPLOAD_RATE_WINDOW]
    if len(timestamps) >= UPLOAD_RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many uploads. Please wait.")
    timestamps.append(now)
    UPLOAD_REQUESTS[client_ip] = timestamps


@app.post("/assets/upload", response_model=UploadResponse)
async def upload_asset(
    file: UploadFile = File(...),
    kind: str = Form(...),
    x_api_key: Optional[str] = Header(default=None),
):
    _require_api_key(x_api_key)
    client_ip = "unknown"
    try:
        client_ip = (file.headers.get("x-forwarded-for") or "").split(",")[0].strip() or client_ip
    except Exception:
        pass
    _rate_limit_upload(client_ip)
    kind = kind.lower()
    if kind not in {"logo", "music", "voiceover"}:
        raise HTTPException(status_code=400, detail="Invalid kind. Use logo|music|voiceover.")

    ext = _safe_ext(file.filename or "")
    if not ext:
        raise HTTPException(status_code=400, detail="File extension required.")

    allowed = {
        "logo": {".png", ".jpg", ".jpeg"},
        "music": {".mp3", ".wav", ".m4a"},
        "voiceover": {".mp3", ".wav", ".m4a"},
    }
    if ext not in allowed[kind]:
        raise HTTPException(status_code=400, detail="File type not allowed.")

    if file.content_type:
        valid_types = {
            "logo": {"image/png", "image/jpeg"},
            "music": {"audio/mpeg", "audio/wav", "audio/x-wav", "audio/mp4"},
            "voiceover": {"audio/mpeg", "audio/wav", "audio/x-wav", "audio/mp4"},
        }
        if file.content_type not in valid_types[kind]:
            raise HTTPException(status_code=400, detail="Invalid content type.")

    safe_dir = os.path.join("data", "assets", "uploads", kind)
    os.makedirs(safe_dir, exist_ok=True)

    filename = f"{uuid.uuid4().hex}{ext}"
    out_path = os.path.join(safe_dir, filename)

    max_bytes = UPLOAD_MAX_MB * 1024 * 1024
    size = 0
    with open(out_path, "wb") as f:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            if size > max_bytes:
                f.close()
                try:
                    os.remove(out_path)
                except Exception:
                    pass
                raise HTTPException(status_code=413, detail="File too large.")
            f.write(chunk)

    return UploadResponse(path=out_path, filename=filename, content_type=file.content_type)


@app.get("/assets/list")
async def list_assets(kind: Optional[str] = None, x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    base_dir = os.path.join("data", "assets", "uploads")
    if kind:
        kind = kind.lower()
        if kind not in {"logo", "music", "voiceover"}:
            raise HTTPException(status_code=400, detail="Invalid kind. Use logo|music|voiceover.")
        base_dir = os.path.join(base_dir, kind)

    if not os.path.isdir(base_dir):
        return {"assets": []}

    assets = []
    for root, _, files in os.walk(base_dir):
        for name in files:
            assets.append(os.path.join(root, name))
    return {"assets": assets}


# -------- V2 Project-based long ad generation (Python only) --------

def _plan_segments(duration_seconds: int) -> List[Segment]:
    count = math.ceil(duration_seconds / 7)
    beats: List[str]
    if count == 1:
        beats = ["hook"]
    elif count == 2:
        beats = ["hook", "cta"]
    elif count == 3:
        beats = ["hook", "solution", "cta"]
    else:
        beats = ["hook", "solution", "proof"] + ["cta"] * (count - 3)

    segments: List[Segment] = []
    for i in range(count):
        duration = 7 if i < count - 1 else max(6, duration_seconds - 7 * (count - 1))
        segments.append(
            Segment(
                index=i,
                beat=beats[i],
                duration_seconds=duration,
                seed=0,
                prompt="",
                status="queued",
            )
        )
    return segments


def _create_project_from_request(req: ProjectCreateRequest) -> Project:
    project_id = str(uuid.uuid4())
    base_seed = req.base_seed if req.base_seed is not None else int(time.time()) % 1_000_000_000

    address = req.address if req.address_source == "knowledge_graph" else None
    address_source = req.address_source if req.address_source == "knowledge_graph" else None

    segments = _plan_segments(req.duration_seconds)

    project = Project(
        id=project_id,
        created_at=time.time(),
        updated_at=time.time(),
        name=req.name,
        duration_seconds=req.duration_seconds,
        base_seed=base_seed,
        company_name=req.company_name,
        website=req.website,
        phone=req.phone,
        email=req.email,
        address=address,
        address_source=address_source,
        offer_headline=req.offer_headline,
        offer_benefits=req.offer_benefits,
        offer_cta=req.offer_cta,
        visual_style=req.visual_style,
        segments=segments,
    )

    # Fill seeds and prompts
    for seg in project.segments:
        seg.seed = derive_seed(project.id, project.base_seed, seg.index)
        seg.prompt = build_segment_prompt(project, seg)

    return project


@app.post("/projects", response_model=ProjectCreateResponse)
async def create_project(req: ProjectCreateRequest, x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    project = _create_project_from_request(req)
    save_project(project)
    return ProjectCreateResponse(project_id=project.id, segment_count=len(project.segments))


@app.get("/projects/{project_id}")
async def get_project(project_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@app.get("/projects/{project_id}/segments")
async def list_segments(project_id: str, x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")
    return {"project_id": project.id, "segments": [s.model_dump() for s in project.segments]}


@app.post("/projects/{project_id}/generate")
async def generate_segments(project_id: str, req: GenerateRequest = GenerateRequest(), x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    if not WAVESPEED_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: WAVESPEED_API_KEY missing")
    if REQUIRE_FFMPEG and not FFMPEG_PATH:
        raise HTTPException(
            status_code=500,
            detail="FFmpeg not found. Install ffmpeg or set FFMPEG_PATH before generating segments.",
        )
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")

    if req.dry_run:
        return {
            "project_id": project.id,
            "segments": [
                {"index": s.index, "seed": s.seed, "prompt": s.prompt, "duration_seconds": s.duration_seconds}
                for s in project.segments
            ],
        }

    job_id = str(uuid.uuid4())
    PROJECT_JOBS[job_id] = {"status": "queued", "type": "project_generate", "project_id": project_id}
    update_job_status(project, job_id, "queued")

    async def _run():
        PROJECT_JOBS[job_id]["status"] = "running"
        update_job_status(project, job_id, "running")
        try:
            os.makedirs(os.path.join("data", "assets", "segments"), exist_ok=True)
            for seg in project.segments:
                if seg.status == "done" and seg.clip_path and not req.force:
                    continue
                task_id = await submit_wavespeed_v2(seg.prompt, seg.seed, seg.duration_seconds, "16:9")
                url = await poll_wavespeed_v2(task_id)
                out_path = os.path.join("data", "assets", "segments", f"{project.id}_{seg.index}.mp4")
                await download_wavespeed_v2(url, out_path)
                seg.status = "done"
                seg.clip_path = out_path
                seg.last_error = None
                save_project(project)

            PROJECT_JOBS[job_id]["status"] = "done"
            update_job_status(project, job_id, "done")
        except Exception as e:
            logger.exception("Project generation failed: %s", e)
            PROJECT_JOBS[job_id]["status"] = "failed"
            PROJECT_JOBS[job_id]["error"] = str(e)
            update_job_status(project, job_id, "failed")

    asyncio.create_task(_run())
    return {"jobId": job_id}


@app.post("/projects/{project_id}/segments/{segment_index}/refine")
async def refine_segment(project_id: str, segment_index: int, req: RefineRequest, x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    if not WAVESPEED_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: WAVESPEED_API_KEY missing")
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")

    if segment_index < 0 or segment_index >= len(project.segments):
        raise HTTPException(status_code=404, detail="Segment not found")

    seg = project.segments[segment_index]
    seg.prompt = build_segment_prompt(project, seg, prompt_delta=req.prompt_delta)
    seg.status = "queued"
    save_project(project)

    if req.dry_run:
        return {"segment_index": seg.index, "seed": seg.seed, "prompt": seg.prompt}

    job_id = str(uuid.uuid4())
    PROJECT_JOBS[job_id] = {
        "status": "queued",
        "type": "project_refine",
        "project_id": project_id,
        "segment_index": segment_index,
    }
    update_job_status(project, job_id, "queued")

    async def _run():
        PROJECT_JOBS[job_id]["status"] = "running"
        update_job_status(project, job_id, "running")
        try:
            task_id = await submit_wavespeed_v2(seg.prompt, seg.seed, seg.duration_seconds, "16:9")
            url = await poll_wavespeed_v2(task_id)
            out_path = os.path.join("data", "assets", "segments", f"{project.id}_{seg.index}.mp4")
            await download_wavespeed_v2(url, out_path)
            seg.status = "done"
            seg.clip_path = out_path
            seg.last_error = None
            save_project(project)

            PROJECT_JOBS[job_id]["status"] = "done"
            update_job_status(project, job_id, "done")
        except Exception as e:
            logger.exception("Project refine failed: %s", e)
            PROJECT_JOBS[job_id]["status"] = "failed"
            PROJECT_JOBS[job_id]["error"] = str(e)
            update_job_status(project, job_id, "failed")

    asyncio.create_task(_run())
    return {"jobId": job_id}


@app.post("/projects/{project_id}/variation")
async def new_variation(project_id: str, req: VariationRequest = VariationRequest(), x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    if not WAVESPEED_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: WAVESPEED_API_KEY missing")
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")

    new_base_seed = req.new_base_seed if req.new_base_seed is not None else int(time.time()) % 1_000_000_000
    if req.dry_run:
        preview_segments = []
        for seg in project.segments:
            seed = derive_seed(project.id, new_base_seed, seg.index)
            prompt = build_segment_prompt(project, seg)
            preview_segments.append({"index": seg.index, "seed": seed, "prompt": prompt})
        return {"project_id": project.id, "base_seed": new_base_seed, "segments": preview_segments}

    project.base_seed = new_base_seed

    for seg in project.segments:
        seg.seed = derive_seed(project.id, project.base_seed, seg.index)
        seg.prompt = build_segment_prompt(project, seg)
        seg.status = "queued"
        seg.clip_path = None

    save_project(project)

    job_id = str(uuid.uuid4())
    PROJECT_JOBS[job_id] = {"status": "queued", "type": "project_variation", "project_id": project_id}
    update_job_status(project, job_id, "queued")

    async def _run():
        PROJECT_JOBS[job_id]["status"] = "running"
        update_job_status(project, job_id, "running")
        try:
            for seg in project.segments:
                task_id = await submit_wavespeed_v2(seg.prompt, seg.seed, seg.duration_seconds, "16:9")
                url = await poll_wavespeed_v2(task_id)
                out_path = os.path.join("data", "assets", "segments", f"{project.id}_{seg.index}.mp4")
                await download_wavespeed_v2(url, out_path)
                seg.status = "done"
                seg.clip_path = out_path
                seg.last_error = None
                save_project(project)

            PROJECT_JOBS[job_id]["status"] = "done"
            update_job_status(project, job_id, "done")
        except Exception as e:
            logger.exception("Project variation failed: %s", e)
            PROJECT_JOBS[job_id]["status"] = "failed"
            PROJECT_JOBS[job_id]["error"] = str(e)
            update_job_status(project, job_id, "failed")

    asyncio.create_task(_run())
    return {"jobId": job_id}


@app.post("/projects/{project_id}/render")
async def render_project(project_id: str, req: RenderRequest = RenderRequest(), x_api_key: Optional[str] = Header(default=None)):
    _require_api_key(x_api_key)
    try:
        project = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found")

    if not FFMPEG_PATH:
        raise HTTPException(
            status_code=500,
            detail="FFmpeg not found. Install ffmpeg or set FFMPEG_PATH on the server.",
        )

    if any(seg.status != "done" or not seg.clip_path for seg in project.segments):
        raise HTTPException(status_code=400, detail="All segments must be generated before rendering")

    if req.dry_run:
        return {
            "project_id": project.id,
            "input_clips": [seg.clip_path for seg in project.segments if seg.clip_path],
            "banner_headline": req.banner_headline or project.offer_headline,
            "banner_cta": req.banner_cta or project.offer_cta,
            "logo_path": req.logo_path,
            "music_path": req.music_path,
            "voiceover_path": req.voiceover_path,
        }

    job_id = str(uuid.uuid4())
    PROJECT_JOBS[job_id] = {"status": "queued", "type": "project_render", "project_id": project_id}
    update_job_status(project, job_id, "queued")

    async def _run():
        PROJECT_JOBS[job_id]["status"] = "running"
        update_job_status(project, job_id, "running")
        try:
            os.makedirs(os.path.join("data", "assets", "renders"), exist_ok=True)
            input_clips = [seg.clip_path for seg in project.segments if seg.clip_path]
            output_path = os.path.join("data", "assets", "renders", f"{project.id}_{int(time.time())}.mp4")

            contact_parts = [project.company_name, project.website, project.phone]
            if project.address_source == "knowledge_graph" and project.address:
                contact_parts.append(project.address)
            if project.email:
                contact_parts.append(project.email)
            contact_line = " | ".join([p for p in contact_parts if p])

            _cleanup_old_files(os.path.join("data", "assets", "tmp"), CLEANUP_MAX_AGE_HOURS)
            _cleanup_old_files(os.path.join("data", "assets", "renders"), CLEANUP_MAX_AGE_HOURS)

            render_final_video(
                input_clips=input_clips,
                output_path=output_path,
                contact_line=contact_line,
                banner_headline=req.banner_headline or project.offer_headline,
                banner_cta=req.banner_cta or project.offer_cta,
                logo_path=req.logo_path,
                website_url=project.website,
                crossfade_sec=req.crossfade_sec,
                durations=[seg.duration_seconds for seg in project.segments],
                music_path=req.music_path,
                voiceover_path=req.voiceover_path,
                keep_generated_audio=bool(req.keep_generated_audio),
                ffmpeg_path=FFMPEG_PATH,
            )

            PROJECT_JOBS[job_id]["status"] = "done"
            PROJECT_JOBS[job_id]["output_path"] = output_path
            update_job_status(project, job_id, "done")
        except Exception as e:
            logger.exception("Project render failed: %s", e)
            PROJECT_JOBS[job_id]["status"] = "failed"
            PROJECT_JOBS[job_id]["error"] = str(e)
            update_job_status(project, job_id, "failed")

    asyncio.create_task(_run())
    return {"jobId": job_id}

