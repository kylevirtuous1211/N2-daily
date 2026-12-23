"""End-to-end: real HTTP server + real SQLite + shipped question bank, driven over HTTP.

Only the clock is controllable, so we can travel through days of study.
"""

import json
import random
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from n2.bank import QuestionBank, strip_markup
from n2.server import AppServer
from n2.store import TEST_PLANS, Store

APP_DIR = Path(__file__).resolve().parent.parent
QUESTIONS_DIR = APP_DIR / "content" / "questions"


class Clock:
    def __init__(self):
        self.now = datetime(2026, 3, 2, 1, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class AppHarness:
    def __init__(self, official_dir: Path | None = None):
        self.directory = tempfile.TemporaryDirectory()
        self.clock = Clock()
        self.bank = QuestionBank.load(QUESTIONS_DIR, official_dir / "questions" if official_dir else None)
        self.store = Store(Path(self.directory.name) / "test.sqlite3", self.bank, clock=self.clock, rng=random.Random(7))
        server_options = {"official_dir": official_dir} if official_dir else {}
        self.server = AppServer(("127.0.0.1", 0), self.store, **server_options)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.store.close()
        self.directory.cleanup()

    def request(self, method, path, body=None, expect=200):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(request) as response:
                status, payload = response.status, response.read()
        except urllib.error.HTTPError as error:
            with error:
                status, payload = error.code, error.read()
        if status != expect:
            raise AssertionError(f"{method} {path} -> {status}: {payload[:300]!r}")
        return json.loads(payload) if path.startswith("/api/") else payload


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.app = AppHarness()

    def tearDown(self):
        self.app.close()

    def take_test(self, size=20, pick=lambda question: 0):
        test = self.app.request("POST", "/api/tests", {"size": size})
        answers = {str(question["position"]): pick(question) for question in test["questions"]}
        return test, self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": answers, "seconds": 600})

    def test_serves_app_and_health(self):
        self.assertEqual(self.app.request("GET", "/api/health")["app"], "n2-daily")
        html = self.app.request("GET", "/")
        self.assertIn(b"<title>N2 Daily</title>", html)
        self.assertIn(b"renderJa", self.app.request("GET", "/markup.js"))
        self.app.request("GET", "/api/nope", expect=404)
        self.app.request("POST", "/api/tests", {"size": 7}, expect=400)
        self.app.request("GET", "/../serve.py")  # path traversal falls back to index.html

    def test_daily_test_follows_plan_and_hides_answers_until_submitted(self):
        test = self.app.request("POST", "/api/tests", {"size": 20})
        self.assertEqual(len(test["questions"]), 20)
        sections = [question["section"] for question in test["questions"]]
        for section, quota in TEST_PLANS[20].items():
            self.assertEqual(sections.count(section), quota, section)
        for question in test["questions"]:
            for hidden in ("answer", "explanation", "choice_notes", "vocab", "translation"):
                self.assertNotIn(hidden, question)
        summary = self.app.request("GET", "/api/summary")
        self.assertEqual(summary["unfinished_test"]["id"], test["id"])

    def test_review_maps_shuffled_choices_back_to_the_bank(self):
        test, review = self.take_test(pick=lambda question: question["position"] % 4)
        self.assertTrue(review["submitted"])
        score = 0
        for item in review["questions"]:
            source = self.app.bank.by_id[item["question_id"]]
            correct_text = source["choices"][source["answer"]]
            self.assertEqual(item["choices"][item["answer"]], correct_text)
            self.assertEqual(item["choice_notes"][item["answer"]], source["choice_notes"][source["answer"]])
            self.assertEqual(item["correct"], item["chosen"] == item["answer"])
            self.assertTrue(item["vocab"])
            self.assertTrue(item["explanation"])
            if item["section"] == "sentence_order":
                built = "".join(strip_markup(item["choices"][index]) for index in item["correct_order"])
                self.assertIn(built.replace(" ", ""), strip_markup(item["full_sentence"]).replace(" ", ""))
            score += item["correct"]
        self.assertEqual(review["score"], score)
        self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {}}, expect=400)

    def test_unanswered_questions_count_as_wrong(self):
        test = self.app.request("POST", "/api/tests", {"size": 10})
        review = self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {}, "seconds": 5})
        self.assertEqual(review["score"], 0)
        self.assertTrue(all(item["chosen"] is None for item in review["questions"]))

    def test_next_tests_prefer_unseen_and_only_rarely_bring_back_mistakes(self):
        # The user's case: a 10-question test mostly wrong, then another 10-question test a few days later.
        first, first_review = self.take_test(size=10, pick=lambda question: None)  # everything wrong
        first_ids = {item["question_id"] for item in first_review["questions"]}

        self.app.clock.advance(days=3)
        second, _ = self.take_test(size=10, pick=lambda question: 0)
        self.assertFalse(first_ids & {item["question_id"] for item in second["questions"]},
                         "mistakes must not come back before the 7-day retest window")

        self.app.clock.advance(days=5)
        third = self.app.request("POST", "/api/tests", {"size": 10})
        retested = first_ids & {item["question_id"] for item in third["questions"]}
        self.assertEqual(len(retested), 1, "after a week, exactly one old mistake per 10 questions comes back")

        twenty = self.app.request("POST", "/api/tests", {"size": 20})
        self.assertLessEqual(len(first_ids & {item["question_id"] for item in twenty["questions"]}), 2)

    def test_every_section_shows_all_questions_once_then_repeats_oldest_first(self):
        sections = {section: {question["id"] for question in questions}
                    for section, questions in self.app.bank.by_section.items() if questions}
        shown = {section: [] for section in sections}
        while any(len(shown[section]) < len(pool) + TEST_PLANS[30].get(section, 0) for section, pool in sections.items()
                  if TEST_PLANS[30].get(section)):
            test, _ = self.take_test(size=30)
            for item in test["questions"]:
                shown[item["section"]].append(item["question_id"])
            self.app.clock.advance(hours=1)  # stays inside the 7-day retest window, so no retests interfere

        for section, pool in sections.items():
            if not TEST_PLANS[30].get(section):
                continue
            first_round, after = shown[section][:len(pool)], shown[section][len(pool):]
            self.assertEqual(len(set(first_round)), len(pool), f"{section}: every question once before any repeat")
            # The first repeats come from the questions shown longest ago.
            oldest = set(first_round[:len(after) + TEST_PLANS[30][section]])
            self.assertTrue(set(after[:TEST_PLANS[30][section]]) <= oldest, f"{section}: repeats start with the oldest")

    def test_streak_counts_consecutive_days(self):
        self.take_test(size=10)
        self.assertEqual(self.app.request("GET", "/api/summary")["streak"], 1)
        self.app.clock.advance(days=1)
        self.assertEqual(self.app.request("GET", "/api/summary")["streak"], 1, "streak survives until the day ends")
        self.take_test(size=10)
        self.assertEqual(self.app.request("GET", "/api/summary")["streak"], 2)
        self.app.clock.advance(days=2)
        self.assertEqual(self.app.request("GET", "/api/summary")["streak"], 0)

    def test_deck_and_spaced_repetition_flow(self):
        _, review = self.take_test(size=10)
        vocab = review["questions"][0]["vocab"][0]
        grammar_entry = next(entry for item in review["questions"] for entry in item["grammar"])

        card = self.app.request("POST", "/api/cards", {"kind": "vocab", "data": vocab, "source_question": "x"})
        again = self.app.request("POST", "/api/cards", {"kind": "vocab", "data": vocab, "source_question": "x"})
        self.assertEqual(card["id"], again["id"], "adding the same word twice is idempotent")
        self.app.request("POST", "/api/cards", {"kind": "grammar", "data": grammar_entry})
        self.app.request("POST", "/api/cards", {"kind": "vocab", "data": {"word": "x"}}, expect=400)
        self.assertIn(f"vocab:{vocab['word']}:{vocab['reading']}", self.app.request("GET", "/api/cards/keys"))

        queue = self.app.request("GET", "/api/study")
        self.assertEqual({entry["state"] for entry in queue["cards"]}, {"new"})
        self.assertEqual(len(queue["cards"]), 2)
        self.assertEqual(set(queue["cards"][0]["intervals"]), {"1", "2", "3", "4"})

        learning = self.app.request("POST", f"/api/cards/{card['id']}/review", {"rating": 3})
        self.assertEqual(learning["state"], "learning")
        self.app.clock.advance(minutes=11)
        due_ids = [entry["id"] for entry in self.app.request("GET", "/api/study")["cards"]]
        self.assertIn(card["id"], due_ids)

        graduated = self.app.request("POST", f"/api/cards/{card['id']}/review", {"rating": 3})
        self.assertEqual(graduated["state"], "review")
        self.assertNotIn(card["id"], [entry["id"] for entry in self.app.request("GET", "/api/study")["cards"]])

        self.app.clock.now = datetime.fromisoformat(graduated["due"]) + timedelta(days=2)
        summary = self.app.request("GET", "/api/summary")
        self.assertEqual(summary["due_now"], 1)
        listed = next(entry for entry in self.app.request("GET", "/api/cards") if entry["id"] == card["id"])
        self.assertLess(listed["retrievability"], 0.9, "overdue card should be below target recall")

        self.app.request("POST", f"/api/cards/{card['id']}/review", {"rating": 9}, expect=400)
        self.app.request("DELETE", f"/api/cards/{card['id']}")
        self.app.request("DELETE", f"/api/cards/{card['id']}", expect=404)

    def test_review_queue_puts_most_forgotten_first(self):
        _, review = self.take_test(size=10)
        entries = [entry for item in review["questions"] for entry in item["vocab"]][:3]
        ids = [self.app.request("POST", "/api/cards", {"kind": "vocab", "data": entry})["id"] for entry in entries]
        # Card 0: Easy (long interval). Cards 1 and 2: learned via Good/Good (short interval).
        self.app.request("POST", f"/api/cards/{ids[0]}/review", {"rating": 4})
        for card_id in ids[1:]:
            self.app.request("POST", f"/api/cards/{card_id}/review", {"rating": 3})
        self.app.clock.advance(minutes=15)
        for card_id in ids[1:]:
            self.app.request("POST", f"/api/cards/{card_id}/review", {"rating": 3})
        self.app.clock.advance(days=60)
        queue = [entry for entry in self.app.request("GET", "/api/study")["cards"] if entry["state"] == "review"]
        recalls = [entry["retrievability"] for entry in queue]
        self.assertEqual(recalls, sorted(recalls))
        self.assertEqual(queue[-1]["id"], ids[0], "the strongest memory comes last")

    def test_new_card_daily_limit(self):
        self.app.request("PATCH", "/api/settings", {"new_cards_per_day": 2})
        _, review = self.take_test(size=10)
        entries = [entry for item in review["questions"] for entry in item["vocab"]][:4]
        for entry in entries:
            self.app.request("POST", "/api/cards", {"kind": "vocab", "data": entry})
        queue = self.app.request("GET", "/api/study")["cards"]
        self.assertEqual(len(queue), 2)
        for entry in queue:
            self.app.request("POST", f"/api/cards/{entry['id']}/review", {"rating": 4})
        self.assertEqual(self.app.request("GET", "/api/study")["cards"], [])
        self.app.clock.advance(days=1)
        self.assertEqual(len(self.app.request("GET", "/api/study")["cards"]), 2)
        self.app.request("PATCH", "/api/settings", {"desired_retention": 2}, expect=400)

    def bank_words_by_topic(self) -> dict[str, list[dict]]:
        topics = self.app.store.topics
        by_topic: dict[str, list[dict]] = {}
        for question in self.app.bank.questions:
            for entry in question["vocab"]:
                topic = topics.words[f"{entry['word']}:{entry['reading']}"]
                if all(other["word"] != entry["word"] or other["reading"] != entry["reading"]
                       for other in by_topic.get(topic, [])):
                    by_topic.setdefault(topic, []).append(entry)
        return by_topic

    def test_deck_groups_related_words_ten_at_a_time_in_romaji_order(self):
        by_topic = self.bank_words_by_topic()
        school = by_topic["school"][:12]
        food = by_topic["food"][:3]
        for entry in school + food:
            self.app.request("POST", "/api/cards", {"kind": "vocab", "data": entry})
        self.app.request("POST", "/api/cards", {"kind": "grammar", "data": {"pattern": "〜ことができる", "meaning": "can"}})

        cards = self.app.request("GET", "/api/cards")
        school_cards = sorted((card for card in cards if card["topic"]["id"] == "school"), key=lambda card: card["group"]["order"])
        self.assertEqual(len(school_cards), 12)
        self.assertEqual(school_cards[0]["topic"], {"id": "school", "ja": "学校・勉強", "en": "School & study"})
        self.assertEqual([card["group"]["part"] for card in school_cards], [1] * 10 + [2] * 2)
        self.assertEqual({card["group"]["parts"] for card in school_cards}, {2})
        ordered = sorted(school_cards, key=lambda card: (card["group"]["part"], card["sort_key"]))
        self.assertEqual([card["sort_key"] for card in ordered], sorted(card["sort_key"] for card in school_cards),
                         "groups split the topic in romaji order")
        self.assertTrue(all(key.isascii() and key for key in (card["sort_key"] for card in school_cards)))
        self.assertEqual({card["group"]["parts"] for card in cards if card["topic"]["id"] == "food"}, {1})
        self.assertEqual([card["topic"]["id"] for card in cards if card["kind"] == "grammar"], ["grammar"])

    def test_new_cards_are_introduced_one_topic_at_a_time(self):
        by_topic = self.bank_words_by_topic()
        # Added interleaved: school, food, school, food, ...; the topic started first is learned first.
        interleaved = [entry for pair in zip(by_topic["school"][:4], by_topic["food"][:4]) for entry in pair]
        for entry in interleaved:
            self.app.request("POST", "/api/cards", {"kind": "vocab", "data": entry})
            self.app.clock.advance(seconds=1)
        queue = self.app.request("GET", "/api/study")["cards"]
        self.assertEqual([card["topic"]["id"] for card in queue], ["school"] * 4 + ["food"] * 4)
        school_keys = [card["sort_key"] for card in queue[:4]]
        self.assertEqual(school_keys, sorted(school_keys))

    def test_discard_unfinished_test(self):
        test = self.app.request("POST", "/api/tests", {"size": 10})
        self.app.request("DELETE", f"/api/tests/{test['id']}")
        self.app.request("GET", f"/api/tests/{test['id']}", expect=404)
        self.assertIsNone(self.app.request("GET", "/api/summary")["unfinished_test"])

    def test_grammar_dictionary_lists_every_bank_pattern_once_plus_own_cards(self):
        patterns = [entry["pattern"] for entry in self.app.request("GET", "/api/grammar")]
        bank_patterns = {entry["pattern"] for question in self.app.bank.questions for entry in question["grammar"]}
        self.assertEqual(len(patterns), len(set(patterns)))
        self.assertEqual(set(patterns), bank_patterns)

        own = {**FILLED_GRAMMAR, "pattern": "〜ずにはいられない (own card)"}
        self.app.request("POST", "/api/cards", {"kind": "grammar", "data": own})
        self.assertIn(own, self.app.request("GET", "/api/grammar"))

    def test_grammar_inbox_keeps_one_item_per_piece_and_sentence(self):
        item = self.app.request("POST", "/api/inbox", INBOX_ITEM)
        again = self.app.request("POST", "/api/inbox", INBOX_ITEM)
        self.assertEqual(item["id"], again["id"])
        self.assertEqual({key: item[key] for key in INBOX_ITEM}, INBOX_ITEM)
        other = self.app.request("POST", "/api/inbox", {"text": "いられない", "sentence": "笑わずにはいられない。"})
        self.assertIsNone(other["translation"])
        self.assertEqual([entry["id"] for entry in self.app.request("GET", "/api/inbox")], [item["id"], other["id"]])

        for bad in ({**INBOX_ITEM, "text": "泣く"}, {**INBOX_ITEM, "text": ""}, {**INBOX_ITEM, "text": "あ" * 31},
                    {**INBOX_ITEM, "translation": 3}):
            self.app.request("POST", "/api/inbox", bad, expect=400)
        self.app.request("DELETE", f"/api/inbox/{other['id']}")
        self.app.request("DELETE", f"/api/inbox/{other['id']}", expect=404)
        self.assertEqual(len(self.app.request("GET", "/api/inbox")), 1)

    def test_inbox_tool_fills_items_into_cards_while_the_app_runs(self):
        item = self.app.request("POST", "/api/inbox", INBOX_ITEM)
        exported = self.run_inbox_tool("export")
        self.assertEqual(exported.returncode, 0, exported.stderr)
        self.assertEqual([entry["text"] for entry in json.loads(exported.stdout)], [INBOX_ITEM["text"]])

        broken = [{"id": item["id"], **FILLED_GRAMMAR}, {"id": item["id"] + 1, **FILLED_GRAMMAR}]
        rejected = self.run_inbox_tool("import", broken)
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("nothing imported", rejected.stderr)
        self.assertEqual(len(self.app.request("GET", "/api/inbox")), 1, "one bad entry writes nothing")
        self.assertEqual(self.app.request("GET", "/api/cards/keys"), [])
        broken_furigana = [{"id": item["id"], **FILLED_GRAMMAR, "example": "笑{わら}わず{にはいられなかった。"}]
        self.assertEqual(self.run_inbox_tool("import", broken_furigana).returncode, 1)

        imported = self.run_inbox_tool("import", [{"id": item["id"], **FILLED_GRAMMAR}])
        self.assertEqual(imported.returncode, 0, imported.stderr)
        self.assertEqual(self.app.request("GET", "/api/inbox"), [])
        study = self.app.request("GET", "/api/study")["cards"]
        self.assertEqual([(card["kind"], card["data"]["pattern"]) for card in study], [("grammar", FILLED_GRAMMAR["pattern"])])
        self.assertEqual(study[0]["source_question"], INBOX_ITEM["source"])

        again = self.app.request("POST", "/api/inbox", {**INBOX_ITEM, "text": "いられなかった"})
        repeated = self.run_inbox_tool("import", [{"id": again["id"], **FILLED_GRAMMAR}])
        self.assertIn("already in the deck", repeated.stdout)
        self.assertEqual(self.app.request("GET", "/api/inbox"), [])

    def test_inbox_tool_reads_a_bom_and_reports_malformed_files(self):
        item = self.app.request("POST", "/api/inbox", INBOX_ITEM)
        entry = {"id": item["id"], **FILLED_GRAMMAR}
        filled_path = Path(self.app.directory.name) / "filled.json"
        valid = json.dumps([entry], ensure_ascii=False)
        malformed = {
            "invalid JSON": b"[{",
            "not UTF-8": valid.encode("cp932", errors="replace"),
            "list id": json.dumps([{**entry, "id": [item["id"]]}]).encode(),
            "boolean id": json.dumps([{**entry, "id": True}]).encode(),
            "missing file": None,
        }
        for name, content in malformed.items():
            with self.subTest(name):
                filled_path.unlink(missing_ok=True)
                if content is not None:
                    filled_path.write_bytes(content)
                rejected = self.run_inbox_tool("import", filled_path)
                self.assertEqual(rejected.returncode, 1)
                self.assertTrue(rejected.stderr.startswith("nothing imported: "), rejected.stderr)
                self.assertNotIn("Traceback", rejected.stderr)
                self.assertEqual(len(self.app.request("GET", "/api/inbox")), 1)

        filled_path.write_text(valid, encoding="utf-8-sig")
        imported = self.run_inbox_tool("import", filled_path)
        self.assertEqual(imported.returncode, 0, imported.stderr)
        self.assertEqual(self.app.request("GET", "/api/cards/keys"), [f"grammar:{FILLED_GRAMMAR['pattern']}"])

    def run_inbox_tool(self, command, filled=None):
        arguments = [sys.executable, str(APP_DIR / "tools" / "grammar_inbox.py"), command]
        if isinstance(filled, Path):
            arguments.append(str(filled))
        elif filled is not None:
            filled_path = Path(self.app.directory.name) / "filled.json"
            filled_path.write_text(json.dumps(filled, ensure_ascii=False), encoding="utf-8")
            arguments.append(str(filled_path))
        arguments += ["--db", str(Path(self.app.directory.name) / "test.sqlite3")]
        return subprocess.run(arguments, capture_output=True, text=True, encoding="utf-8", timeout=120)


INBOX_ITEM = {"text": "ずにはいられな", "sentence": "その話を聞いて、笑わずにはいられなかった。",
              "translation": "Hearing that story, I couldn't help laughing.", "source": "gf-ex-001"}
FILLED_GRAMMAR = {
    "pattern": "〜ずにはいられない",
    "meaning": "can't help doing, can't stop oneself from doing",
    "formation": "Verb ない-form without ない + ずにはいられない (する → せずにはいられない)",
    "example": "その話{はなし}を聞{き}いて、笑{わら}わずにはいられなかった。",
    "example_translation": "Hearing that story, I couldn't help laughing.",
}


if __name__ == "__main__":
    unittest.main()


FIXTURE_OFFICIAL = Path(__file__).resolve().parent / "fixtures" / "official"


class OfficialTestFlowTest(unittest.TestCase):
    """Official practice tests: fixed order, no shuffling, hidden listening choices, audio with Range."""

    def setUp(self):
        self.app = AppHarness(official_dir=FIXTURE_OFFICIAL)

    def tearDown(self):
        self.app.close()

    def fetch(self, path, headers=None):
        request = urllib.request.Request(self.app.base + path, headers=headers or {})
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as error:
            with error:
                return error.code, dict(error.headers), error.read()

    def test_catalog_lists_parts_with_time_limits(self):
        catalog = {(entry["set"], entry["part"]): entry for entry in self.app.request("GET", "/api/official")}
        self.assertEqual(catalog[("fx", "language")]["count"], 2)
        self.assertEqual(catalog[("fx", "language")]["minutes"], 105)
        self.assertEqual(catalog[("fx", "listening")]["minutes"], 50)
        self.assertEqual(self.app.request("GET", "/api/summary")["official"], self.app.request("GET", "/api/official"))

    def test_language_test_keeps_booklet_order_and_choice_order(self):
        test = self.app.request("POST", "/api/tests", {"official_set": "fx", "official_part": "language"})
        self.assertEqual(test["kind"], "official")
        self.assertEqual(test["minutes"], 105)
        self.assertEqual([item["question_id"] for item in test["questions"]], ["fx-001", "fx-002"])
        self.assertEqual(test["questions"][0]["choices"], self.app.bank.by_id["fx-001"]["choices"])
        self.assertEqual(test["questions"][1]["passage_image"], "crops/fx-passage.png")
        review = self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {"0": 0, "1": 2}})
        self.assertEqual(review["score"], 1)
        catalog = {(entry["set"], entry["part"]): entry for entry in self.app.request("GET", "/api/official")}
        self.assertEqual(catalog[("fx", "language")]["attempts"][0]["score"], 1)
        self.app.request("POST", "/api/tests", {"official_set": "fx", "official_part": "nope"}, expect=400)

    def test_listening_hides_spoken_choices_until_submitted(self):
        test = self.app.request("POST", "/api/tests", {"official_set": "fx", "official_part": "listening"})
        item = test["questions"][0]
        self.assertEqual(item["choices"], ["1", "2", "3"])
        self.assertTrue(item["choices_hidden"])
        self.assertNotIn("script", item)
        self.assertEqual(item["audio"]["file"], "raw/fx/fx.mp3")
        self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {"0": 3}}, expect=400)
        review = self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {"0": 0}})
        item = review["questions"][0]
        self.assertTrue(item["correct"])
        self.assertEqual(item["choices"][0], "はい、どうぞ。")
        self.assertIn("座{すわ}って", item["script"])
        self.assertTrue(item["script_translation"])

    def test_daily_tests_never_use_official_questions(self):
        for _ in range(3):
            test = self.app.request("POST", "/api/tests", {"size": 30})
            self.assertFalse([item for item in test["questions"] if item["question_id"].startswith("fx-")])
            self.app.request("POST", f"/api/tests/{test['id']}/submit", {"answers": {}})
        self.assertEqual(self.app.request("GET", "/api/summary")["bank_size"], len(self.app.bank.questions))

    def test_unfinished_official_test_does_not_replace_daily_resume(self):
        official = self.app.request("POST", "/api/tests", {"official_set": "fx", "official_part": "language"})
        self.assertIsNone(self.app.request("GET", "/api/summary")["unfinished_test"])
        catalog = {(entry["set"], entry["part"]): entry for entry in self.app.request("GET", "/api/official")}
        self.assertEqual(catalog[("fx", "language")]["unfinished"], official["id"])

    def test_assets_support_range_requests_and_stay_inside_allowed_folders(self):
        status, headers, body = self.fetch("/official/crops/fx-passage.png")
        self.assertEqual((status, headers["Content-Type"]), (200, "image/png"))
        self.assertTrue(body.startswith(b"\x89PNG"))

        size = (FIXTURE_OFFICIAL / "raw" / "fx" / "fx.mp3").stat().st_size
        status, headers, body = self.fetch("/official/raw/fx/fx.mp3", {"Range": "bytes=0-99"})
        self.assertEqual((status, headers["Content-Range"], len(body)), (206, f"bytes 0-99/{size}", 100))
        status, headers, body = self.fetch("/official/raw/fx/fx.mp3", {"Range": "bytes=-50"})
        self.assertEqual((status, len(body)), (206, 50))
        status, headers, body = self.fetch("/official/raw/fx/fx.mp3", {"Range": f"bytes={size}-"})
        self.assertEqual(status, 416)
        status, headers, body = self.fetch("/official/raw/fx/fx.mp3")
        self.assertEqual((status, headers["Accept-Ranges"], len(body)), (200, "bytes", size))

        for path in ("/official/questions/fixture.json", "/official/../../serve.py", "/official/raw/../questions/fixture.json"):
            self.assertEqual(self.fetch(path)[0], 404, path)


class OfficialBankLoadingTest(unittest.TestCase):
    def test_broken_official_bank_disables_official_tests_but_not_the_app(self):
        with tempfile.TemporaryDirectory() as directory:
            questions = Path(directory) / "questions"
            questions.mkdir()
            items = json.loads((FIXTURE_OFFICIAL / "questions" / "fixture.json").read_text(encoding="utf-8"))
            listening = next(item for item in items if item["section"] == "listening_response")
            del listening["audio"]
            items = [item for item in items if "passage_image" not in item]  # assets are not copied here
            (questions / "broken.json").write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")
            bank = QuestionBank.load(QUESTIONS_DIR, questions)
        self.assertEqual(bank.official, [])
        self.assertIn("listening question needs audio", bank.warnings[0])
        self.assertTrue(bank.questions)


class MigrationTest(unittest.TestCase):
    def test_database_from_first_version_is_upgraded(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "old.sqlite3"
            connection = sqlite3.connect(path)
            connection.executescript("""
                CREATE TABLE tests (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, local_date TEXT NOT NULL,
                                    size INTEGER NOT NULL, submitted_at TEXT, score INTEGER, seconds REAL);
                INSERT INTO tests(created_at, local_date, size) VALUES ('2026-10-27T06:46:51+00:00', '2026-10-27', 10);
            """)
            connection.close()
            store = Store(path, QuestionBank.load(QUESTIONS_DIR))
            try:
                tests = store.list_tests()
                self.assertEqual((tests[0]["kind"], tests[0]["label"]), ("daily", "Mini test · 10 questions"))
                Store(path, store.bank).close()  # migrating twice is a no-op
            finally:
                store.close()


class ServerErrorLoggingTest(unittest.TestCase):
    def test_client_disconnects_are_not_logged_but_real_errors_are(self):
        import contextlib
        import io
        app = AppHarness()
        try:
            for error, expect_log in ((ConnectionResetError(10054, "reset"), False), (ValueError("bug"), True)):
                captured = io.StringIO()
                with contextlib.redirect_stderr(captured):
                    try:
                        raise error
                    except Exception:
                        app.server.handle_error(None, ("127.0.0.1", 1))
                self.assertEqual(bool(captured.getvalue()), expect_log, type(error).__name__)
        finally:
            app.close()


CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
]
CHROME = next((path for path in CHROME_CANDIDATES if path.is_file()), None)


@unittest.skipIf(CHROME is None, "needs Chrome or Edge for a real-browser check")
class ThemeTest(unittest.TestCase):
    """The page served by the real server picks its theme from the OS setting in a real (headless) browser."""

    def setUp(self):
        self.app = AppHarness()
        self.addCleanup(self.app.close)

    def rendered_html_tag(self, *flags):
        import re
        import subprocess
        with tempfile.TemporaryDirectory() as profile:
            result = subprocess.run(
                [str(CHROME), "--headless", "--disable-gpu", f"--user-data-dir={profile}", *flags, "--dump-dom", self.app.base + "/"],
                capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
            )
        return re.search(r"<html[^>]*>", result.stdout)[0]

    def test_follows_the_system_color_scheme_by_default(self):
        self.assertIn('data-theme="light"', self.rendered_html_tag("--blink-settings=preferredColorScheme=1"))
        dark = self.rendered_html_tag("--force-dark-mode")
        self.assertIn('data-theme="dark"', dark)
        self.assertIn('data-theme-choice="system"', dark)
