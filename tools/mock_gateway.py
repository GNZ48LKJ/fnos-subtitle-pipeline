from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockGatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        print(f"[mock-gateway] {format % args}", flush=True)

    def _send(self, status: int, payload: object) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path.rstrip("/") == "/healthz":
            self._send(200, {"ok": True, "mode": "local-mock"})
            return
        self._send(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length)
        if self.path.endswith("/audio/transcriptions"):
            self._send(
                200,
                {
                    "text": "This is a local demo. The subtitle pipeline is working.",
                    "segments": [
                        {"start": 0.0, "end": 1.6, "text": "This is a local demo."},
                        {"start": 1.7, "end": 3.4, "text": "The subtitle pipeline is working."},
                    ],
                },
            )
            return
        if self.path.endswith("/chat/completions"):
            try:
                request = json.loads(body)
                prompt = request["messages"][-1]["content"]
                segments = json.loads(prompt.split("Segments to translate:\n", 1)[1])
                demo_lines = [
                    "这是本地演示字幕。",
                    "字幕流水线工作正常。",
                ]
                mapping = {
                    str(segment["id"]): demo_lines[index]
                    if index < len(demo_lines)
                    else f"演示字幕 {index + 1}"
                    for index, segment in enumerate(segments)
                }
                self._send(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(mapping, ensure_ascii=False)
                                }
                            }
                        ]
                    },
                )
            except Exception as exc:
                self._send(400, {"error": {"message": f"mock error: {exc}"}})
            return
        self._send(404, {"error": {"message": "not found"}})


def main() -> None:
    parser = argparse.ArgumentParser(description="Local OpenAI-compatible demo gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18080)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), MockGatewayHandler)
    print(
        f"[mock-gateway] listening on http://{args.host}:{args.port}/v1",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
