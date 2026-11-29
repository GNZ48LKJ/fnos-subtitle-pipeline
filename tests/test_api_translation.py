from __future__ import annotations

import json
import re
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from subtitle_pipeline.api import ApiError, OpenAICompatibleClient
from subtitle_pipeline.srt import Cue
from subtitle_pipeline.translation import TranslationError, Translator


class MockHandler(BaseHTTPRequestHandler):
    asr_payload: dict = {}
    chat_fail = False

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
            self._send(200, self.asr_payload)
            return
        if self.path.endswith("/chat/completions"):
            if self.chat_fail:
                self._send(500, {"error": {"message": "simulated failure"}})
                return
            request = json.loads(body)
            prompt = request["messages"][-1]["content"]
            marker = "Segments to translate:\n"
            segments = json.loads(prompt.split(marker, 1)[1])
            mapping = {
                str(segment["id"]): f"译文{segment['id']}:{segment['text']}"
                for segment in segments
            }
            self._send(
                200,
                {"choices": [{"message": {"content": json.dumps(mapping, ensure_ascii=False)}}]},
            )
            return
        self._send(404, {"error": {"message": "not found"}})


class ApiTranslationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self) -> None:
        MockHandler.chat_fail = False
        MockHandler.asr_payload = {
            "text": "Hello world",
            "segments": [
                {"start": 0.0, "end": 1.0, "text": "Hello world"},
                {"start": 1.1, "end": 2.0, "text": "Second line"},
            ],
        }

    def test_transcribe_verbose_json(self) -> None:
        client = OpenAICompatibleClient(
            base_url=self.base_url,
            api_key="test",
            timeout=10,
            retries=0,
        )
        try:
            with tempfile.TemporaryDirectory() as tmp:
                audio = Path(tmp) / "audio.mp3"
                audio.write_bytes(b"fake mp3")
                cues = client.transcribe(audio, model="whisper-1")
        finally:
            client.close()
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0].text, "Hello world")
        self.assertAlmostEqual(cues[1].start, 1.1)

    def test_translate_batch(self) -> None:
        client = OpenAICompatibleClient(
            base_url=self.base_url,
            api_key="test",
            timeout=10,
            retries=0,
        )
        translator = Translator(
            client,
            model="deepseek-chat",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
        )
        try:
            result = translator.translate(
                [
                    Cue(start=0, end=1, text="Hello"),
                    Cue(start=1, end=2, text="World"),
                ]
            )
        finally:
            client.close()
        self.assertEqual(result[0], "译文0:Hello")
        self.assertEqual(result[1], "译文1:World")

    def test_refusal_is_reported_clearly(self) -> None:
        class RefusalClient:
            def chat(self, messages, **kwargs):
                return "抱歉，系统检测到您当前输入的信息存在敏感内容，我无法响应您的请求。"

        translator = Translator(
            RefusalClient(),
            model="test-model",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
        )
        with self.assertRaises(TranslationError) as context:
            translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertIn("拒绝翻译", str(context.exception))

    def test_refused_batch_uses_fallback_model(self) -> None:
        class RefusalClient:
            def chat(self, messages, **kwargs):
                return "抱歉，系统检测到您当前输入的信息存在敏感内容，我无法响应您的请求。"

        class FallbackClient:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, **kwargs):
                self.calls += 1
                return json.dumps({"0": "备用译文"}, ensure_ascii=False)

        fallback = FallbackClient()
        translator = Translator(
            RefusalClient(),
            model="primary",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
            fallback_client=fallback,
            fallback_model="fallback",
        )
        result = translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertEqual(result, ["备用译文"])
        self.assertEqual(fallback.calls, 1)

    def test_invalid_json_batch_uses_fallback_model(self) -> None:
        class BadJsonClient:
            def chat(self, messages, **kwargs):
                return "not json"

        class FallbackClient:
            def chat(self, messages, **kwargs):
                return json.dumps({"0": "备用译文"}, ensure_ascii=False)

        translator = Translator(
            BadJsonClient(),
            model="primary",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
            fallback_client=FallbackClient(),
            fallback_model="fallback",
        )
        result = translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertEqual(result, ["备用译文"])

    def test_empty_content_uses_fallback_model(self) -> None:
        class EmptyClient:
            def chat(self, messages, **kwargs):
                raise ApiError("LLM returned empty content")

        class FallbackClient:
            def chat(self, messages, **kwargs):
                return json.dumps({"0": "备用译文"}, ensure_ascii=False)

        translator = Translator(
            EmptyClient(),
            model="primary",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
            fallback_client=FallbackClient(),
            fallback_model="fallback",
        )
        result = translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertEqual(result, ["备用译文"])

    def test_content_filter_uses_fallback_model(self) -> None:
        class FilteredClient:
            def chat(self, messages, **kwargs):
                raise ApiError("LLM refused content (finish_reason=content_filter)")

        class FallbackClient:
            def chat(self, messages, **kwargs):
                return json.dumps({"0": "备用译文"}, ensure_ascii=False)

        translator = Translator(
            FilteredClient(),
            model="primary",
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
            fallback_client=FallbackClient(),
            fallback_model="fallback",
        )
        result = translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertEqual(result, ["备用译文"])

    def test_primary_model_chain_tries_next_before_fallback(self) -> None:
        class ChainClient:
            def __init__(self):
                self.models = []

            def chat(self, messages, **kwargs):
                model = kwargs["model"]
                self.models.append(model)
                if model == "primary-a":
                    raise ApiError("LLM refused content (finish_reason=content_filter)")
                return json.dumps({"0": "第二主模型译文"}, ensure_ascii=False)

        class FallbackClient:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, **kwargs):
                self.calls += 1
                return json.dumps({"0": "备用译文"}, ensure_ascii=False)

        client = ChainClient()
        fallback = FallbackClient()
        translator = Translator(
            client,
            model="primary-a",
            models=["primary-a", "primary-b"],
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=10,
            glossary="",
            fallback_client=fallback,
            fallback_model="fallback",
        )
        result = translator.translate([Cue(start=0, end=1, text="Test line")])
        self.assertEqual(result, ["第二主模型译文"])
        self.assertEqual(client.models, ["primary-a", "primary-b"])
        self.assertEqual(fallback.calls, 0)

    def test_failed_primary_is_not_retried_on_later_batches(self) -> None:
        class FailingClient:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, **kwargs):
                self.calls += 1
                raise ApiError("LLM refused content (finish_reason=content_filter)")

        class FallbackClient:
            def __init__(self):
                self.calls = 0

            def chat(self, messages, **kwargs):
                self.calls += 1
                return json.dumps({"0": "甲", "1": "乙"}, ensure_ascii=False)

        client = FailingClient()
        fallback = FallbackClient()
        translator = Translator(
            client,
            model="primary",
            models=["primary"],
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=5,
            batch_segments=1,
            glossary="",
            fallback_client=fallback,
            fallback_model="fallback",
        )
        result = translator.translate(
            [
                Cue(start=0, end=1, text="First"),
                Cue(start=1, end=2, text="Second"),
            ]
        )
        self.assertEqual(result, ["甲", "乙"])
        self.assertEqual(client.calls, 1)
        self.assertEqual(fallback.calls, 2)

    def test_failed_batch_is_split_and_retried(self) -> None:
        class FailingClient:
            def chat(self, messages, **kwargs):
                raise ApiError("LLM refused content (finish_reason=content_filter)")

        class SplittingFallback:
            def chat(self, messages, **kwargs):
                prompt = messages[-1]["content"]
                segments = json.loads(prompt.split("Segments to translate:\n", 1)[1])
                if len(segments) > 1:
                    return "not json"
                identifier = str(segments[0]["id"])
                return json.dumps({identifier: f"译文{identifier}"}, ensure_ascii=False)

        translator = Translator(
            FailingClient(),
            model="primary",
            models=["primary"],
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=2,
            glossary="",
            fallback_client=SplittingFallback(),
            fallback_model="fallback",
        )
        result = translator.translate(
            [
                Cue(start=0, end=1, text="First"),
                Cue(start=1, end=2, text="Second"),
            ]
        )
        self.assertEqual(result, ["译文0", "译文1"])

    def test_small_number_of_rejected_segments_are_skipped(self) -> None:
        class FailingClient:
            def chat(self, messages, **kwargs):
                raise ApiError("LLM refused content (finish_reason=content_filter)")

        class PartialFallback:
            def chat(self, messages, **kwargs):
                prompt = messages[-1]["content"]
                segments = json.loads(prompt.split("Segments to translate:\n", 1)[1])
                identifier = str(segments[0]["id"])
                if identifier == "1":
                    return "not json"
                return json.dumps({identifier: "译文0"}, ensure_ascii=False)

        translator = Translator(
            FailingClient(),
            model="primary",
            models=["primary"],
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=1,
            glossary="",
            max_skipped_segments=5,
            fallback_client=PartialFallback(),
            fallback_model="fallback",
        )
        result = translator.translate(
            [
                Cue(start=0, end=1, text="First"),
                Cue(start=1, end=2, text="Second"),
            ]
        )
        self.assertEqual(result, ["译文0", ""])

    def test_six_rejected_segments_fail_the_file(self) -> None:
        class FailingClient:
            def chat(self, messages, **kwargs):
                raise ApiError("LLM refused content (finish_reason=content_filter)")

        class InvalidFallback:
            def chat(self, messages, **kwargs):
                return "not json"

        translator = Translator(
            FailingClient(),
            model="primary",
            models=["primary"],
            target_language="简体中文",
            source_language="English",
            temperature=0.2,
            max_tokens=1024,
            json_mode=True,
            batch_chars=1000,
            batch_segments=1,
            glossary="",
            max_skipped_segments=5,
            fallback_client=InvalidFallback(),
            fallback_model="fallback",
        )
        with self.assertRaises(TranslationError):
            translator.translate(
                [
                    Cue(start=index, end=index + 1, text=f"Line {index}")
                    for index in range(6)
                ]
            )


if __name__ == "__main__":
    unittest.main()
