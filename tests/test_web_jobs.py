from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from subtitle_pipeline.web_jobs import JobManager


class JobHistoryTests(unittest.TestCase):
    def test_finished_history_expires_after_seven_days(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            now = time.time()
            payload = [
                {
                    "id": "old-success",
                    "path": "/videos/old.mp4",
                    "filename": "old.mp4",
                    "size": 1,
                    "status": "success",
                    "stage": "done",
                    "created_at": now - 8 * 86400,
                    "finished_at": now - 8 * 86400,
                },
                {
                    "id": "new-success",
                    "path": "/videos/new.mp4",
                    "filename": "new.mp4",
                    "size": 1,
                    "status": "success",
                    "stage": "done",
                    "created_at": now - 86400,
                    "finished_at": now - 86400,
                },
                {
                    "id": "old-failed",
                    "path": "/videos/failed.mp4",
                    "filename": "failed.mp4",
                    "size": 1,
                    "status": "failed",
                    "stage": "failed",
                    "created_at": now - 30 * 86400,
                    "finished_at": now - 30 * 86400,
                },
                {
                    "id": "new-failed",
                    "path": "/videos/new-failed.mp4",
                    "filename": "new-failed.mp4",
                    "size": 1,
                    "status": "failed",
                    "stage": "failed",
                    "created_at": now - 3600,
                    "finished_at": now - 3600,
                },
            ]
            (state_dir / "web-jobs.json").write_text(
                json.dumps(payload),
                encoding="utf-8",
            )

            manager = JobManager(state_dir)
            ids = {job["id"] for job in manager.list(10)}
            self.assertNotIn("old-success", ids)
            self.assertNotIn("old-failed", ids)
            self.assertIn("new-success", ids)
            self.assertIn("new-failed", ids)

            saved = json.loads((state_dir / "web-jobs.json").read_text(encoding="utf-8"))
            self.assertEqual(
                {job["id"] for job in saved},
                {"new-success", "new-failed"},
            )


if __name__ == "__main__":
    unittest.main()
