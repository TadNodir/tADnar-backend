import os
import re
import tempfile
from typing import List, Optional
from urllib.parse import urlparse

import httpx

LOGODEV_PUBLISHABLE_KEY = os.getenv("LOGODEV_PUBLISHABLE_KEY", "").strip()
LOGODEV_SECRET_KEY = os.getenv("LOGODEV_SECRET_KEY", "").strip()


def _normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def extract_domain(text: str) -> Optional[str]:
    if not text:
        return None
    value = text.strip()
    if "://" not in value and "/" not in value:
        candidate = value
    else:
        parsed = urlparse(value if "://" in value else f"https://{value}")
        candidate = parsed.netloc or parsed.path
    candidate = candidate.lower().strip()
    candidate = candidate.split("/")[0]
    candidate = candidate.lstrip(".")
    if candidate.startswith("www."):
        candidate = candidate[4:]
    if "." not in candidate:
        return None
    return candidate


def logodev_brand_search(query: str) -> List[dict]:
    if not LOGODEV_SECRET_KEY or not query:
        return []
    url = "https://api.logo.dev/search"
    headers = {"Authorization": f"Bearer {LOGODEV_SECRET_KEY}"}
    params = {"q": query, "strategy": "match"}
    try:
        with httpx.Client(timeout=5) as client:
            resp = client.get(url, headers=headers, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception:
        return []
    if isinstance(data, dict):
        for key in ("results", "data", "brands"):
            if isinstance(data.get(key), list):
                return data[key]
    if isinstance(data, list):
        return data
    return []


def pick_best_domain(results: List[dict], query: str) -> Optional[str]:
    if not results:
        return None
    query_norm = _normalize_name(query)
    best = None
    best_score = -1
    for item in results:
        domain = item.get("domain") or item.get("website") or item.get("url")
        name = item.get("name") or ""
        domain = extract_domain(domain) if isinstance(domain, str) else None
        if not domain or len(domain) > 80 or domain.count(".") > 3:
            continue
        name_norm = _normalize_name(name)
        score = 0
        if name_norm and query_norm == name_norm:
            score += 3
        elif name_norm and query_norm in name_norm:
            score += 2
        elif query_norm and query_norm in domain.replace(".", ""):
            score += 1
        score -= max(0, len(domain) - 20) / 50
        if score > best_score:
            best_score = score
            best = domain
    return best


def _logo_url_for_domain(domain: str) -> Optional[str]:
    if not LOGODEV_PUBLISHABLE_KEY or not domain:
        return None
    return f"https://img.logo.dev/{domain}?token={LOGODEV_PUBLISHABLE_KEY}"


def fetch_logo(domain: str, out_path: str) -> bool:
    logo_url = _logo_url_for_domain(domain)
    if not logo_url:
        return False
    try:
        with httpx.stream("GET", logo_url, timeout=5) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "").lower()
            if "svg" in content_type:
                return False
            if "image" not in content_type:
                return False
            with open(out_path, "wb") as f:
                for chunk in response.iter_bytes():
                    f.write(chunk)
        try:
            from PIL import Image

            with Image.open(out_path) as img:
                width, height = img.size
                if width < 128 or height < 128:
                    try:
                        os.remove(out_path)
                    except Exception:
                        pass
                    return False
        except Exception:
            try:
                os.remove(out_path)
            except Exception:
                pass
            return False
    except Exception:
        try:
            os.remove(out_path)
        except Exception:
            pass
        return False
    return True


def resolve_logo(user_input: str, company_name: Optional[str], website: Optional[str]) -> Optional[str]:
    domain = extract_domain(website or "") or extract_domain(user_input or "")
    if domain and LOGODEV_PUBLISHABLE_KEY:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
            if fetch_logo(domain, tmp.name):
                return tmp.name
    query = company_name or user_input or ""
    if query and LOGODEV_SECRET_KEY:
        results = logodev_brand_search(query)
        domain = pick_best_domain(results, query)
        if domain:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".png") as tmp:
                if fetch_logo(domain, tmp.name):
                    return tmp.name
    return None
