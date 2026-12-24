import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import migrate_telegram as agent


class MigrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.old = root / "old"
        self.old.mkdir()
        self.base = root / "agent"
        self.new = self.base / "services" / "telegram-bot"
        self.new.mkdir(parents=True)
        (self.new / "compose.yaml").touch()
        (self.old / "infra").mkdir()
        (self.old / agent.OLD_COMPOSE).touch()
        self.env = (
            b"COMPOSE_FILE=infra/compose.ghcr.yaml\r\nBOT_IMAGE_TAG=v1.2.0\r\nKEY=test"
        )
        (self.old / ".env").write_bytes(self.env)
        (self.old / ".env.token").write_bytes(b"fake")
        self.config = self.base / "deploy.toml"
        self.initial = (
            '[[projects]]\nservice="other"\n# keep\n[[projects]]\n'
            f'directory = "{self.old.as_posix()}" # keep path comment\n'
            f'compose = "{agent.OLD_COMPOSE}"\nservice = "telegram-bot"\n'
            f'repo = "{agent.REPO}"\nvariable = "BOT_IMAGE_TAG"\n'
        ).encode()
        self.config.write_bytes(self.initial)
        for name in ["docker", "subprocess.run", "verify"]:
            mock = patch("migrate_telegram." + name)
            setattr(self, name.split(".")[0], mock.start())
            self.addCleanup(mock.stop)
        self.docker.side_effect = self.simulate

    def simulate(self, root, *args):
        image = f"ghcr.io/{agent.REPO}:v1.2.0"
        if "json" in args:
            return '{"name":"homelab-telegram-bot","services":{"telegram-bot":{"environment":{}}}}'
        if "--images" in args:
            return image
        if args[0] == "inspect":
            folder = self.old / "infra" if root == self.old else self.new
            return f"id|{image}|{agent.PROJECT}|{folder}"
        return "id"

    def migrate(self, apply=True):
        agent.migrate(self.base, self.old, self.new, apply)

    def test_preview(self):
        self.migrate(False)
        self.assertFalse((self.new / ".env").exists())
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.verify.assert_not_called()

    def test_migration(self):
        self.migrate()
        self.assertEqual(
            (self.new / ".env").read_bytes(),
            self.env.replace(b"infra/compose.ghcr.yaml", b"compose.yaml"),
        )
        self.assertEqual((self.new / ".env.token").read_bytes(), b"fake")
        self.assertEqual((self.old / ".env").read_bytes(), self.env)
        self.assertIn("# keep path comment", self.config.read_text())
        self.assertIn(self.new.as_posix(), self.config.read_text())
        self.assertEqual(
            next(self.base.parent.glob("backup-telegram-*/deploy.toml")).read_bytes(),
            self.initial,
        )
        self.verify.assert_called_once()

    def test_rollback(self):
        self.verify.side_effect = [RuntimeError("health"), None]
        with self.assertRaisesRegex(RuntimeError, "health"):
            self.migrate()
        self.assertEqual(self.verify.call_args.args[0], self.old)
        self.assertEqual(self.config.read_bytes(), self.initial)
        self.assertFalse((self.new / ".env.token").exists())

    def test_preserve_destination(self):
        (self.new / ".env").write_bytes(b"existing")
        with self.assertRaises(RuntimeError):
            self.migrate()
        self.assertEqual((self.new / ".env").read_bytes(), b"existing")
        self.docker.assert_not_called()

    def test_configuration_mismatch(self):
        with (
            patch.object(agent, "service_settings", side_effect=[{"x": 1}, {"x": 2}]),
            self.assertRaisesRegex(RuntimeError, "divergentes"),
        ):
            self.migrate()
        self.verify.assert_not_called()
        self.assertFalse((self.new / ".env").exists())
