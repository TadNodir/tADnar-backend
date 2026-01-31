# Example FFmpeg command (conceptual):
# ffmpeg -i seg1.mp4 -i seg2.mp4 -filter_complex "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a],drawbox=...,drawtext=..." -map "[v]" -map "[a]" -c:v libx264 -c:a aac out.mp4
# TODO: Replace this file-based pipeline with a persistent render queue for production.
import os
import shutil
import subprocess
import uuid
from typing import List, Optional

import qrcode


def _escape_drawtext(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def _detect_font_path() -> Optional[str]:
    env_font = os.getenv("FFMPEG_FONT_PATH", "").strip()
    if env_font and os.path.isfile(env_font):
        return env_font
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def _clip_has_audio(ffmpeg_path: str, clip_path: str) -> bool:
    try:
        result = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-i", clip_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        return "Audio:" in (result.stderr or "")
    except Exception:
        return False


def _supports_filter(ffmpeg_path: str, name: str) -> bool:
    try:
        result = subprocess.run(
            [ffmpeg_path, "-hide_banner", "-filters"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return f" {name} " in output
    except Exception:
        return False


def render_final_video(
    input_clips: List[str],
    output_path: str,
    contact_line: str,
    banner_headline: Optional[str] = None,
    banner_cta: Optional[str] = None,
    logo_path: Optional[str] = None,
    website_url: Optional[str] = None,
    crossfade_sec: Optional[float] = None,
    durations: Optional[List[int]] = None,
    music_path: Optional[str] = None,
    voiceover_path: Optional[str] = None,
    keep_generated_audio: bool = True,
    ffmpeg_path: str = "ffmpeg",
    assets_tmp_dir: str = os.path.join("data", "assets", "tmp"),
) -> None:
    os.makedirs(assets_tmp_dir, exist_ok=True)

    if not ffmpeg_path:
        raise FileNotFoundError("ffmpeg not found. Set FFMPEG_PATH or install ffmpeg.")
    if not os.path.isfile(ffmpeg_path) and not shutil.which(ffmpeg_path):
        raise FileNotFoundError(f"ffmpeg not found at '{ffmpeg_path}'. Set FFMPEG_PATH or install ffmpeg.")

    filter_parts: List[str] = []
    video_label = "[v0]"
    base_audio_label: Optional[str] = None

    args = [ffmpeg_path, "-y"]
    for clip in input_clips:
        args += ["-i", clip]

    input_count = len(input_clips)

    has_audio = all(_clip_has_audio(ffmpeg_path, clip) for clip in input_clips)

    if crossfade_sec and crossfade_sec > 0 and _supports_filter(ffmpeg_path, "xfade"):
        if not durations or len(durations) != input_count:
            raise ValueError("crossfade requires durations for all clips")
        # video xfade chain
        last_label = "[0:v]"
        offset = durations[0] - crossfade_sec
        for i in range(1, input_count):
            next_label = f"[{i}:v]"
            out_label = f"[v{i}]"
            filter_parts.append(
                f"{last_label}{next_label}xfade=transition=fade:duration={crossfade_sec}:offset={offset}{out_label}"
            )
            last_label = out_label
            offset += durations[i] - crossfade_sec
        video_label = last_label

        # audio acrossfade chain (only if all clips have audio)
        if has_audio:
            last_audio = "[0:a]"
            for i in range(1, input_count):
                next_audio = f"[{i}:a]"
                out_audio = f"[a{i}]"
                filter_parts.append(f"{last_audio}{next_audio}acrossfade=d={crossfade_sec}:c1=tri:c2=tri{out_audio}")
                last_audio = out_audio
            base_audio_label = last_audio
    else:
        concat_inputs = "".join([f"[{i}:v][{i}:a]" for i in range(input_count)])
        if has_audio:
            filter_parts.append(f"{concat_inputs}concat=n={input_count}:v=1:a=1[v0][a0]")
            base_audio_label = "[a0]"
        else:
            concat_inputs = "".join([f"[{i}:v]" for i in range(input_count)])
            filter_parts.append(f"{concat_inputs}concat=n={input_count}:v=1:a=0[v0]")

    # Banner and text
    banner_h = int(1080 * 0.12)
    filter_parts.append(f"{video_label}scale=1920:1080[vscaled]")
    filter_parts.append(f"[vscaled]drawbox=x=0:y=1080-{banner_h}:w=1920:h={banner_h}:color=black@0.6:t=fill[vboxed]")

    contact_text = _escape_drawtext(contact_line)
    font_path = _detect_font_path()
    font_arg = f":fontfile={_escape_drawtext(font_path)}" if font_path else ""
    filter_parts.append(
        f"[vboxed]drawtext{font_arg}:text='{contact_text}':x=40:y=1080-{banner_h}+18:fontsize=28:fontcolor=white:line_spacing=6[vtext]"
    )
    video_label = "[vtext]"

    if banner_headline:
        headline = _escape_drawtext(banner_headline)
        filter_parts.append(
            f"{video_label}drawtext{font_arg}:text='{headline}':x=40:y=1080-{banner_h}+52:fontsize=32:fontcolor=white[vheadline]"
        )
        video_label = "[vheadline]"
    if banner_cta:
        cta = _escape_drawtext(banner_cta)
        filter_parts.append(
            f"{video_label}drawtext{font_arg}:text='{cta}':x=40:y=1080-{banner_h}+86:fontsize=28:fontcolor=white[vcta]"
        )
        video_label = "[vcta]"

    # Logo overlay
    if logo_path:
        args += ["-i", logo_path]
        logo_input = input_count
        filter_parts.append(f"[{logo_input}:v]scale=140:-1[logo]")
        filter_parts.append(f"{video_label}[logo]overlay=x=40:y=40[vlogo]")
        video_label = "[vlogo]"
        input_count += 1

    # QR overlay
    temp_files: List[str] = []
    if website_url:
        qr_path = os.path.join(assets_tmp_dir, f"qr-{uuid.uuid4().hex}.png")
        qrcode.make(website_url).save(qr_path)
        temp_files.append(qr_path)
        args += ["-i", qr_path]
        qr_input = input_count
        filter_parts.append(f"[{qr_input}:v]scale=140:140[qr]")
        filter_parts.append(f"{video_label}[qr]overlay=x=1920-40-140:y=40[vqr]")
        video_label = "[vqr]"
        input_count += 1

    # Audio inputs
    if music_path:
        args += ["-i", music_path]
        music_input = input_count
        filter_parts.append(f"[{music_input}:a]volume=0.35[bg]")
        input_count += 1
    if voiceover_path:
        args += ["-i", voiceover_path]
        voice_input = input_count
        filter_parts.append(f"[{voice_input}:a]volume=1.0[vo]")
        input_count += 1

    final_audio_label: Optional[str] = base_audio_label if keep_generated_audio else None

    if music_path and voiceover_path:
        filter_parts.append("[bg][vo]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=200[duck]")
        if final_audio_label:
            filter_parts.append(f"{final_audio_label}[duck][vo]amix=inputs=3:normalize=0[amix]")
        else:
            filter_parts.append("[duck][vo]amix=inputs=2:normalize=0[amix]")
        final_audio_label = "[amix]"
    elif music_path:
        if final_audio_label:
            filter_parts.append(f"{final_audio_label}[bg]amix=inputs=2:normalize=0[amix]")
            final_audio_label = "[amix]"
        else:
            final_audio_label = "[bg]"
    elif voiceover_path:
        if final_audio_label:
            filter_parts.append(f"{final_audio_label}[vo]amix=inputs=2:normalize=0[amix]")
            final_audio_label = "[amix]"
        else:
            final_audio_label = "[vo]"

    args += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        video_label,
    ]

    if final_audio_label:
        args += ["-map", final_audio_label, "-c:a", "aac", "-b:a", "192k"]
    else:
        args += ["-an"]

    args += [
        "-r",
        "30",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        output_path,
    ]

    try:
        subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except subprocess.CalledProcessError as exc:
        details = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(f"ffmpeg failed: {details}") from exc
    finally:
        for fp in temp_files:
            try:
                os.remove(fp)
            except Exception:
                pass

