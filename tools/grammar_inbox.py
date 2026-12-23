"""Fill the grammar inbox: pieces of sentences you highlighted in the app that matched no known grammar pattern.

Usage:
  python tools/grammar_inbox.py export [--db PATH]
  python tools/grammar_inbox.py import FILE [--db PATH]

export prints the waiting items as JSON: id, text, sentence, translation and source (a question id or empty).
import reads a JSON list with one entry per inbox item:
  {"id": 3, "pattern": "...", "meaning": "...", "formation": "...", "example": "...", "example_translation": "..."}
and turns each into a grammar card, then removes those items from the inbox.
Every entry is checked first, with the same rules as grammar entries in the question bank; one bad entry writes nothing.
It is safe to run while the app is open.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

from n2.bank import QuestionBank  # noqa: E402
from n2.store import DEFAULT_DB, BadRequest, Store  # noqa: E402
from n2.topics import TOPICS_FILE, Topics  # noqa: E402

OFFICIAL_DIR = APP_DIR / "content" / "official"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("export", "import"))
    parser.add_argument("file", nargs="?", type=Path, help="filled entries to import")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    args = parser.parse_args(argv)
    if args.command == "import" and args.file is None:
        parser.error("import needs a FILE")
    if not args.db.is_file():
        print(f"no database at {args.db}", file=sys.stderr)
        return 1

    bank = QuestionBank.load(APP_DIR / "content" / "questions", OFFICIAL_DIR / "questions")
    store = Store(args.db, bank, topics=Topics.load(TOPICS_FILE, OFFICIAL_DIR / "topics.json"))
    try:
        if args.command == "export":
            print(json.dumps(store.list_inbox(), ensure_ascii=False, indent=2))
            return 0
        try:
            # Windows PowerShell 5 writes UTF-8 with a BOM.
            result = store.fill_inbox(json.loads(args.file.read_text(encoding="utf-8-sig")))
        except (BadRequest, ValueError, OSError) as error:
            print(f"nothing imported: {error}", file=sys.stderr)
            return 1
    finally:
        store.close()
    count = len(result["added"])
    print(f"added {count} grammar card{'' if count == 1 else 's'}: {', '.join(result['added']) or '-'}")
    if result["already_in_deck"]:
        print(f"already in the deck, removed from the inbox: {', '.join(result['already_in_deck'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
