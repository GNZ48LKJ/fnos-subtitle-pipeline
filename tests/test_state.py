from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from subtitle_pipeline.state import StateStore


class StateRetryTests(unittest.TestCase):
    def test_failure_retry_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "movie.mp4"
            video.write_bytes(b"video")
            stat = video.stat()
            state = StateStore(root / "state")

            state.mark_processing(video, stat.st_size, stat.st_mtime_ns)
            state.mark_failed(video, stat.st_size, stat.st_mtime_ns, "first")
            self.assertFalse(state.retries_exhausted(video, 1))

            state.mark_processing(video, stat.st_size, stat.st_mtime_ns)
            state.mark_failed(video, stat.st_size, stat.st_mtime_ns, "second")
            self.assertTrue(state.retries_exhausted(video, 1))

    def test_existing_failures_are_migrated_to_one_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "movie.mp4"
            video.write_bytes(b"video")
            stat = video.stat()
            state_dir = root / "state"
            state_dir.mkdir()
            (state_dir / "processed.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "files": {
                            str(video.resolve()): {
                                "size": stat.st_size,
                                "mtime_ns": stat.st_mtime_ns,
                                "status": "failed",
                                "updated_at": 0,
                                "error": "old failure",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )

            state = StateStore(state_dir)
            self.assertFalse(state.retries_exhausted(video, 1))
            state.mark_processing(video, stat.st_size, stat.st_mtime_ns)
            state.mark_failed(video, stat.st_size, stat.st_mtime_ns, "new failure")
            self.assertTrue(state.retries_exhausted(video, 1))


if __name__ == "__main__":
    unittest.main()
