"""The README figure: demo data from the public bank only, rendered by a real headless Chrome."""

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from tools.make_readme_figure import (DEMO_DAYS, FIGURE_SCALE, FIGURE_WIDTH, WRONG_SECTIONS, DemoClock, demo_store,
                                      find_chrome, png_size, render, seed_demo_state)


class DemoStateTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.clock = DemoClock(datetime.now(timezone.utc))
        self.store = demo_store(Path(self.directory.name), self.clock)
        self.addCleanup(self.store.close)
        self.last_test = seed_demo_state(self.store, self.clock)

    def test_never_holds_official_questions(self):
        self.assertEqual(self.store.bank.official, [])
        self.assertEqual(self.store.official_catalog(), [])
        tested = {item["question_id"] for test in self.store.list_tests() for item in self.store.get_test(test["id"])["questions"]}
        self.assertTrue(tested)
        self.assertTrue(all(question_id in {question["id"] for question in self.store.bank.questions} for question_id in tested))

    def test_looks_like_a_few_days_of_real_use(self):
        summary = self.store.summary()
        self.assertEqual(summary["streak"], DEMO_DAYS)
        last = self.store.get_test(self.last_test)
        self.assertEqual(last["size"] - last["score"], len(WRONG_SECTIONS))
        self.assertGreater(summary["deck_size"], 0)
        states = {card["state"] for card in self.store.list_cards()}
        self.assertIn("new", states)
        self.assertTrue(states - {"new"}, "some cards should have been reviewed")


@unittest.skipIf(find_chrome() is None, "needs Chrome or Edge for a real-browser render")
class RenderTest(unittest.TestCase):
    def test_writes_a_png_of_the_figure_width(self):
        with tempfile.TemporaryDirectory() as directory:
            target = render(find_chrome(), Path(directory) / "figure.png")
            width, height = png_size(target)
        self.assertEqual(width, round(FIGURE_WIDTH * FIGURE_SCALE))
        self.assertGreater(height, width // 2)


if __name__ == "__main__":
    unittest.main()
