"""No startup path for the demo may take over a normal workbench session."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.api.server import COOKIE, make_app
from backend.demo import DEMO_ACCOUNTS, DemoModels
from scripts.offline_demo import PASSWORD_FILE, configure_demo, init_main


class OfflineIsolationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.base = self.root / "isolated"
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "PROCUREMENT_DEMO_DIR": str(self.base),
                    "PROCUREMENT_DATA_DIR": str(self.root / "untouched"),
                    "PROCUREMENT_STORAGE_KEY": "unusable",
                    "DATABASE_BACKEND": "mysql",
                    "DEEPSEEK_API_KEY": "test",
                    "LANGSMITH_TRACING": "true",
                    "MONITOR_AUTOSTART": "true",
                    "PUBLIC_ORIGIN": "https://example.invalid",
                },
            )
        )
        self.enterContext(patch.object(sys, "argv", ["manage.py", "init-demo"]))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_configuration_is_local_to_dedicated_folder(self):
        folder = configure_demo()
        self.assertEqual(folder.parent, self.base.resolve())
        self.assertEqual(Path(os.environ["LOG_DIR"]).parent, folder)
        for key in ("DEEPSEEK_API_KEY", "PROCUREMENT_STORAGE_KEY", "PUBLIC_ORIGIN"):
            self.assertNotIn(key, os.environ)
        self.assertEqual(os.environ["PYTHON_DOTENV_DISABLED"], "1")
        self.assertEqual(os.environ["DATABASE_BACKEND"], "sqlite")
        self.assertEqual(os.environ["MONITOR_AUTOSTART"], "false")
        self.assertEqual(os.environ["LANGSMITH_TRACING"], "false")

    def test_reject_unrelated_nonempty_directory(self):
        self.base.mkdir()
        sentinel = self.base / "procurement.sqlite"
        sentinel.write_bytes(b"unrelated")
        with self.assertRaises(SystemExit):
            init_main()
        self.assertEqual(list(self.base.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"unrelated")

    def test_reinitialize_preserves_credentials_and_session_cookie(self):
        init_main()
        folder = configure_demo()
        password = (folder / PASSWORD_FILE).read_text(encoding="ascii")
        key = (folder / "storage.key").read_bytes()
        init_main()
        self.assertEqual(key, (folder / "storage.key").read_bytes())
        self.assertFalse((self.root / "untouched").exists())
        with TestClient(
            make_app(folder, DemoModels, offline_demo=True, start_worker=False)
        ) as client:
            accounts = client.get("/api/demo-accounts").json()
            self.assertEqual({row["id"] for row in accounts}, set(DEMO_ACCOUNTS))
            account = {"account": "demo-buyer"}
            self.assertEqual(
                client.post("/api/demo-accounts/password", json=account).status_code,
                404,
            )
            client.cookies.set(COOKIE, "existing-session")
            response = client.post("/api/login", json={**account, "password": password})
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(COOKIE + "=", response.headers["set-cookie"])
            self.assertEqual(len(client.get("/api/workbench").json()["tasks"]), 1)
            self.assertEqual(client.post("/api/logout").status_code, 200)
            self.assertEqual(client.cookies[COOKIE], "existing-session")
            self.assertEqual(client.get("/api/session").status_code, 401)
