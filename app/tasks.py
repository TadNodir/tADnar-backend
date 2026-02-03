import os
import tempfile
import shutil
import uuid
import logging
from typing import List, Optional

import httpx
import subprocess
from sqlalchemy import select

from .db import db_session
from .models import Job, Project, Segment
from .storage import is_r2_configured, upload_file
from .services.logodev import resolve_logo
from .services.endcard import (
    build_endcard_video,
    append_endcard_with_transition,
    concat_fallback,
)

logger = logging.getLogger("tadnar.worker")


def _is_url(value: str) -> bool:
    return value.startswith("http://") or value.startswith("https://")


def _download_to_path(url: str, target_path: str) -> None:
    with httpx.stream("GET", url, timeout=60) as response:
        response.raise_for_status()
        with open(target_path, "wb") as f:
            for chunk in response.iter_bytes():
                f.write(chunk)


def _collect_segment_paths(segments: List[Segment], tmp_dir: str) -> List[str]:
    paths: List[str] = []
    for seg in segments:
        if not seg.segment_video_url:
            raise RuntimeError(f"Segment {seg.index} missing video_url")
        if _is_url(seg.segment_video_url):
            target = os.path.join(tmp_dir, f"segment-{seg.index}.mp4")
            _download_to_path(seg.segment_video_url, target)
            paths.append(target)
        else:
            paths.append(seg.segment_video_url)
    return paths


def _resolve_ffmpeg_path() -> str:
    env_path = os.getenv("FFMPEG_PATH", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    if env_path:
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
        raise RuntimeError("ffmpeg not found. Set FFMPEG_PATH or install ffmpeg.")


def _concat_demuxer(ffmpeg_path: str, input_clips: List[str], output_path: str) -> None:
    concat_path = os.path.join(os.path.dirname(output_path), f"concat-{uuid.uuid4().hex}.txt")
    with open(concat_path, "w", encoding="utf-8") as f:
        for clip in input_clips:
            safe_clip = clip.replace("'", "'\\''")
            f.write("file '{}'\n".format(safe_clip))
    try:
        subprocess.run(
            [
                ffmpeg_path,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                concat_path,
                "-c",
                "copy",
                "-movflags",
                "+faststart",
                output_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except subprocess.CalledProcessError:
        # Fallback to re-encode when stream copy fails.
        subprocess.run(
            [
                ffmpeg_path,
                "-y",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                concat_path,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                output_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    finally:
        try:
            os.remove(concat_path)
        except Exception:
            pass


def _maybe_public_url(local_path: str) -> str:
    base_url = os.getenv("STORAGE_PUBLIC_BASE_URL", "").rstrip("/")
    if base_url:
        rel = local_path.replace("\\", "/").lstrip("/")
        return f"{base_url}/{rel}"
    return local_path


def render_project_job(job_id: str) -> None:
    with db_session() as session:
        job = session.get(Job, job_id)
        if not job:
            raise RuntimeError("Job not found")
        if job.cancelled:
            job.status = "failed"
            job.error = "Job cancelled."
            session.add(job)
            return
        job.status = "running"
        job.progress = 5
        session.add(job)

    try:
        with db_session() as session:
            job = session.get(Job, job_id)
            project = session.get(Project, job.project_id) if job else None
            if not project:
                raise RuntimeError("Project not found")
            if job.cancelled:
                job.status = "failed"
                job.error = "Job cancelled."
                session.add(job)
                return

            segments = list(session.scalars(select(Segment).where(Segment.project_id == project.id).order_by(Segment.index)))
            if not segments or any(s.status != "done" or not s.segment_video_url for s in segments):
                raise RuntimeError("All segments must be generated before rendering")

            with tempfile.TemporaryDirectory(prefix="render-") as tmp_dir:
                input_clips = _collect_segment_paths(segments, tmp_dir)
                output_dir = os.path.join("data", "assets", "renders")
                os.makedirs(output_dir, exist_ok=True)
                output_path = os.path.join(output_dir, f"{project.id}_{uuid.uuid4().hex}.mp4")
                logger.info("Render job %s output_path=%s", job_id, output_path)

                contact_parts = [project.company_name, project.website, project.phone]
                if project.address_source == "knowledge_graph" and project.address:
                    contact_parts.append(project.address)
                if project.email:
                    contact_parts.append(project.email)
                contact_line = " | ".join([p for p in contact_parts if p])

                job.progress = 25
                session.add(job)

                ffmpeg_path = _resolve_ffmpeg_path()
                _concat_demuxer(ffmpeg_path, input_clips, output_path)

                final_path = output_path
                logo_path = None
                try:
                    endcard_duration = float(os.getenv("ENDCARD_DURATION", "2.5"))
                    if endcard_duration < 2.0 or endcard_duration > 3.5:
                        endcard_duration = 2.5
                    logo_path = resolve_logo(project.name, project.company_name, project.website)
                    endcard_path = os.path.join(tmp_dir, f"endcard-{uuid.uuid4().hex}.mp4")
                    endcard_clip = build_endcard_video(
                        ffmpeg_path=ffmpeg_path,
                        out_path=endcard_path,
                        duration=endcard_duration,
                        width=1920,
                        height=1080,
                        company_name=project.company_name,
                        website=project.website,
                        email=project.email,
                        phone=project.phone,
                        address=project.address if project.address_source == "knowledge_graph" else None,
                        logo_path=logo_path,
                    )
                    with_endcard_path = os.path.join(output_dir, f"{project.id}_{uuid.uuid4().hex}_endcard.mp4")
                    transition_sec = float(os.getenv("ENDCARD_TRANSITION_SEC", "0.8"))
                    if transition_sec < 0.2 or transition_sec > 1.5:
                        transition_sec = 0.8
                    try:
                        final_path = append_endcard_with_transition(
                            ffmpeg_path=ffmpeg_path,
                            main_video_path=output_path,
                            endcard_path=endcard_clip,
                            out_path=with_endcard_path,
                            transition_sec=transition_sec,
                        )
                    except Exception as exc:
                        logger.warning("End-card xfade failed; trying concat. err=%s", exc)
                        final_path = concat_fallback(
                            ffmpeg_path=ffmpeg_path,
                            main_video_path=output_path,
                            endcard_path=endcard_clip,
                            out_path=with_endcard_path,
                        )
                    if not os.path.isfile(final_path):
                        final_path = output_path
                    logger.info("Render job %s endcard_path=%s final_path=%s", job_id, endcard_clip, final_path)
                except Exception as exc:
                    logger.warning("End-card generation failed; using original render. err=%s", exc)
                    final_path = output_path
                finally:
                    if logo_path:
                        try:
                            os.remove(logo_path)
                        except Exception:
                            pass

                job.progress = 90
                if is_r2_configured():
                    object_key = f"renders/{project.id}_{uuid.uuid4().hex}.mp4"
                    public_url = upload_file(final_path, key=object_key)
                    logger.info("Render job %s uploaded_url=%s", job_id, public_url)
                else:
                    public_url = _maybe_public_url(final_path)
                project.render_video_url = public_url
                job.video_url = public_url
                job.status = "done"
                job.progress = 100
                session.add(project)
                session.add(job)
    except Exception as exc:
        logger.exception("Render job failed: %s", exc)
        with db_session() as session:
            job = session.get(Job, job_id)
            if job:
                job.status = "failed"
                job.error = str(exc)
                session.add(job)
