import os
import time
from typing import Optional

import httpx

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_SCRIPT_MODEL = os.getenv("OPENAI_SCRIPT_MODEL", "gpt-4o-mini")
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")


def estimate_read_time_sec(text: str) -> float:
    words = [w for w in text.split() if w.strip()]
    if not words:
        return 0.0
    wps = 2.7
    return len(words) / wps


def _format_company(company: dict) -> str:
    return (
        f"Company name: {company.get('name') or ''}\n"
        f"Website: {company.get('website') or ''}\n"
        f"Email: {company.get('email') or ''}\n"
        f"Phone: {company.get('phone') or ''}\n"
        f"Address: {company.get('address') or ''}\n"
        f"Key offer: {company.get('key_offer') or ''}\n"
        f"Industry: {company.get('industry') or ''}\n"
        f"CTA: {company.get('cta') or ''}\n"
        f"Verified address: {bool(company.get('address'))}\n"
    )


def build_ad_script_prompt(company: dict, duration_sec: float, tone: str, cta: str) -> str:
    # Conservative speaking rate + tighter range to avoid TTS overflow.
    target_words = max(8, int(duration_sec * 1.95))
    lower = int(target_words * 0.92)
    upper = int(target_words * 1.04)
    rules = (
        "Write a short voiceover script for a video ad. Output only the script text.\n"
        f"Target length: {target_words} words (acceptable range {lower}-{upper}).\n"
        f"Tone: {tone}.\n"
        "Use short sentences. Avoid unverifiable superlatives or pricing claims.\n"
        "End with a complete sentence and a clear closing line.\n"
        "Include company name once near the beginning.\n"
        "Include the website once near the end.\n"
        "If key offer is provided, mention it once.\n"
        "Do not include markdown, lists, or labels.\n"
    )
    return rules + "\n" + _format_company({**company, "cta": cta})


def _openai_chat(prompt: str, model: str) -> str:
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY is not set")
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are a concise ad copywriter."},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.7,
    }
    with httpx.Client(timeout=30) as client:
        resp = client.post(f"{OPENAI_BASE_URL}/chat/completions", headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
    if not content:
        raise RuntimeError("OpenAI returned empty script")
    return content.strip()


def _openai_alt_ctas(company: dict, model: str) -> list[str]:
    if not OPENAI_API_KEY:
        return []
    prompt = (
        "Generate 2 short ad CTA lines (max 6 words each). Output only the lines, one per line.\n"
        f"Company: {company.get('name') or ''}\n"
        f"Website: {company.get('website') or ''}\n"
    )
    try:
        text = _openai_chat(prompt, model)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[:2]
    except Exception:
        return []


def generate_ad_script(company: dict, duration_sec: float, tone: Optional[str] = None) -> dict:
    tone = tone or "professional, warm, confident"
    cta = company.get("cta") or "Learn more"
    started = time.time()
    prompt = build_ad_script_prompt(company, duration_sec, tone, cta)
    script = _openai_chat(prompt, OPENAI_SCRIPT_MODEL)
    word_count = len([w for w in script.split() if w.strip()])
    estimated_sec = estimate_read_time_sec(script)
    alt_ctas = _openai_alt_ctas(company, OPENAI_SCRIPT_MODEL)
    return {
        "script": script,
        "word_count": word_count,
        "estimated_sec": estimated_sec,
        "alt_ctas": alt_ctas,
        "elapsed_sec": round(time.time() - started, 2),
    }


def shorten_script_to_duration(script: str, duration_sec: float) -> str:
    prompt = (
        "Rewrite this ad voiceover so it fits the duration while preserving the message. "
        "Output only the rewritten script text.\n"
        "Requirements:\n"
        f"- Target duration: {duration_sec:.2f} seconds\n"
        "- Keep a professional tone\n"
        "- End with a complete sentence\n"
        "- Keep company name and website mention if present\n\n"
        f"Original script:\n{script}"
    )
    return _openai_chat(prompt, OPENAI_SCRIPT_MODEL)
