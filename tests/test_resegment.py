from __future__ import annotations

import json
import unittest

from subtitle_pipeline.resegment import Resegmenter
from subtitle_pipeline.srt import Cue


class ResegmentTests(unittest.TestCase):
    def test_long_cue_is_split_and_timed(self) -> None:
        class Client:
            def chat(self, messages, **kwargs):
                return json.dumps(
                    {"0": ["第一行", "第二行"]},
                    ensure_ascii=False,
                )

        resegmenter = Resegmenter(
            Client(),
            model="test",
            max_chars=10,
            correct_source=False,
            batch_chars=1000,
        )
        cues = [Cue(start=10.0, end=14.0, text="这是一句非常长的原始字幕")]
        result = resegmenter.resegment(cues)
        self.assertEqual([cue.text for cue in result], ["第一行", "第二行"])
        self.assertAlmostEqual(result[0].start, 10.0)
        self.assertAlmostEqual(result[-1].end, 14.0)
        self.assertGreater(result[1].start, result[0].start)


if __name__ == "__main__":
    unittest.main()
