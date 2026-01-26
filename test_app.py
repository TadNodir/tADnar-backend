import os
import time
import logging
import importlib
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

# Ensure the app does not fail config checks during tests.
os.environ.setdefault("WAVESPEED_API_KEY", "test-key")
# Avoid noisy CORS warnings during test imports.
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost")

import main as main_module

# Reload to pick up the test environment variables above.
main_module = importlib.reload(main_module)
logging.getLogger("httpx").setLevel(logging.WARNING)


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        main_module.JOBS.clear()
        # Allow asserting on 4xx/5xx responses instead of raising server exceptions.
        self.client = TestClient(main_module.app, raise_server_exceptions=False)
        self._reset_rate_limiter()

    def _reset_rate_limiter(self) -> None:
        # Rate limit state is in-memory and shared across tests; clear it.
        current = self.client.app.middleware_stack
        while hasattr(current, "app"):
            if isinstance(current, main_module.RateLimitMiddleware):
                current.requests.clear()
                current._last_cleanup = time.monotonic()
                return
            current = current.app

    def _wait_for_job(self, job_id: str, timeout_sec: float = 2) -> str:
        deadline = time.time() + timeout_sec
        while time.time() < deadline:
            status = main_module.JOBS[job_id]["status"]
            if status in {"done", "failed"}:
                return status
            time.sleep(0.02)
        return main_module.JOBS[job_id]["status"]

    @patch.object(main_module, "poll_wavespeed_result", new_callable=AsyncMock)
    @patch.object(main_module, "submit_wavespeed_job", new_callable=AsyncMock)
    def test_create_and_get_job_success(self, mock_submit: AsyncMock, mock_poll: AsyncMock) -> None:
        mock_submit.return_value = "task-123"
        mock_poll.return_value = "https://example.com/video.mp4"

        resp = self.client.post(
            "/jobs",
            json={"prompt": "x" * 20, "aspect_ratio": "16:9"},
        )
        self.assertEqual(resp.status_code, 200)
        job_id = resp.json()["jobId"]

        # Wait briefly for the background task to complete.
        self._wait_for_job(job_id)

        get_resp = self.client.get(f"/jobs/{job_id}")
        self.assertEqual(get_resp.status_code, 200)
        body = get_resp.json()
        self.assertEqual(body["status"], "done")
        self.assertEqual(body["videoUrl"], "https://example.com/video.mp4")

    @patch.object(main_module, "poll_wavespeed_result", new_callable=AsyncMock)
    @patch.object(main_module, "submit_wavespeed_job", new_callable=AsyncMock)
    def test_rate_limit_blocks_sixth_request(self, mock_submit: AsyncMock, mock_poll: AsyncMock) -> None:
        mock_submit.return_value = "task-rl"
        mock_poll.return_value = "https://example.com/video.mp4"
        payload = {"prompt": "y" * 20, "aspect_ratio": "16:9"}

        for _ in range(5):
            resp = self.client.post("/jobs", json=payload)
            self.assertEqual(resp.status_code, 200)

        blocked = self.client.post("/jobs", json=payload)
        self.assertEqual(blocked.status_code, 429)

    @patch.object(main_module, "submit_wavespeed_job", new_callable=AsyncMock)
    def test_job_failure_is_sanitized(self, mock_submit: AsyncMock) -> None:
        mock_submit.side_effect = RuntimeError("provider boom")

        resp = self.client.post(
            "/jobs",
            json={"prompt": "z" * 20, "aspect_ratio": "16:9"},
        )
        self.assertEqual(resp.status_code, 200)
        job_id = resp.json()["jobId"]

        status = self._wait_for_job(job_id)
        self.assertEqual(status, "failed")

        get_resp = self.client.get(f"/jobs/{job_id}")
        self.assertEqual(get_resp.status_code, 200)
        body = get_resp.json()
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["error"], main_module.GENERIC_JOB_ERROR)


if __name__ == "__main__":
    unittest.main()
