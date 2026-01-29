# Example FFmpeg command (conceptual):
# ffmpeg -i seg1.mp4 -i seg2.mp4 -filter_complex "[0:v][0:a][1:v][1:a]concat=n=2:v=1:a=1[v][a],drawbox=...,drawtext=..." -map "[v]" -map "[a]" -c:v libx264 -c:a aac out.mp4
# TODO: Replace this file-based pipeline with a persistent render queue for production.
import os
import subprocess
import uuid
from typing import List, Optional

import qrcode


def _escape_drawtext(text: str) -> str:
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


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

    filter_parts: List[str] = []
    video_label = "[v0]"
    audio_label = "[a0]"

    args = [ffmpeg_path, "-y"]
    for clip in input_clips:
        args += ["-i", clip]

    input_count = len(input_clips)

    if crossfade_sec and crossfade_sec > 0:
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

        # audio acrossfade chain
        last_audio = "[0:a]"
        for i in range(1, input_count):
            next_audio = f"[{i}:a]"
            out_audio = f"[a{i}]"
            filter_parts.append(f"{last_audio}{next_audio}acrossfade=d={crossfade_sec}:c1=tri:c2=tri{out_audio}")
            last_audio = out_audio
        audio_label = last_audio
    else:
        concat_inputs = "".join([f"[{i}:v][{i}:a]" for i in range(input_count)])
        filter_parts.append(f"{concat_inputs}concat=n={input_count}:v=1:a=1[v0][a0]")

    # Banner and text
    banner_h = int(1080 * 0.12)
    filter_parts.append(f"{video_label}scale=1920:1080[vscaled]")
    filter_parts.append(f"[vscaled]drawbox=x=0:y=1080-{banner_h}:w=1920:h={banner_h}:color=black@0.6:t=fill[vboxed]")

    contact_text = _escape_drawtext(contact_line)
    filter_parts.append(
        f"[vboxed]drawtext=font=Arial:text='{contact_text}':x=40:y=1080-{banner_h}+18:fontsize=28:fontcolor=white:line_spacing=6[vtext]"
    )
    video_label = "[vtext]"

    if banner_headline:
        headline = _escape_drawtext(banner_headline)
        filter_parts.append(
            f"{video_label}drawtext=font=Arial:text='{headline}':x=40:y=1080-{banner_h}+52:fontsize=32:fontcolor=white[vheadline]"
        )
        video_label = "[vheadline]"
    if banner_cta:
        cta = _escape_drawtext(banner_cta)
        filter_parts.append(
            f"{video_label}drawtext=font=Arial:text='{cta}':x=40:y=1080-{banner_h}+86:fontsize=28:fontcolor=white[vcta]"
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

    if music_path and voiceover_path:
        filter_parts.append("[bg][vo]sidechaincompress=threshold=0.02:ratio=6:attack=20:release=200[duck]")
        filter_parts.append("[duck][vo]amix=inputs=2:normalize=0[amix]")
        audio_label = "[amix]"
    elif music_path:
        filter_parts.append(f"{audio_label}[bg]amix=inputs=2:normalize=0[amix]")
        audio_label = "[amix]"
    elif voiceover_path:
        filter_parts.append(f"{audio_label}[vo]amix=inputs=2:normalize=0[amix]")
        audio_label = "[amix]"

    if not keep_generated_audio:
        if voiceover_path:
            audio_label = "[vo]"
        elif music_path:
            audio_label = "[bg]"
        else:
            audio_label = None

    args += [
        "-filter_complex",
        ";".join(filter_parts),
        "-map",
        video_label,
    ]

    if audio_label:
        args += ["-map", audio_label, "-c:a", "aac", "-b:a", "192k"]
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
        subprocess.run(args, check=True)
    finally:
        for fp in temp_files:
            try:
                os.remove(fp)
            except Exception:
                pass

