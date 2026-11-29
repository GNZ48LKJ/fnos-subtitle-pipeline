from __future__ import annotations

import json
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from subtitle_pipeline.config import Config
from subtitle_pipeline.pipeline import PipelineError, SubtitlePipeline


class E2EHandler(BaseHTTPRequestHandler):
    chat_fail = False
    asr_calls = 0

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
            type(self).asr_calls += 1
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
            if self.chat_fail:
                self._send(500, {"error": {"message": "simulated failure"}})
                return
            request = json.loads(body)
            prompt = request["messages"][-1]["content"]
            segments = json.loads(prompt.split("Segments to translate:\n", 1)[1])
            mapping = {
                str(segment["id"]): f"中文{segment['id']}"
                for segment in segments
            }
            self._send(
                200,
                {"choices": [{"message": {"content": json.dumps(mapping, ensure_ascii=False)}}]},
            )
            return
        self._send(404, {"error": {"message": "not found"}})


def make_test_video(path: Path) -> None:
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


def build_config(
    base_url: str,
    root: Path,
    *,
    delete_source: bool,
    output_mode: str = "both",
) -> Config:
    return Config.from_env(
        {
            "WATCH_DIR": str(root / "in"),
            "OUTPUT_DIR": str(root / "out"),
            "STATE_DIR": str(root / "state"),
            "ASR_BASE_URL": base_url,
            "ASR_API_KEY": "test",
            "ASR_MODEL": "whisper-1",
            "LLM_BASE_URL": base_url,
            "LLM_API_KEY": "test",
            "LLM_MODEL": "deepseek-chat",
            "ASR_CHUNK_SECONDS": "1200",
            "STABLE_SECONDS": "1",
            "SCAN_INTERVAL": "5",
            "MIN_FILE_MB": "0.0001",
            "DELETE_SOURCE": "true" if delete_source else "false",
            "OUTPUT_MODE": output_mode,
            "API_RETRIES": "0",
            "TARGET_SUFFIX": "zh",
        }
    )


class PipelineE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), E2EHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        E2EHandler.chat_fail = False
        E2EHandler.asr_calls = 0

    def test_success_writes_subtitles_and_deletes_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = build_config(self.base_url, root, delete_source=True)
            video = config.watch_dir / "nested" / "sample.mp4"
            video.parent.mkdir(parents=True)
            make_test_video(video)

            pipeline = SubtitlePipeline(config)
            try:
                processed = pipeline.process_file(video, force=True)
            finally:
                pipeline.close()

            self.assertTrue(processed)
            bilingual = config.output_dir / "nested" / "sample.bilingual.srt"
            target = config.output_dir / "nested" / "sample.zh.srt"
            self.assertTrue(bilingual.exists())
            self.assertTrue(target.exists())
            content = bilingual.read_text(encoding="utf-8")
            self.assertIn("中文0\nHello world.", content)
            self.assertFalse(video.exists())

    def test_failure_keeps_source(self) -> None:
        E2EHandler.chat_fail = True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = build_config(self.base_url, root, delete_source=True)
            video = config.watch_dir / "sample.mp4"
            config.watch_dir.mkdir(parents=True)
            make_test_video(video)

            pipeline = SubtitlePipeline(config)
            try:
                with self.assertRaises(PipelineError):
                    pipeline.process_file(video, force=True)
            finally:
                pipeline.close()

            self.assertTrue(video.exists())
            self.assertFalse((config.output_dir / "sample.bilingual.srt").exists())

    def test_target_only_output_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = build_config(
                self.base_url,
                root,
                delete_source=False,
                output_mode="target_only",
            )
            video = config.watch_dir / "sample.mp4"
            config.watch_dir.mkdir(parents=True)
            make_test_video(video)

            pipeline = SubtitlePipeline(config)
            try:
                processed = pipeline.process_file(video, force=True)
            finally:
                pipeline.close()

            self.assertTrue(processed)
            self.assertTrue((config.output_dir / "sample.zh.srt").exists())
            self.assertFalse((config.output_dir / "sample.bilingual.srt").exists())

    def test_success_state_prevents_automatic_reprocess(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = build_config(
                self.base_url,
                root,
                delete_source=False,
                output_mode="target_only",
            )
            video = config.watch_dir / "sample.mp4"
            config.watch_dir.mkdir(parents=True)
            make_test_video(video)

            pipeline = SubtitlePipeline(config)
            try:
                self.assertTrue(pipeline.process_file(video, force=True))
                target = config.output_dir / "sample.zh.srt"
                self.assertTrue(target.exists())
                stat = video.stat()
                pipeline.state.mark_processing(video, stat.st_size, stat.st_mtime_ns)
                self.assertFalse(pipeline.needs_work(video))
                self.assertTrue(
                    pipeline.state.is_success(video, stat.st_size, stat.st_mtime_ns)
                )
                target.unlink()
                asr_calls = E2EHandler.asr_calls

                self.assertFalse(pipeline.needs_work(video))
                self.assertFalse(pipeline.process_file(video))
                self.assertEqual(E2EHandler.asr_calls, asr_calls)
            finally:
                pipeline.close()

    def test_translation_retry_reuses_asr_cache(self) -> None:
        E2EHandler.chat_fail = True
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = build_config(self.base_url, root, delete_source=False)
            video = config.watch_dir / "sample.mp4"
            config.watch_dir.mkdir(parents=True)
            make_test_video(video)

            first = SubtitlePipeline(config)
            try:
                with self.assertRaises(PipelineError):
                    first.process_file(video, force=True)
            finally:
                first.close()
            self.assertEqual(E2EHandler.asr_calls, 1)

            E2EHandler.chat_fail = False
            second = SubtitlePipeline(config)
            try:
                processed = second.process_file(video, force=True)
            finally:
                second.close()
            self.assertTrue(processed)
            self.assertEqual(E2EHandler.asr_calls, 1)
            self.assertTrue((config.output_dir / "sample.bilingual.srt").exists())


if __name__ == "__main__":
    unittest.main()
