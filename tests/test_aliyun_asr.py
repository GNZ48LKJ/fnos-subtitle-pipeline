from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from subtitle_pipeline.asr import AliyunFiletransClient


class AliyunMockHandler(BaseHTTPRequestHandler):
    base_url = ""
    no_words = False

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.startswith("/api/v1/uploads"):
            self._send(
                200,
                {
                    "data": {
                        "upload_host": f"{self.base_url}/api/upload",
                        "upload_dir": "temp/audio",
                        "oss_access_key_id": "test-ak",
                        "signature": "sig",
                        "policy": "policy",
                        "x_oss_object_acl": "private",
                        "x_oss_forbid_overwrite": "true",
                        "expire_in_seconds": 300,
                    }
                },
            )
            return
        if self.path == "/api/v1/tasks/task-1":
            if self.no_words:
                self._send(
                    200,
                    {
                        "output": {
                            "task_status": "FAILED",
                            "code": "ASR_RESPONSE_HAVE_NO_WORDS",
                            "message": "ASR_RESPONSE_HAVE_NO_WORDS",
                        }
                    },
                )
                return
            self._send(
                200,
                {
                    "output": {
                        "task_status": "SUCCEEDED",
                        "results": [
                            {
                                "subtask_status": "SUCCEEDED",
                                "transcription_url": f"{self.base_url}/result.json",
                            }
                        ],
                    }
                },
            )
            return
        if self.path == "/result.json":
            self._send(
                200,
                {
                    "properties": {"original_duration_in_milliseconds": 2400},
                    "transcripts": [
                        {
                            "sentences": [
                                {"begin_time": 0, "end_time": 900, "text": "第一句"},
                                {"begin_time": 1000, "end_time": 2300, "text": "第二句"},
                            ]
                        }
                    ],
                },
            )
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if self.path == "/api/upload":
            self.rfile.read(length)
            self._send(200, {})
            return
        if self.path == "/api/v1/services/audio/asr/transcription":
            self.rfile.read(length)
            self._send(200, {"output": {"task_id": "task-1", "task_status": "PENDING"}})
            return
        self.rfile.read(length)
        self._send(404, {"error": "not found"})


class AliyunAsrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), AliyunMockHandler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        AliyunMockHandler.base_url = cls.base_url
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    def setUp(self) -> None:
        AliyunMockHandler.no_words = False

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_filetrans_flow(self) -> None:
        client = AliyunFiletransClient(
            base_url=f"{self.base_url}/api/v1",
            upload_base_url=f"{self.base_url}/api/v1",
            api_key="test-key",
            poll_timeout=30,
            poll_interval=1,
            timeout=10,
            retries=0,
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                audio = Path(tmp) / "audio.mp3"
                audio.write_bytes(b"fake audio")
                cues = client.transcribe(
                    audio,
                    model="qwen-audio-3.1-asr-flash-filetrans",
                    language="zh",
                )
        finally:
            client.close()
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].text, "第一句")
        self.assertAlmostEqual(cues[1].start, 1.0)
        self.assertAlmostEqual(cues[1].end, 2.3)

    def test_no_words_is_treated_as_empty_result(self) -> None:
        AliyunMockHandler.no_words = True
        client = AliyunFiletransClient(
            base_url=f"{self.base_url}/api/v1",
            upload_base_url=f"{self.base_url}/api/v1",
            api_key="test-key",
            poll_timeout=30,
            poll_interval=1,
            timeout=10,
            retries=0,
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                audio = Path(tmp) / "silence.wav"
                audio.write_bytes(b"fake audio")
                probe = client.probe_transcription(
                    audio,
                    model="qwen-audio-3.1-asr-flash-filetrans",
                )
        finally:
            client.close()
        self.assertTrue(probe["supports_timestamps"])
        self.assertEqual(probe["segments"], 0)


if __name__ == "__main__":
    unittest.main()
