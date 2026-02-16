import os
import re
from typing import Any, Dict, Optional, Literal
from urllib.parse import urlparse

import httpx
from fastapi import HTTPException
from pydantic import BaseModel


SEARCHAPI_API_KEY = os.getenv("SEARCHAPI_API_KEY", "")
SEARCHAPI_BASE_URL = os.getenv("SEARCHAPI_BASE_URL", "https://www.searchapi.io/api/v1/search")

Confidence = Literal["high", "medium"]


class ResolvedBusinessPicked(BaseModel):
    name: Optional[str] = None
    website: Optional[str] = None
    domain: Optional[str] = None
    description: Optional[str] = None
    category: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = None
    email: Optional[str] = None
    rating: Optional[float] = None
    reviews: Optional[int] = None
    confidence: Confidence


class ResolvedBusiness(BaseModel):
    source: Literal["searchapi_web"] = "searchapi_web"
    query: str
    picked: ResolvedBusinessPicked


def is_url_or_domain(q: str) -> bool:
    if not q:
        return False
    if " " in q:
        return False
    if q.startswith("http://") or q.startswith("https://"):
        return True
    return "." in q


def parse_domain(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    candidate = url.strip()
    if not candidate:
        return None
    if not candidate.startswith(("http://", "https://")):
        candidate = f"https://{candidate}"
    try:
        parsed = urlparse(candidate)
        host = parsed.netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host or None
    except Exception:
        return None


async def fetch_homepage_and_extract_email(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    target = url.strip()
    if not target.startswith(("http://", "https://")):
        target = f"https://{target}"

    timeout = httpx.Timeout(6.0, connect=4.0)
    max_bytes = 512 * 1024
    mailto_re = re.compile(r"mailto:([^?\"'>\\s]+)", re.IGNORECASE)
    email_re = re.compile(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\\.[A-Z]{2,}", re.IGNORECASE)

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream("GET", target) as response:
                if response.status_code >= 400:
                    return None
                chunks = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        break
                    chunks.append(chunk)
                content = b"".join(chunks).decode("utf-8", errors="ignore")
    except Exception:
        return None

    mailto_match = mailto_re.search(content)
    if mailto_match:
        return mailto_match.group(1).strip()
    email_match = email_re.search(content)
    if email_match:
        return email_match.group(0).strip()
    return None


async def resolve_brand_via_searchapi(q: str) -> ResolvedBusiness:
    if not SEARCHAPI_API_KEY:
        raise HTTPException(status_code=500, detail="Server misconfigured: SEARCHAPI_API_KEY missing")

    params = {"engine": "google", "q": q, "api_key": SEARCHAPI_API_KEY}
    timeout = httpx.Timeout(12.0, connect=6.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.get(SEARCHAPI_BASE_URL, params=params)
        if resp.status_code >= 400:
            raise HTTPException(status_code=502, detail="Search API request failed")
        data = resp.json()

    knowledge_graph = data.get("knowledge_graph") or {}
    organic_results = data.get("organic_results") or []

    picked: Dict[str, Any] = {
        "name": None,
        "website": None,
        "domain": None,
        "description": None,
        "category": None,
        "address": None,
        "phone": None,
        "email": None,
        "rating": None,
        "reviews": None,
        "confidence": "medium",
    }

    # Primary source: first valid organic result.
    first_organic = None
    for item in organic_results:
        if not isinstance(item, dict):
            continue
        if item.get("title") or item.get("link") or item.get("snippet"):
            first_organic = item
            break

    if first_organic:
        picked["name"] = first_organic.get("title") or first_organic.get("source")
        picked["website"] = first_organic.get("link")
        picked["description"] = first_organic.get("snippet")
        picked["domain"] = first_organic.get("domain")
        picked["confidence"] = "high"
    elif not knowledge_graph:
        raise HTTPException(status_code=404, detail="No results found")

    # Secondary fallback: knowledge_graph only when organic is missing fields.
    if not picked["name"]:
        picked["name"] = knowledge_graph.get("title") or knowledge_graph.get("name")
    if not picked["website"]:
        picked["website"] = knowledge_graph.get("website")
    if not picked["description"]:
        picked["description"] = knowledge_graph.get("description")
    if not picked["category"]:
        picked["category"] = knowledge_graph.get("type") or knowledge_graph.get("category")
    if not picked["phone"]:
        picked["phone"] = knowledge_graph.get("phone")
    if not picked["address"]:
        picked["address"] = knowledge_graph.get("address")

    rating = knowledge_graph.get("rating")
    reviews = knowledge_graph.get("reviews") or knowledge_graph.get("review_count")
    try:
        picked["rating"] = float(rating) if rating is not None else None
    except Exception:
        picked["rating"] = None
    try:
        picked["reviews"] = int(reviews) if reviews is not None else None
    except Exception:
        picked["reviews"] = None

    if not picked["website"] and is_url_or_domain(q):
        picked["website"] = q if q.startswith(("http://", "https://")) else f"https://{q}"

    picked["domain"] = picked["domain"] or parse_domain(picked["website"]) or (parse_domain(q) if is_url_or_domain(q) else None)
    if first_organic or (picked["domain"] and is_url_or_domain(q) and picked["domain"] == parse_domain(q)):
        picked["confidence"] = "high"

    if knowledge_graph and knowledge_graph.get("email"):
        picked["email"] = knowledge_graph.get("email")
    else:
        picked["email"] = await fetch_homepage_and_extract_email(picked["website"])

    return ResolvedBusiness(query=q, picked=ResolvedBusinessPicked(**picked))
