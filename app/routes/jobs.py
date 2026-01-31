from fastapi import APIRouter, HTTPException

from ..db import db_session
from ..models import Job
from ..schemas import JobResponse

router = APIRouter()


@router.get("/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str):
    with db_session() as session:
        job = session.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return JobResponse(
            id=job.id,
            status=job.status,
            progress=job.progress,
            video_url=job.video_url,
            error=job.error,
        )


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    with db_session() as session:
        job = session.get(Job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        job.cancelled = 1
        session.add(job)
        return {"id": job.id, "status": job.status, "cancelled": True}
