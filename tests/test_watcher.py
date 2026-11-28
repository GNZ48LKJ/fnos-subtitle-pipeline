from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from subtitle_pipeline.config import Config
from subtitle_pipeline.watcher import FileScanner


class WatcherTests(unittest.TestCase):
    def test_output_dir_equal_to_watch_dir_does_not_hide_videos(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "movie.mp4"
            video.write_bytes(b"x" * 200)
            config = Config.from_env(
                {
                    "WATCH_DIR": str(root),
                    "OUTPUT_DIR": str(root),
                    "STATE_DIR": str(root / "state"),
                    "ASR_BASE_URL": "http://127.0.0.1:9/v1",
                    "LLM_BASE_URL": "http://127.0.0.1:9/v1",
                    "MIN_FILE_MB": "0.0001",
                }
            )
            scanner = FileScanner(config)
            candidates = scanner.collect(force=True)
            self.assertEqual(candidates, [video])


if __name__ == "__main__":
    unittest.main()
