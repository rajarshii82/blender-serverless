"""Handler tests with Blender, FFmpeg and S3 mocked: no GPU, no network. Run: python -m unittest discover tests"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import handler  # noqa: E402


class Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, "", returncode


class SettingsTest(unittest.TestCase):
    def test_old_requests_still_render_the_cube(self):
        job = handler.settings({})
        self.assertEqual((job["scene"], job["frames"], job["params"]), ("cube", 48, {}))

    def test_glass_params_are_checked(self):
        good = {"scene": "glass_shatter", "frames": 72, "params": {"shards": 120, "impact": [0.2, -0.1], "slow_motion": 0.25,
                                                                     "transparent": True}}
        self.assertEqual(handler.settings(good)["params"]["shards"], 120)
        for bad in ({"shards": 5}, {"impact": [2, 0]}, {"impact": [0.1]}, {"slow_motion": 0}, {"transparent": "yes"},
                    {"impact_frame": 72}, {"shardz": 100}, {"samples": True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                handler.settings({"scene": "glass_shatter", "frames": 72, "params": bad})

    def test_unknown_scene_and_action_are_refused(self):
        with self.assertRaises(ValueError):
            handler.settings({"scene": "explosion"})
        with self.assertRaises(ValueError):
            handler.handler({"input": {"action": "delete"}})


class RenderTest(unittest.TestCase):
    def test_health_renders_nothing(self):
        with mock.patch.object(handler.subprocess, "run", return_value=Done("Blender 4.5.0\n")) as run, \
                mock.patch.object(handler, "render") as render:
            result = handler.handler({"input": {"action": "health"}})
        render.assert_not_called()
        self.assertEqual(result["status"], "ok")
        self.assertEqual({call.args[0][0] for call in run.call_args_list}, {"blender", "nvidia-smi"})

    def test_glass_render_passes_params_and_uploads_once(self):
        calls, uploads = [], []

        def fake_run(command, **kwargs):
            calls.append((command, kwargs.get("env")))
            return Done("shards: 150 (90 break free, 60 stay in the frame)\nnoise\n")

        def fake_upload(path, key, content_type):
            uploads.append((os.path.basename(path), key, content_type))
            return "https://signed.example/" + key

        with mock.patch.object(handler.subprocess, "run", side_effect=fake_run):
            result = handler.render({"scene": "glass_shatter", "frames": 60, "params": {"transparent": True, "seed": 3}},
                                    fake_upload)
        blender, ffmpeg = calls
        self.assertTrue(blender[0][-1].endswith(os.path.join("scenes", "glass_shatter.py")))
        self.assertEqual(json.loads(blender[1]["RENDER_PARAMS"]), {"transparent": True, "seed": 3})
        self.assertIn("prores_ks", ffmpeg[0])
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0][2], "video/quicktime")
        self.assertTrue(result["s3_key"].startswith("blender/glass_shatter/") and result["s3_key"].endswith(".mov"))
        self.assertEqual(result["log"], ["shards: 150 (90 break free, 60 stay in the frame)"])

    def test_blender_failure_reports_its_log_and_uploads_nothing(self):
        upload = mock.Mock()
        with mock.patch.object(handler.subprocess, "run", return_value=Done("Traceback: boom", returncode=1)):
            with self.assertRaisesRegex(RuntimeError, "boom"):
                handler.render({"scene": "glass_shatter"}, upload)
        upload.assert_not_called()


if __name__ == "__main__":
    unittest.main()
