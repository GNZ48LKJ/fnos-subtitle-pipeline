from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import Any


class LogBuffer(logging.Handler):
    def __init__(self, capacity: int = 600) -> None:
        super().__init__(level=logging.INFO)
        self.records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._buffer_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = self.format(record)
        except Exception:
            self.handleError(record)
            return
        with self._buffer_lock:
            self.records.append(
                {
                    "time": time.time(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": message,
                }
            )

    def entries(self, limit: int = 200) -> list[dict[str, Any]]:
        with self._buffer_lock:
            return list(self.records)[-limit:]
