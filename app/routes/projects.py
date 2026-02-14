import asyncio
import math
import time
import uuid
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from sqlalchemy import select
import logging

from ..db import db_session
from ..models import Project, Segment, Job
from ..schemas import (
    ProjectCreateRequest,
    ProjectCreateResponse,
    ProjectOut,
    SegmentOut,
    GenerateRequest,
    RefineRequest,
    VariationRequest,
    RenderRequest,
)
from seed import derive_seed
from prompt_builder import build_segment_prompt
from wavespeed_client import (
    submit_text_to_video as submit_wavespeed,
    poll_result as poll_wavespeed,
    download_video as download_wavespeed,
)
from ..queue import get_queue
from ..storage import is_r2_configured, upload_file

router = APIRouter()
logger = logging.getLogger("tadnar.api")

WAVESPEED_API_KEY = None  # provided by client module via env
DEFAULT_DURATION = int(__import__("os").getenv("DEFAULT_DURATION", "8"))


def _plan_segments(duration_seconds: int) -> List[Segment]:
    count = math.ceil(duration_seconds / 7)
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


def _project_to_schema(project: Project, segments: List[Segment]) -> ProjectOut:
    return ProjectOut(
        id=project.id,
        name=project.name,
        duration_seconds=project.duration_seconds,
        base_seed=project.base_seed,
        company_name=project.company_name,
        website=project.website,
        phone=project.phone,
        email=project.email,
        address=project.address,
        address_source=project.address_source,
        offer_headline=project.offer_headline,
        offer_benefits=project.offer_benefits,
        offer_cta=project.offer_cta,
        visual_style=project.visual_style,
        render_video_url=project.render_video_url,
        segments=[
            SegmentOut(
                index=s.index,
                beat=s.beat,
                duration_seconds=s.duration_seconds,
                seed=s.seed,
                prompt=s.prompt,
                status=s.status,
                segment_video_url=s.segment_video_url,
                last_error=s.last_error,
            )
            for s in segments
        ],
    )


@router.post("/projects", response_model=ProjectCreateResponse)
async def create_project(req: ProjectCreateRequest):
    project_id = str(uuid.uuid4())
    base_seed = req.base_seed if req.base_seed is not None else int(time.time()) % 1_000_000_000

    address = req.address if req.address_source == "knowledge_graph" else None
    address_source = req.address_source if req.address_source == "knowledge_graph" else None

    with db_session() as session:
        project = Project(
            id=project_id,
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
        )
        session.add(project)
        segments = _plan_segments(req.duration_seconds)
        for seg in segments:
            seg.seed = derive_seed(project_id, base_seed, seg.index)
            seg.prompt = build_segment_prompt(project, seg)
            seg.project_id = project_id
            session.add(seg)
    return ProjectCreateResponse(project_id=project_id, segment_count=len(segments))


@router.get("/projects/{project_id}", response_model=ProjectOut)
async def get_project(project_id: str):
    with db_session() as session:
        project = session.get(Project, project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        segments = list(session.scalars(select(Segment).where(Segment.project_id == project_id).order_by(Segment.index)))
        return _project_to_schema(project, segments)


@router.post("/projects/{project_id}/generate")
async def generate_segments(project_id: str, req: GenerateRequest = GenerateRequest()):
    with db_session() as session:
        project = session.get(Project, project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        segments = list(session.scalars(select(Segment).where(Segment.project_id == project_id).order_by(Segment.index)))
        if not segments:
            raise HTTPException(status_code=400, detail="No segments to generate")

        if req.dry_run:
            return {"project_id": project_id, "segments": [{"index": s.index, "seed": s.seed, "prompt": s.prompt} for s in segments]}

        job_id = str(uuid.uuid4())
        job = Job(id=job_id, job_type="project_generate", status="queued", project_id=project_id)
        session.add(job)

    async def _run():
        with db_session() as session:
            job = session.get(Job, job_id)
            if job:
                job.status = "running"
                job.progress = 5
                session.add(job)

        try:
            with db_session() as session:
                segments = list(session.scalars(select(Segment).where(Segment.project_id == project_id).order_by(Segment.index)))
                segment_ids = [s.id for s in segments]

            for seg_id in segment_ids:
                with db_session() as session:
                    seg = session.get(Segment, seg_id)
                    if not seg:
                        continue
                    if seg.status == "done" and seg.segment_video_url and not req.force:
                        continue
                    prompt = seg.prompt
                    seed = seg.seed
                    duration = seg.duration_seconds
                task_id = await submit_wavespeed(prompt, seed, duration, "16:9")
                url = await poll_wavespeed(task_id)
                out_path = f"data/assets/segments/{project_id}_{seg.index}.mp4"
                __import__("os").makedirs("data/assets/segments", exist_ok=True)
                await download_wavespeed(url, out_path)
                video_url = upload_file(out_path, key=f"segments/{project_id}_{seg.index}.mp4") if is_r2_configured() else out_path
                with db_session() as session:
                    db_seg = session.get(Segment, seg_id)
                    if db_seg:
                        db_seg.status = "done"
                        db_seg.segment_video_url = video_url
                        db_seg.last_error = None
                        session.add(db_seg)

            with db_session() as session:
                job = session.get(Job, job_id)
                if job:
                    job.status = "done"
                    job.progress = 100
                    session.add(job)
        except Exception as exc:
            with db_session() as session:
                job = session.get(Job, job_id)
                if job:
                    job.status = "failed"
                    job.error = str(exc)
                    session.add(job)

    asyncio.create_task(_run())
    return {"job_id": job_id}


@router.post("/projects/{project_id}/segments/{segment_index}/refine")
async def refine_segment(project_id: str, segment_index: int, req: RefineRequest):
    with db_session() as session:
        segment = session.scalar(select(Segment).where(Segment.project_id == project_id, Segment.index == segment_index))
        project = session.get(Project, project_id)
        if not project or not segment:
            raise HTTPException(status_code=404, detail="Segment not found")

        segment.prompt = build_segment_prompt(project, segment, prompt_delta=req.prompt_delta)
        segment.status = "queued"
        segment_id = segment.id
        session.add(segment)

        if req.dry_run:
            return {"segment_index": segment.index, "seed": segment.seed, "prompt": segment.prompt}

        job_id = str(uuid.uuid4())
        job = Job(id=job_id, job_type="project_refine", status="queued", project_id=project_id, segment_index=segment_index)
        session.add(job)

    async def _run():
        with db_session() as session:
            job = session.get(Job, job_id)
            if job:
                job.status = "running"
                job.progress = 5
                session.add(job)
        try:
            with db_session() as session:
                seg = session.get(Segment, segment_id)
                if not seg:
                    raise RuntimeError("Segment not found")
                prompt = seg.prompt
                seed = seg.seed
                duration = seg.duration_seconds
                index = seg.index
            task_id = await submit_wavespeed(prompt, seed, duration, "16:9")
            url = await poll_wavespeed(task_id)
            out_path = f"data/assets/segments/{project_id}_{index}.mp4"
            __import__("os").makedirs("data/assets/segments", exist_ok=True)
            await download_wavespeed(url, out_path)
            video_url = upload_file(out_path, key=f"segments/{project_id}_{index}.mp4") if is_r2_configured() else out_path
            with db_session() as session:
                seg = session.get(Segment, segment_id)
                if seg:
                    seg.status = "done"
                    seg.segment_video_url = video_url
                    seg.last_error = None
                    session.add(seg)
                job = session.get(Job, job_id)
                if job:
                    job.status = "done"
                    job.progress = 100
                    session.add(job)
        except Exception as exc:
            with db_session() as session:
                job = session.get(Job, job_id)
                if job:
                    job.status = "failed"
                    job.error = str(exc)
                    session.add(job)

    asyncio.create_task(_run())
    return {"job_id": job_id}


@router.post("/projects/{project_id}/variation")
async def new_variation(project_id: str, req: VariationRequest = VariationRequest()):
    with db_session() as session:
        project = session.get(Project, project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        segments = list(session.scalars(select(Segment).where(Segment.project_id == project_id).order_by(Segment.index)))
        new_base_seed = req.new_base_seed if req.new_base_seed is not None else int(time.time()) % 1_000_000_000

        if req.dry_run:
            preview = []
            for seg in segments:
                seed = derive_seed(project_id, new_base_seed, seg.index)
                prompt = build_segment_prompt(project, seg)
                preview.append({"index": seg.index, "seed": seed, "prompt": prompt})
            return {"project_id": project_id, "base_seed": new_base_seed, "segments": preview}

        project.base_seed = new_base_seed
        session.add(project)
        segment_ids = []
        for seg in segments:
            seg.seed = derive_seed(project_id, new_base_seed, seg.index)
            seg.prompt = build_segment_prompt(project, seg)
            seg.status = "queued"
            seg.segment_video_url = None
            segment_ids.append(seg.id)
            session.add(seg)

        job_id = str(uuid.uuid4())
        job = Job(id=job_id, job_type="project_variation", status="queued", project_id=project_id)
        session.add(job)

    async def _run():
        with db_session() as session:
            job = session.get(Job, job_id)
            if job:
                job.status = "running"
                job.progress = 5
                session.add(job)
        try:
            for seg_id in segment_ids:
                with db_session() as session:
                    seg = session.get(Segment, seg_id)
                    if not seg:
                        continue
                    prompt = seg.prompt
                    seed = seg.seed
                    duration = seg.duration_seconds
                    index = seg.index
                task_id = await submit_wavespeed(prompt, seed, duration, "16:9")
                url = await poll_wavespeed(task_id)
                out_path = f"data/assets/segments/{project_id}_{index}.mp4"
                __import__("os").makedirs("data/assets/segments", exist_ok=True)
                await download_wavespeed(url, out_path)
                video_url = upload_file(out_path, key=f"segments/{project_id}_{index}.mp4") if is_r2_configured() else out_path
                with db_session() as session:
                    db_seg = session.get(Segment, seg_id)
                    if db_seg:
                        db_seg.status = "done"
                        db_seg.segment_video_url = video_url
                        db_seg.last_error = None
                        session.add(db_seg)
            with db_session() as session:
                job = session.get(Job, job_id)
                if job:
                    job.status = "done"
                    job.progress = 100
                    session.add(job)
        except Exception as exc:
            with db_session() as session:
                job = session.get(Job, job_id)
                if job:
                    job.status = "failed"
                    job.error = str(exc)
                    session.add(job)

    asyncio.create_task(_run())
    return {"job_id": job_id}


@router.post("/projects/{project_id}/render", status_code=202)
async def render_project(project_id: str, req: RenderRequest = RenderRequest()):
    with db_session() as session:
        project = session.get(Project, project_id)
        if not project:
            raise HTTPException(status_code=404, detail="Project not found")
        segments = list(session.scalars(select(Segment).where(Segment.project_id == project_id)))
        if not segments or any(s.status != "done" or not s.segment_video_url for s in segments):
            raise HTTPException(status_code=400, detail="All segments must be generated before rendering")

        job_id = str(uuid.uuid4())
        job = Job(id=job_id, job_type="project_render", status="queued", project_id=project_id)
        session.add(job)

    queue = get_queue()
    logger.info("Enqueue render job_id=%s project_id=%s", job_id, project_id)
    queue.enqueue("app.tasks.render_project_job", job_id, job_id=job_id, voiceover_text=req.voiceover_text)
    return {"job_id": job_id}
