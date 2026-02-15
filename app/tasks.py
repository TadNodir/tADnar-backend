import os
import tempfile
import shutil
import uuid
import logging
import hashlib
import json
import time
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
    concat_videos_scale,
)
from .services.ad_script import generate_ad_script, shorten_script_to_duration
from .services.tts_elevenlabs import synthesize_speech
from .services.audio_post import strip_audio, measure_duration, loop_or_trim_audio, mix_voiceover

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


def _pick_music_track(project_id: str) -> Optional[str]:
    enabled = os.getenv("ENABLE_MUSIC_BED", "false").lower() == "true"
    library_dir = os.getenv("MUSIC_LIBRARY_DIR", "").strip()
    if not enabled or not library_dir or not os.path.isdir(library_dir):
        return None
    tracks = [
        os.path.join(library_dir, f)
        for f in os.listdir(library_dir)
        if f.lower().endswith((".mp3", ".wav"))
    ]
    if not tracks:
        return None
    idx = int(hashlib.md5(project_id.encode("utf-8")).hexdigest(), 16) % len(tracks)
    return tracks[idx]


def render_project_job(job_id: str, voiceover_text: Optional[str] = None) -> None:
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
                        try:
                            final_path = concat_fallback(
                                ffmpeg_path=ffmpeg_path,
                                main_video_path=output_path,
                                endcard_path=endcard_clip,
                                out_path=with_endcard_path,
                            )
                        except Exception as concat_exc:
                            logger.warning("End-card concat failed; trying video-only concat. err=%s", concat_exc)
                            final_path = concat_videos_scale(
                                ffmpeg_path=ffmpeg_path,
                                clips=[output_path, endcard_clip],
                                out_path=with_endcard_path,
                                scale="1920:1080",
                            )
                    if not os.path.isfile(final_path):
                        final_path = output_path
                    logger.info("Render job %s endcard_final=%s", job_id, final_path)
                except Exception as exc:
                    logger.warning("End-card generation failed; using original render. err=%s", exc)
                    final_path = output_path
                finally:
                    if logo_path:
                        try:
                            os.remove(logo_path)
                        except Exception:
                            pass

                # Task 2: remove Veo audio + add optional VO/music
                voiced_path = final_path
                silent_path = None
                enable_voiceover = os.getenv("ENABLE_VOICEOVER", "true").lower() == "true"
                try:
                    if not enable_voiceover:
                        raise RuntimeError("Voiceover disabled by ENABLE_VOICEOVER")
                    duration_sec = measure_duration(final_path)
                    # Always target the actual final video length, with a 2s tail at the end.
                    target_voice_duration = max(2.0, duration_sec - 2.0)
                    logger.info(
                        "Render job %s final_video_duration=%.2fs target_voice_duration=%.2fs",
                        job_id,
                        duration_sec,
                        target_voice_duration,
                    )
                    silent_path = os.path.join(tmp_dir, f"silent-{uuid.uuid4().hex}.mp4")
                    strip_started = time.time()
                    strip_audio(final_path, silent_path)
                    logger.info("Render job %s strip audio %.2fs", job_id, time.time() - strip_started)

                    company_info = {
                        "name": project.company_name,
                        "website": project.website,
                        "email": project.email,
                        "phone": project.phone,
                        "address": project.address if project.address_source == "knowledge_graph" else None,
                        "key_offer": project.offer_headline or project.offer_benefits,
                        "industry": None,
                        "cta": project.offer_cta or "Learn more",
                    }

                    script_text = (voiceover_text or "").strip()
                    script_obj = {}
                    latest_script_path = os.path.join(output_dir, f"{project.id}_latest_ad_script.txt")
                    if not script_text and os.path.isfile(latest_script_path):
                        with open(latest_script_path, "r", encoding="utf-8") as f:
                            script_text = f.read().strip()

                    if not script_text:
                        script_started = time.time()
                        script_obj = generate_ad_script(company_info, target_voice_duration)
                        logger.info("Render job %s script generation %.2fs", job_id, time.time() - script_started)
                        script_text = script_obj["script"]

                    script_path = os.path.join(output_dir, f"{project.id}_{uuid.uuid4().hex}_ad_script.txt")
                    with open(script_path, "w", encoding="utf-8") as f:
                        f.write(script_text)
                    with open(latest_script_path, "w", encoding="utf-8") as f:
                        f.write(script_text)

                    voice_tmp = os.path.join(tmp_dir, f"voice-{uuid.uuid4().hex}.mp3")
                    voice_path = ""
                    tts_meta = {}
                    # Retry synthesis with progressively shorter rewrites to avoid hard audio cutoffs.
                    for attempt in range(3):
                        tts_started = time.time()
                        tts_meta = synthesize_speech(script_text, voice_tmp)
                        logger.info(
                            "Render job %s TTS attempt %s %.2fs",
                            job_id,
                            attempt + 1,
                            time.time() - tts_started,
                        )
                        voice_path = tts_meta["audio_path"]
                        voice_duration = measure_duration(voice_path)
                        if voice_duration <= target_voice_duration - 0.1:
                            break
                        script_started = time.time()
                        shorter_target = max(3.5, target_voice_duration - (0.6 + attempt * 0.4))
                        if voiceover_text:
                            script_text = shorten_script_to_duration(script_text, shorter_target)
                        else:
                            shortened = generate_ad_script(company_info, shorter_target)
                            script_text = shortened["script"]
                        logger.info(
                            "Render job %s script shorten attempt %s %.2fs",
                            job_id,
                            attempt + 1,
                            time.time() - script_started,
                        )
                        with open(script_path, "w", encoding="utf-8") as f:
                            f.write(script_text)
                        with open(latest_script_path, "w", encoding="utf-8") as f:
                            f.write(script_text)

                    music_track = _pick_music_track(project.id)
                    music_path = None
                    if music_track:
                        music_path = os.path.join(tmp_dir, f"music-{uuid.uuid4().hex}.aac")
                        loop_or_trim_audio(music_track, duration_sec, music_path)

                    target_lufs = float(os.getenv("TARGET_LOUDNESS_LUFS", "-16"))
                    ducking_db = float(os.getenv("DUCKING_DB", "10"))
                    music_gain_db = float(os.getenv("MUSIC_GAIN_DB", "-18"))

                    voiced_path = os.path.join(output_dir, f"{project.id}_{uuid.uuid4().hex}_vo.mp4")
                    mix_started = time.time()
                    mix_voiceover(
                        silent_path,
                        voice_path,
                        voiced_path,
                        music_path=music_path,
                        target_lufs=target_lufs,
                        ducking_db=ducking_db,
                        music_gain_db=music_gain_db,
                        duration_sec=target_voice_duration,
                    )
                    logger.info("Render job %s ffmpeg mix %.2fs", job_id, time.time() - mix_started)

                    meta_path = os.path.join(output_dir, f"{project.id}_{uuid.uuid4().hex}_vo_meta.json")
                    with open(meta_path, "w", encoding="utf-8") as f:
                        json.dump(
                            {
                                "provider": tts_meta.get("provider"),
                                "voice_id": tts_meta.get("voice_id"),
                                "duration_sec": duration_sec,
                                "script_len": len(script_text.split()),
                                "elapsed_sec": script_obj.get("elapsed_sec"),
                            },
                            f,
                            indent=2,
                        )
                except Exception as exc:
                    logger.warning("Voiceover pipeline failed; using silent/original render. err=%s", exc)
                    if silent_path and os.path.isfile(silent_path):
                        voiced_path = silent_path
                    else:
                        voiced_path = final_path

                final_path = voiced_path if os.path.isfile(voiced_path) else final_path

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
