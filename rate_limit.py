import time
from typing import Dict, List
from fastapi import Request, HTTPException
from starlette.middleware.base import BaseHTTPMiddleware

class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(
        self,
        app,
        max_requests: int = 5,
        window_seconds: int = 60,
        paths: List[str] | None = None,
    ):
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self.paths = paths or ["/jobs"]
        self.requests: Dict[str, List[float]] = {}

    async def dispatch(self, request: Request, call_next):
        # Only limit specific paths (e.g. POST /jobs)
        if request.url.path in self.paths and request.method == "POST":
            client_ip = request.client.host if request.client else "unknown"
            now = time.time()

            timestamps = self.requests.get(client_ip, [])

            # Keep only requests inside the time window
            timestamps = [t for t in timestamps if now - t < self.window_seconds]

            if len(timestamps) >= self.max_requests:
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests. Please wait and try again."
                )

            timestamps.append(now)
            self.requests[client_ip] = timestamps

        return await call_next(request)
