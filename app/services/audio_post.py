import os
import shutil
import subprocess
from typing import Optional


def resolve_ffmpeg_path() -> str:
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


def resolve_ffprobe_path(ffmpeg_path: Optional[str] = None) -> str:
    ffmpeg_path = ffmpeg_path or resolve_ffmpeg_path()
    base = os.path.basename(ffmpeg_path)
    if "ffmpeg" in base:
        probe = ffmpeg_path.replace("ffmpeg", "ffprobe")
        if os.path.isfile(probe):
            return probe
    resolved = shutil.which("ffprobe")
    if not resolved:
        raise RuntimeError("ffprobe not found")
    return resolved


def strip_audio(video_in: str, video_out: str) -> str:
    ffmpeg_path = resolve_ffmpeg_path()
    subprocess.run(
        [ffmpeg_path, "-y", "-i", video_in, "-c:v", "copy", "-an", video_out],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return video_out


def measure_duration(file_path: str) -> float:
    ffprobe = resolve_ffprobe_path()
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=nokey=1:noprint_wrappers=1",
            file_path,
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return float(result.stdout.strip())


def loop_or_trim_audio(audio_in: str, duration_sec: float, audio_out: str) -> str:
    ffmpeg_path = resolve_ffmpeg_path()
    subprocess.run(
        [
            ffmpeg_path,
            "-y",
            "-stream_loop",
            "-1",
            "-i",
            audio_in,
            "-t",
            str(duration_sec),
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            audio_out,
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return audio_out


def mix_voiceover(
    silent_video_path: str,
    voice_path: str,
    out_path: str,
    music_path: Optional[str] = None,
    target_lufs: float = -16.0,
    ducking_db: float = 10.0,
    music_gain_db: float = -18.0,
    duration_sec: Optional[float] = None,
) -> str:
    ffmpeg_path = resolve_ffmpeg_path()

    inputs = [ffmpeg_path, "-y", "-i", silent_video_path, "-i", voice_path]
    filter_parts = []

    trim = f"atrim=duration={duration_sec}" if duration_sec else "atrim=duration=1000"
    if music_path:
        inputs += ["-i", music_path]
        filter_parts.append(f"[2:a]volume={music_gain_db}dB,{trim}[m]")
        filter_parts.append(f"[1:a]{trim}[vo]")
        filter_parts.append(
            f"[m][vo]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=200:makeup={ducking_db}[ducked]"
        )
        filter_parts.append("[ducked][vo]amix=inputs=2:duration=first:dropout_transition=2[mix]")
        filter_parts.append(f"[mix]loudnorm=I={target_lufs}:TP=-1.5:LRA=11[aout]")
    else:
        filter_parts.append(f"[1:a]{trim}[vo]")
        filter_parts.append(f"[vo]loudnorm=I={target_lufs}:TP=-1.5:LRA=11[aout]")

    filter_complex = ";".join(filter_parts)
    cmd = inputs + [
        "-filter_complex",
        filter_complex,
        "-map",
        "0:v",
        "-map",
        "[aout]",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        "-movflags",
        "+faststart",
        out_path,
    ]

    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return out_path
