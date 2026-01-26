import time
import asyncio
from typing import Dict, List
from fastapi import Request, HTTPException
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        max_requests: int = 5,
        window_seconds: int = 60,
        paths: List[str] | None = None,
        cleanup_interval: int = 60,
    ):
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.paths = paths or ["/jobs"]
        self.requests: Dict[str, List[float]] = {}
        self.cleanup_interval = cleanup_interval
        self._last_cleanup = time.monotonic()
        self._lock = asyncio.Lock()

    @staticmethod
    def _get_client_ip(request: Request) -> str:
        # Prefer forwarded headers when behind a proxy/load balancer.
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[0].strip()
        forwarded = request.headers.get("forwarded")
        if forwarded and "for=" in forwarded:
            for part in forwarded.split(";"):
                part = part.strip()
                if part.lower().startswith("for="):
                    return part.split("=", 1)[1].strip().strip('"')
        return request.client.host if request.client else "unknown"

    def _cleanup(self, now: float) -> None:
        cutoff = now - self.window_seconds
        stale_ips = []
        for ip, timestamps in self.requests.items():
            fresh = [t for t in timestamps if t >= cutoff]
            if fresh:
                self.requests[ip] = fresh
            else:
                stale_ips.append(ip)
        for ip in stale_ips:
            self.requests.pop(ip, None)
        self._last_cleanup = now

    async def dispatch(self, request: Request, call_next):
        # Only limit specific paths (e.g. POST /jobs)
        if request.url.path in self.paths and request.method == "POST":
            client_ip = self._get_client_ip(request)
            now = time.monotonic()

            async with self._lock:
                timestamps = self.requests.get(client_ip, [])
                cutoff = now - self.window_seconds

                # Keep only requests inside the time window.
                timestamps = [t for t in timestamps if t >= cutoff]

                if len(timestamps) >= self.max_requests:
                    # Exceptions raised in BaseHTTPMiddleware can surface as 500s
                    # in tests; return an explicit response instead.
                    return JSONResponse(
                        status_code=429,
                        content={"detail": "Too many requests. Please wait and try again."},
                    )

                timestamps.append(now)
                self.requests[client_ip] = timestamps

                if now - self._last_cleanup >= self.cleanup_interval:
                    self._cleanup(now)

        return await call_next(request)
