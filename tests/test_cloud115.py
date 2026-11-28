from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from subtitle_pipeline.cloud115 import Cloud115Manager
from subtitle_pipeline.config import Config


class Cloud115Tests(unittest.TestCase):
    def test_browse_and_copy_mounted_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cloud = root / "cloud115"
            watch = root / "watch"
            cloud.mkdir()
            watch.mkdir()
            (cloud / "movie.mp4").write_bytes(b"x" * 200)
            (cloud / "series").mkdir()
            config = Config.from_env(
                {
                    "WATCH_DIR": str(watch),
                    "OUTPUT_DIR": str(watch),
                    "STATE_DIR": str(root / "state"),
                    "CLOUD115_ROOT": str(cloud),
                    "ASR_BASE_URL": "http://127.0.0.1:9/v1",
                    "LLM_BASE_URL": "http://127.0.0.1:9/v1",
                    "MIN_FILE_MB": "0.0001",
                }
            )
            manager = Cloud115Manager(config)
            listing = manager.list_dir("")
            self.assertTrue(any(entry["name"] == "movie.mp4" for entry in listing["entries"]))
            self.assertIsNone(listing["parent"])
            sub = manager.list_dir("series")
            self.assertEqual(sub["parent"], "")
            manager.start()
            jobs = manager.enqueue(["movie.mp4"], watch)
            self.assertEqual(len(jobs), 1)
            deadline = time.time() + 10
            while time.time() < deadline:
                status = manager.status()[0]["status"]
                if status in {"success", "failed"}:
                    break
                time.sleep(0.1)
            self.assertEqual(manager.status()[0]["status"], "success")
            self.assertTrue((watch / "movie.mp4").exists())


if __name__ == "__main__":
    unittest.main()
