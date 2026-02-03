import os
import tempfile
import unittest
from unittest import mock

from app.services import endcard


class EndcardTests(unittest.TestCase):
    @mock.patch("app.services.endcard.subprocess.run")
    def test_build_endcard_video_invokes_ffmpeg(self, run_mock):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "endcard.mp4")
            result = endcard.build_endcard_video(
                ffmpeg_path="ffmpeg",
                out_path=out_path,
                duration=2.5,
                width=1920,
                height=1080,
                company_name="Acme",
                website="https://acme.com",
                email=None,
                phone=None,
                address=None,
                logo_path=None,
            )
            self.assertEqual(result, out_path)
            self.assertTrue(run_mock.called)

    @mock.patch("app.services.endcard.subprocess.run")
    def test_append_endcard_with_transition(self, run_mock):
        with mock.patch.object(endcard, "_probe_duration_seconds", return_value=10.0):
            with mock.patch.object(endcard, "_probe_has_audio", return_value=True):
                result = endcard.append_endcard_with_transition(
                    ffmpeg_path="ffmpeg",
                    main_video_path="main.mp4",
                    endcard_path="end.mp4",
                    out_path="out.mp4",
                    transition_sec=0.4,
                )
                self.assertEqual(result, "out.mp4")
                self.assertTrue(run_mock.called)

    @mock.patch("app.services.endcard.subprocess.run")
    def test_concat_fallback(self, run_mock):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "final.mp4")
            result = endcard.concat_fallback(
                ffmpeg_path="ffmpeg",
                main_video_path=os.path.join(tmp, "a.mp4"),
                endcard_path=os.path.join(tmp, "b.mp4"),
                out_path=out_path,
            )
            self.assertEqual(result, out_path)
            self.assertTrue(run_mock.called)


if __name__ == "__main__":
    unittest.main()
