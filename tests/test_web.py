from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from subtitle_pipeline.config import Config
from subtitle_pipeline.web import create_app


def make_config(root: Path) -> Config:
    return Config.from_env(
        {
            "WATCH_DIR": str(root / "in"),
            "OUTPUT_DIR": str(root / "out"),
            "STATE_DIR": str(root / "state"),
            "ASR_BASE_URL": "http://127.0.0.1:9/v1",
            "ASR_API_KEY": "asr-key",
            "ASR_MODEL": "whisper-1",
            "LLM_BASE_URL": "http://127.0.0.1:9/v1",
            "LLM_API_KEY": "llm-key",
            "LLM_MODEL": "deepseek-chat",
            "LLM_FALLBACK_BASE_URL": "https://fallback.example/v1",
            "LLM_FALLBACK_API_KEY": "fallback-key",
            "LLM_FALLBACK_MODEL": "fallback-model",
            "WEB_USERNAME": "admin",
            "WEB_PASSWORD": "correct horse battery staple",
            "WEB_SECRET_KEY": "test-secret",
            "WEB_COOKIE_SECURE": "false",
            "MIN_FILE_MB": "0.0001",
        }
    )


def csrf_from_html(html: str) -> str:
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found")
    return match.group(1)


class WebTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config = make_config(self.root)
        self.app = create_app(self.config, start_worker=False)
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def login(self) -> None:
        response = self.client.get("/login")
        token = csrf_from_html(response.get_data(as_text=True))
        response = self.client.post(
            "/login",
            data={
                "_csrf": token,
                "username": "admin",
                "password": "correct horse battery staple",
                "next": "/",
            },
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 302)

    def session_csrf(self) -> str:
        with self.client.session_transaction() as session:
            return session["csrf"]

    def test_login_required_for_api(self) -> None:
        response = self.client.get("/api/status")
        self.assertEqual(response.status_code, 401)

    def test_login_and_dashboard(self) -> None:
        self.login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("运行状态", response.get_data(as_text=True))

    def test_settings_update_and_validation(self) -> None:
        self.login()
        token = self.session_csrf()
        payload = {
            "llm_model": "qwen-plus",
            "target_language": "繁體中文",
            "output_mode": "target_only",
            "llm_fallback_enabled": True,
            "llm_fallback_model": "group/gemini",
            "delete_source": False,
            "delete_mode": "delete",
        }
        response = self.client.post(
            "/api/settings",
            data=json.dumps(payload),
            content_type="application/json",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()["data"]
        self.assertEqual(data["llm_model"], "qwen-plus")
        self.assertEqual(data["target_language"], "繁體中文")
        self.assertEqual(data["output_mode"], "target_only")
        self.assertEqual(data["llm_fallback_model"], "group/gemini")
        self.assertNotIn("asr-key", json.dumps(data))
        self.assertNotIn("llm-key", json.dumps(data))

        bad = self.client.post(
            "/api/settings",
            data=json.dumps({"scan_interval": 1}),
            content_type="application/json",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(bad.status_code, 400)

    def test_csrf_required_for_settings(self) -> None:
        self.login()
        response = self.client.post(
            "/api/settings",
            data=json.dumps({"llm_model": "x"}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 403)

    def test_masked_keys_are_not_returned(self) -> None:
        self.login()
        response = self.client.get("/api/settings")
        self.assertEqual(response.status_code, 200)
        text = response.get_data(as_text=True)
        self.assertNotIn("asr-key", text)
        self.assertNotIn("llm-key", text)
        self.assertIn("asr_api_key_set", text)

    def test_multiple_primary_models_are_saved_in_order(self) -> None:
        self.login()
        response = self.client.post(
            "/api/settings",
            data=json.dumps(
                {
                    "llm_models_text": "model-a\nmodel-b\nmodel-c",
                }
            ),
            content_type="application/json",
            headers={"X-CSRF-Token": self.session_csrf()},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()["data"]
        self.assertEqual(data["llm_models"], ["model-a", "model-b", "model-c"])
        self.assertEqual(data["llm_model"], "model-a")

    def test_paths_can_be_changed_and_browsed(self) -> None:
        self.login()
        new_watch = self.root / "new-watch"
        new_output = self.root / "new-output"
        new_watch.mkdir()
        (new_watch / "movie.mp4").write_bytes(b"x")
        token = self.session_csrf()
        response = self.client.post(
            "/api/settings",
            data=json.dumps(
                {
                    "watch_dir": str(new_watch),
                    "output_dir": str(new_output),
                }
            ),
            content_type="application/json",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()["data"]
        self.assertEqual(data["watch_dir"], str(new_watch))
        self.assertTrue(new_output.exists())

        listing = self.client.get(
            "/api/fs",
            query_string={"path": str(new_watch), "mode": "video"},
        )
        self.assertEqual(listing.status_code, 200)
        entries = listing.get_json()["data"]["entries"]
        self.assertTrue(any(entry["name"] == "movie.mp4" for entry in entries))

        bad = self.client.post(
            "/api/settings",
            data=json.dumps({"watch_dir": str(self.root / "missing")}),
            content_type="application/json",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(bad.status_code, 400)

    def test_aliyun_provider_can_be_saved(self) -> None:
        self.login()
        token = self.session_csrf()
        response = self.client.post(
            "/api/settings",
            data=json.dumps(
                {
                    "asr_provider": "aliyun",
                    "asr_base_url": "https://dashscope.aliyuncs.com/api/v1",
                    "asr_model": "qwen-audio-3.1-asr-flash-filetrans",
                    "aliyun_upload_base_url": "https://dashscope.aliyuncs.com/api/v1",
                    "aliyun_poll_timeout": 1800,
                    "aliyun_poll_interval": 3,
                }
            ),
            content_type="application/json",
            headers={"X-CSRF-Token": token},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        data = response.get_json()["data"]
        self.assertEqual(data["asr_provider"], "aliyun")
        self.assertEqual(data["asr_model"], "qwen-audio-3.1-asr-flash-filetrans")

    @patch("subtitle_pipeline.web.OpenAICompatibleClient")
    def test_fallback_llm_probe_uses_fallback_config(self, client_class) -> None:
        self.login()
        client = client_class.return_value
        client.chat.return_value = "OK"
        response = self.client.post(
            "/api/test/llm/fallback",
            headers={"X-CSRF-Token": self.session_csrf()},
        )
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        payload = response.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["model"], "fallback-model")
        self.assertEqual(payload["message"], "OK")

        client_class.assert_called_once()
        client_args = client_class.call_args.kwargs
        self.assertEqual(client_args["base_url"], "https://fallback.example/v1")
        self.assertEqual(client_args["api_key"], "fallback-key")
        self.assertEqual(client.chat.call_args.kwargs["model"], "fallback-model")
        client.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
