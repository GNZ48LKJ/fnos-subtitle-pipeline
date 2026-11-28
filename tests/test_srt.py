from __future__ import annotations

import unittest

from subtitle_pipeline.srt import (
    Cue,
    build_srt,
    count_srt_cues,
    format_timestamp,
    parse_srt,
    wrap_subtitle,
)


class SrtTests(unittest.TestCase):
    def test_timestamp_roundtrip(self) -> None:
        self.assertEqual(format_timestamp(3723.456), "01:02:03,456")
        self.assertEqual(format_timestamp(-1), "00:00:00,000")
        cues = parse_srt(
            "1\n00:00:01,250 --> 00:00:03,500\nHello world\n\n"
            "2\n00:00:04.000 --> 00:00:05.100\n第二句\n"
        )
        self.assertEqual(len(cues), 2)
        self.assertAlmostEqual(cues[0].start, 1.25)
        self.assertAlmostEqual(cues[1].end, 5.1)

    def test_bilingual_translation_first(self) -> None:
        cues = [
            Cue(start=0, end=1.2, text="Hello world", translation="你好，世界"),
            Cue(start=1.3, end=2.2, text="Next line", translation="下一句"),
        ]
        text = build_srt(
            cues,
            bilingual=True,
            translation_first=True,
            wrap_source_chars=42,
            wrap_translation_chars=24,
        )
        self.assertEqual(count_srt_cues(text), 2)
        self.assertIn("你好，世界\nHello world", text)
        self.assertIn("下一句\nNext line", text)

    def test_cjk_wrap(self) -> None:
        wrapped = wrap_subtitle("这是一个用于测试字幕换行是否正常工作的句子。", 10)
        self.assertGreaterEqual(len(wrapped.splitlines()), 2)
        for line in wrapped.splitlines():
            self.assertLessEqual(len(line), 11)


if __name__ == "__main__":
    unittest.main()
