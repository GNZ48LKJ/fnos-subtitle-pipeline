from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from subtitle_pipeline.config import Config
from subtitle_pipeline.web_jobs import JobManager
from subtitle_pipeline.web_worker import Worker


class WorkerStatusTests(unittest.TestCase):
    def test_scan_backlog_is_included_in_queue_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = Config.from_env(
                {
                    "WATCH_DIR": str(root / "in"),
                    "OUTPUT_DIR": str(root / "out"),
                    "STATE_DIR": str(root / "state"),
                    "ASR_BASE_URL": "http://127.0.0.1:9/v1",
                    "LLM_BASE_URL": "http://127.0.0.1:9/v1",
                }
            )
            config.state_dir.mkdir(parents=True)
            worker = Worker(config, JobManager(config.state_dir))
            with worker.lock:
                worker._scan_pending = 3

            status = worker.status()
            self.assertEqual(status["scan_pending"], 3)
            self.assertEqual(status["queue_size"], 3)
            self.assertEqual(status["counts"]["queued"], 3)


if __name__ == "__main__":
    unittest.main()
