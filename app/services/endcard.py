import os
import shutil
import subprocess
import uuid
from typing import Optional


def _resolve_ffprobe_path(ffmpeg_path: str) -> Optional[str]:
    if ffmpeg_path:
        base = os.path.basename(ffmpeg_path)
        if "ffmpeg" in base:
            probe = ffmpeg_path.replace("ffmpeg", "ffprobe")
            if os.path.isfile(probe):
                return probe
    return shutil.which("ffprobe")


def _probe_duration_seconds(ffmpeg_path: str, video_path: str) -> Optional[float]:
    ffprobe = _resolve_ffprobe_path(ffmpeg_path)
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=nokey=1:noprint_wrappers=1",
                video_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return float(result.stdout.strip())
    except Exception:
        return None


def _probe_has_audio(ffmpeg_path: str, video_path: str) -> Optional[bool]:
    ffprobe = _resolve_ffprobe_path(ffmpeg_path)
    if not ffprobe:
        return None
    try:
        result = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                video_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return bool(result.stdout.strip())
    except Exception:
        return None


def _escape_drawtext(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def build_endcard_video(
    *,
    ffmpeg_path: str,
    out_path: str,
    duration: float,
    width: int,
    height: int,
    company_name: str,
    website: Optional[str],
    email: Optional[str],
    phone: Optional[str],
    address: Optional[str],
    logo_path: Optional[str],
    theme: Optional[dict] = None,
) -> str:
    bg_color = (theme or {}).get("background", "#0b1020")
    font_path = os.getenv("ENDCARD_FONT_PATH", "").strip()
    if not font_path:
        font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

    company_line = _escape_drawtext(company_name or "Your Business")
    website_line = _escape_drawtext(website or "")
    contact_parts = [p for p in [phone, email, address] if p]
    contact_line = _escape_drawtext(" | ".join(contact_parts))

    filter_parts = []
    input_video = "0:v"
    if logo_path:
        filter_parts.append("[1:v]scale=520:-1[logo]")
        filter_parts.append(f"[{input_video}][logo]overlay=(main_w-overlay_w)/2:220[base]")
        input_video = "base"

    line_y = 700 if logo_path else 420
    line_gap = 62
    text_blocks = [(company_line, 52)]
    if website_line:
        text_blocks.append((website_line, 34))
    if contact_line:
        text_blocks.append((contact_line, 28))

    current = input_video
    for idx, (text, size) in enumerate(text_blocks, start=1):
        x_pos = "(w-text_w)/2"
        draw = (
            f"drawtext=fontfile={font_path}:text='{text}':x={x_pos}:y={line_y}:"
            f"fontsize={size}:fontcolor=white:line_spacing=6"
        )
        label = f"t{idx}"
        filter_parts.append(f"[{current}]{draw}[{label}]")
        current = label
        line_y += line_gap

    filter_complex = ";".join(filter_parts)

    inputs = [
        ffmpeg_path,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c={bg_color}:s={width}x{height}:d={duration}",
    ]
    audio_index = 1
    if logo_path:
        inputs += ["-i", logo_path]
        audio_index = 2
    inputs += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]

    cmd = inputs + [
        "-filter_complex",
        filter_complex,
        "-map",
        f"[{current}]",
        "-map",
        f"{audio_index}:a",
        "-t",
        str(duration),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        out_path,
    ]

    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return out_path
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr or "ffmpeg build_endcard failed") from exc


def append_endcard_with_transition(
    *,
    ffmpeg_path: str,
    main_video_path: str,
    endcard_path: str,
    out_path: str,
    transition_sec: float = 0.4,
) -> str:
    duration = _probe_duration_seconds(ffmpeg_path, main_video_path)
    if not duration or duration <= transition_sec:
        raise RuntimeError("Unable to determine main video duration for transition.")

    has_audio = _probe_has_audio(ffmpeg_path, main_video_path)
    offset = max(0.0, duration - transition_sec)
    filter_parts = [
        "[0:v]scale=1920:1080,setsar=1,fps=30,settb=1/30[base]",
        "[1:v]scale=1920:1080,setsar=1,fps=30,settb=1/30[ec]",
        f"[base][ec]xfade=transition=fade:duration={transition_sec}:offset={offset}[v]",
    ]

    maps = ["-map", "[v]"]
    if has_audio:
        filter_parts.append(f"[0:a][1:a]acrossfade=d={transition_sec}:c1=tri:c2=tri[a]")
        maps += ["-map", "[a]"]
    else:
        maps += ["-an"]

    filter_complex = ";".join(filter_parts)
    cmd = [
        ffmpeg_path,
        "-y",
        "-i",
        main_video_path,
        "-i",
        endcard_path,
        "-filter_complex",
        filter_complex,
        *maps,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-movflags",
        "+faststart",
        out_path,
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return out_path
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr or "ffmpeg append_endcard failed") from exc


def concat_fallback(
    *,
    ffmpeg_path: str,
    main_video_path: str,
    endcard_path: str,
    out_path: str,
) -> str:
    concat_path = os.path.join(os.path.dirname(out_path), f"endcard-concat-{uuid.uuid4().hex}.txt")
    with open(concat_path, "w", encoding="utf-8") as f:
        for clip in (main_video_path, endcard_path):
            safe_clip = os.path.abspath(clip).replace("'", "'\\''")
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
                "-vf",
                "scale=1920:1080,setsar=1",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-movflags",
                "+faststart",
                out_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr or "ffmpeg concat_endcard failed") from exc
    finally:
        try:
            os.remove(concat_path)
        except Exception:
            pass
    return out_path


def concat_videos_scale(
    *,
    ffmpeg_path: str,
    clips: list[str],
    out_path: str,
    scale: str = "1920:1080",
) -> str:
    if len(clips) < 2:
        raise RuntimeError("Need at least two clips to concat")
    concat_path = os.path.join(os.path.dirname(out_path), f"concat-{uuid.uuid4().hex}.txt")
    with open(concat_path, "w", encoding="utf-8") as f:
        for clip in clips:
            safe_clip = os.path.abspath(clip).replace("'", "'\\''")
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
                "-vf",
                f"scale={scale},setsar=1",
                "-an",
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-crf",
                "20",
                "-pix_fmt",
                "yuv420p",
                "-movflags",
                "+faststart",
                out_path,
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(exc.stderr or "ffmpeg concat_videos_scale failed") from exc
    finally:
        try:
            os.remove(concat_path)
        except Exception:
            pass
    return out_path
