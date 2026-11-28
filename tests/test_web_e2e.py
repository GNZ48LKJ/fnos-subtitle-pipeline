from __future__ import annotations

import json
import re
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from subtitle_pipeline.config import Config
from subtitle_pipeline.web import create_app


class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path.endswith("/audio/transcriptions"):
            self._send(
                200,
                {
                    "text": "Hello world. Second line.",
                    "segments": [
                        {"start": 0.0, "end": 1.0, "text": "Hello world."},
                        {"start": 1.0, "end": 2.0, "text": "Second line."},
                    ],
                },
            )
            return
        if self.path.endswith("/chat/completions"):
            request = json.loads(body)
            prompt = request["messages"][-1]["content"]
            segments = json.loads(prompt.split("Segments to translate:\n", 1)[1])
            mapping = {str(item["id"]): f"中文{item['id']}" for item in segments}
            self._send(
                200,
                {"choices": [{"message": {"content": json.dumps(mapping, ensure_ascii=False)}}]},
            )
            return
        self._send(404, {"error": {"message": "not found"}})


def make_video(path: Path) -> None:
    result = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:d=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-shortest",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr)


def csrf_from_html(html: str) -> str:
    match = re.search(r'name="_csrf" value="([^"]+)"', html)
    if not match:
        raise AssertionError("CSRF token not found")
    return match.group(1)


class WebWorkerE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), GatewayHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_web_worker_processes_file_and_deletes_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = Config.from_env(
                {
                    "WATCH_DIR": str(root / "in"),
                    "OUTPUT_DIR": str(root / "out"),
                    "STATE_DIR": str(root / "state"),
                    "ASR_BASE_URL": self.base_url,
                    "ASR_API_KEY": "test",
                    "ASR_MODEL": "whisper-1",
                    "LLM_BASE_URL": self.base_url,
                    "LLM_API_KEY": "test",
                    "LLM_MODEL": "deepseek-chat",
                    "ASR_CHUNK_SECONDS": "1200",
                    "STABLE_SECONDS": "1",
                    "SCAN_INTERVAL": "5",
                    "MIN_FILE_MB": "0.0001",
                    "DELETE_SOURCE": "true",
                    "PROCESS_EXISTING": "true",
                    "API_RETRIES": "0",
                    "WEB_USERNAME": "admin",
                    "WEB_PASSWORD": "test-password",
                    "WEB_SECRET_KEY": "test-secret",
                }
            )
            config.watch_dir.mkdir(parents=True)
            video = config.watch_dir / "sample.mp4"
            make_video(video)

            app = create_app(config, start_worker=True)
            worker = app.extensions["subtitle"]["worker"]
            try:
                client = app.test_client()
                login_page = client.get("/login")
                token = csrf_from_html(login_page.get_data(as_text=True))
                client.post(
                    "/login",
                    data={
                        "_csrf": token,
                        "username": "admin",
                        "password": "test-password",
                        "next": "/",
                    },
                )
                with client.session_transaction() as session:
                    token = session["csrf"]
                client.post("/api/scan", headers={"X-CSRF-Token": token})

                deadline = time.time() + 30
                jobs: list[dict] = []
                while time.time() < deadline:
                    response = client.get("/api/jobs?limit=20")
                    jobs = response.get_json()["data"]
                    if any(job["status"] == "success" for job in jobs):
                        break
                    if any(job["status"] == "failed" for job in jobs):
                        self.fail(f"Web worker job failed: {jobs}")
                    time.sleep(0.5)

                self.assertTrue(any(job["status"] == "success" for job in jobs), jobs)
                self.assertTrue((config.output_dir / "sample.bilingual.srt").exists())
                self.assertTrue((config.output_dir / "sample.zh.srt").exists())
                self.assertFalse(video.exists())
            finally:
                worker.stop()


if __name__ == "__main__":
    unittest.main()
