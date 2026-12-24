import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import deploy


class Tests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.cfg = {"directory": folder.name, "service": "bot", "repo": "user/bot",
                    "compose": "compose.yaml", "variable": "BOT_IMAGE_TAG"}
        self.path = self.root / ".env"
        self.original = b"OTHER=keep\r\nBOT_IMAGE_TAG=v1.0.1\r\n"
        self.path.write_bytes(self.original)
        for name in ("latest", "docker", "report"):
            p = patch.object(deploy, name)
            setattr(self, name, p.start())
            self.addCleanup(p.stop)
        self.latest.return_value = "v1.0.2"

    def test_preview_and_downgrade(self):
        deploy.update(self.cfg, False)
        self.latest.return_value = "v1.0.0"
        deploy.update(self.cfg, True)
        self.docker.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_version(self):
        self.assertGreater(deploy.version("v1.10.0"), deploy.version("v1.9.9"))
        for value in ("latest", "v1.0.2-rc", "v1.0.02"):
            with self.assertRaises(ValueError):
                deploy.version(value)

    def simulate(self, root, *args):
        if "--images" in args:
            return "ghcr.io/user/bot:" + self.path.read_text().splitlines()[1].split("=")[1]
        return "id"

    @patch("deploy.verify")
    def test_upgrade(self, verify):
        self.docker.side_effect = self.simulate
        self.assertTrue(deploy.update(self.cfg, True))
        self.assertEqual(self.path.read_bytes(), self.original.replace(b"1.0.1", b"1.0.2"))
        verify.assert_called_once()

    @patch("deploy.verify", side_effect=[RuntimeError(), None])
    def test_rollback(self, verify):
        self.docker.side_effect = self.simulate
        self.assertFalse(deploy.update(self.cfg, True))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(verify.call_count, 2)
        self.docker.reset_mock()
        deploy.update(self.cfg, True)
        self.docker.assert_not_called()

    def test_pull_failure(self):
        self.docker.side_effect = ["ghcr.io/user/bot:v1.0.1", "id", "id", "id", RuntimeError()]
        with self.assertRaises(RuntimeError):
            deploy.update(self.cfg, True)
        self.assertEqual(self.path.read_bytes(), self.original)

    @patch("deploy.time.sleep")
    def test_health(self, sleep):
        obj = {"Image": "id", "RestartCount": 0, "State": {"Running": True}}
        self.docker.side_effect = ["id", "cid"] + [json.dumps([obj])] * 7
        deploy.verify(self.root, ["compose"], "bot", "image")
        obj["RestartCount"] = 1
        self.docker.side_effect = ["id", "cid", json.dumps([obj])]
        with self.assertRaises(RuntimeError):
            deploy.verify(self.root, ["compose"], "bot", "image")

    def test_http_alerts(self):
        error = deploy.HTTPError("url", 403, "Forbidden", {}, None)
        self.latest.side_effect = [error, error, error, "v1.0.1", "v1.0.1", "v1.0.1", error]
        for apply in (False, True, True):
            with self.assertRaises(deploy.HTTPError):
                deploy.update(self.cfg, apply)
        self.report.assert_called_once()
        self.assertIn("403", self.report.call_args.args[0])
        deploy.update(self.cfg, False)
        self.report.assert_called_once()
        deploy.update(self.cfg, True)
        deploy.update(self.cfg, True)
        self.assertEqual(self.report.call_count, 2)
        self.assertIn("normalizada", self.report.call_args.args[0])
        with self.assertRaises(deploy.HTTPError):
            deploy.update(self.cfg, True)
        self.assertEqual(self.report.call_count, 3)
        self.docker.assert_not_called()

    def test_failed_notification_retries(self):
        self.latest.side_effect = deploy.HTTPError("url", 403, "Forbidden", {}, None)
        self.report.side_effect = [None, True]
        for _ in range(3):
            with self.assertRaises(deploy.HTTPError):
                deploy.update(self.cfg, True)
        self.assertEqual(self.report.call_count, 2)

    @patch.dict("os.environ", {"DEPLOY_GITHUB_TOKEN": "private"})
    def test_github_diagnostic(self):
        error = deploy.HTTPError("url", 403, "", {"X-RateLimit-Remaining": "0"}, io.BytesIO(b"private"))
        reason = deploy.github_reason(error)
        self.assertIn("limite", reason)
        self.assertIn("com token", reason)
        self.assertNotIn("private", reason)
        error = deploy.HTTPError("url", 403, "", {}, io.BytesIO(b"Resource not accessible by personal access token"))
        self.assertIn("insuficiente", deploy.github_reason(error))
