import os
import time
import logging
import importlib
import tempfile
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

# Ensure the app does not fail config checks during tests.
os.environ.setdefault("WAVESPEED_API_KEY", "test-key")
# Enable admin auth for project/upload endpoints in tests.
os.environ.setdefault("ADMIN_API_KEY", "test-admin")
# Avoid upload rate-limit issues during tests.
os.environ.setdefault("UPLOAD_RATE_LIMIT", "1000")
# Avoid noisy CORS warnings during test imports.
os.environ.setdefault("ALLOWED_ORIGINS", "http://localhost")

import main as main_module
import project_store as project_store_module

# Reload to pick up the test environment variables above.
main_module = importlib.reload(main_module)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("tadnar").setLevel(logging.CRITICAL)


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        main_module.JOBS.clear()
        main_module.PROJECT_JOBS.clear()
        # Allow asserting on 4xx/5xx responses instead of raising server exceptions.
        self.client = TestClient(main_module.app, raise_server_exceptions=False)
        self._auth_headers = {"X-API-Key": "test-admin"}
        self._reset_rate_limiter()
        self._tmp_dir = tempfile.TemporaryDirectory()
        project_store_module.DB_PATH = str(Path(self._tmp_dir.name) / "projects.db")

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

    def tearDown(self) -> None:
        self._tmp_dir.cleanup()

    def _create_project(self) -> str:
        resp = self.client.post(
            "/projects",
            json={
                "name": "Test Project",
                "duration_seconds": 14,
                "base_seed": 12345,
                "company_name": "Test Co",
                "website": "https://example.com",
                "phone": "+1 555 555",
                "email": "hello@example.com",
                "address": "123 Test St",
                "address_source": None,
                "offer_headline": "Great offer",
                "offer_benefits": "Save time",
                "offer_cta": "Call now",
                "visual_style": "cinematic",
            },
            headers=self._auth_headers,
        )
        self.assertEqual(resp.status_code, 200)
        return resp.json()["project_id"]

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

    @patch.object(main_module, "download_wavespeed_v2", new_callable=AsyncMock)
    @patch.object(main_module, "poll_wavespeed_v2", new_callable=AsyncMock)
    @patch.object(main_module, "submit_wavespeed_v2", new_callable=AsyncMock)
    def test_project_generate_segments(self, mock_submit: AsyncMock, mock_poll: AsyncMock, mock_download: AsyncMock) -> None:
        mock_submit.return_value = "task-abc"
        mock_poll.return_value = "https://example.com/seg.mp4"

        async def _fake_download(url: str, target_path: str) -> None:
            Path(target_path).parent.mkdir(parents=True, exist_ok=True)
            Path(target_path).write_bytes(b"fake")

        mock_download.side_effect = _fake_download

        project_id = self._create_project()
        resp = self.client.post(f"/projects/{project_id}/generate", headers=self._auth_headers)
        self.assertEqual(resp.status_code, 200)
        job_id = resp.json()["jobId"]

        # Wait for completion
        deadline = time.time() + 2
        while time.time() < deadline:
            job = self.client.get(f"/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)

        project = self.client.get(f"/projects/{project_id}", headers=self._auth_headers).json()
        self.assertEqual(len(project["segments"]), 2)
        self.assertTrue(all(seg["status"] == "done" for seg in project["segments"]))

    @patch.object(main_module, "render_final_video")
    def test_project_render(self, mock_render) -> None:
        project_id = self._create_project()

        # Mark segments as done with clip paths
        project = project_store_module.load_project(project_id)
        for seg in project.segments:
            seg.status = "done"
            seg.clip_path = f"data/assets/segments/{project_id}_{seg.index}.mp4"
        project_store_module.save_project(project)

        resp = self.client.post(
            f"/projects/{project_id}/render",
            json={"banner_headline": "Hello"},
            headers=self._auth_headers,
        )
        self.assertEqual(resp.status_code, 200)
        job_id = resp.json()["jobId"]

        deadline = time.time() + 2
        while time.time() < deadline:
            job = self.client.get(f"/jobs/{job_id}").json()
            if job["status"] in {"done", "failed"}:
                break
            time.sleep(0.05)

        mock_render.assert_called()

    def test_list_segments(self) -> None:
        project_id = self._create_project()
        resp = self.client.get(f"/projects/{project_id}/segments", headers=self._auth_headers)
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["project_id"], project_id)
        self.assertEqual(len(body["segments"]), 2)

    def test_upload_and_list_assets_requires_auth(self) -> None:
        # Unauthorized list should fail when admin key is set.
        resp = self.client.get("/assets/list")
        self.assertEqual(resp.status_code, 401)

    def test_upload_and_list_assets(self) -> None:
        files = {
            "file": ("logo.png", b"fakepng", "image/png"),
        }
        data = {"kind": "logo"}
        resp = self.client.post(
            "/assets/upload",
            data=data,
            files=files,
            headers=self._auth_headers,
        )
        self.assertEqual(resp.status_code, 200)
        path = resp.json()["path"]

        list_resp = self.client.get("/assets/list?kind=logo", headers=self._auth_headers)
        self.assertEqual(list_resp.status_code, 200)
        assets = list_resp.json()["assets"]
        self.assertIn(path, assets)

        # Cleanup created file
        try:
            Path(path).unlink()
        except Exception:
            pass


if __name__ == "__main__":
    unittest.main()
