from __future__ import annotations

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from newsbot.xpost import CredentialsError, _refresh, _store_tokens, load_credentials


class TokenTests(unittest.TestCase):
    def setUp(self):
        self.saved = {
            key: os.environ.get(key)
            for key in ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_ACCESS_TOKEN", "X_REFRESH_TOKEN")
        }
        os.environ["X_CLIENT_ID"] = "client"
        os.environ["X_CLIENT_SECRET"] = "secret"
        os.environ["X_ACCESS_TOKEN"] = "old-access"
        os.environ["X_REFRESH_TOKEN"] = "old-refresh"

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_refresh_replaces_both_tokens_and_keeps_other_settings(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / ".env"
            path.write_text(
                "X_CLIENT_ID=client\nX_ACCESS_TOKEN=old-access\nAI_API_KEY=keep\n",
                encoding="utf-8",
            )

            class Response:
                status_code = 200

                def json(self):
                    return {"access_token": "new-access", "refresh_token": "new-refresh"}

            with patch("newsbot.xpost.app_dir", return_value=Path(folder)), patch(
                "requests.post", return_value=Response()
            ) as posted:
                _refresh()
            text = path.read_text(encoding="utf-8")
            self.assertIn("X_ACCESS_TOKEN=new-access", text)
            self.assertIn("X_REFRESH_TOKEN=new-refresh", text)
            self.assertIn("AI_API_KEY=keep", text)
            self.assertEqual(os.environ["X_ACCESS_TOKEN"], "new-access")
            self.assertEqual(posted.call_args.kwargs["data"]["grant_type"], "refresh_token")
            self.assertEqual(posted.call_args.kwargs["data"]["refresh_token"], "old-refresh")

    def test_store_tokens_appends_when_the_file_has_no_token_lines(self):
        with TemporaryDirectory() as folder:
            with patch("newsbot.xpost.app_dir", return_value=Path(folder)):
                _store_tokens("access-2", "refresh-2")
            text = (Path(folder) / ".env").read_text(encoding="utf-8")
            self.assertIn("X_ACCESS_TOKEN=access-2", text)
            self.assertIn("X_REFRESH_TOKEN=refresh-2", text)

    def test_missing_refresh_token_is_rejected(self):
        os.environ["X_REFRESH_TOKEN"] = ""
        with self.assertRaises(CredentialsError):
            load_credentials()
