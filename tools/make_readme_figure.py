"""Render assets/readme-figure.png: the Today page in light mode and a test review in dark mode, as two manga panels.

The app runs on a throwaway database with demo data and only the public question bank; it never reads
content/official/ or the real database, so nothing private can end up in the image.
"""

from __future__ import annotations

import random
import struct
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))

from n2.bank import QuestionBank  # noqa: E402
from n2.server import AppServer  # noqa: E402
from n2.store import Store  # noqa: E402

TARGET = APP_DIR / "assets" / "readme-figure.png"
CHROME_CANDIDATES = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
]
DEMO_DAYS = 4
WRONG_SECTIONS = ("kanji_reading", "grammar_form", "sentence_order")
DEMO_RATINGS = (3, 3, 1, 4, 3, 2)
LIGHT = "--blink-settings=preferredColorScheme=1"
DARK = "--force-dark-mode"
WINDOW_WIDTH = 1000
CAPTURE_SCALE = 2
FIGURE_SCALE = 1.5
FIGURE_WIDTH = 880


class DemoClock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def find_chrome() -> Path | None:
    return next((path for path in CHROME_CANDIDATES if path.is_file()), None)


def answer_like_a_learner(store: Store, test_id: int) -> dict[str, int]:
    """Right answers everywhere except the first question of each section in WRONG_SECTIONS."""
    answers, missed = {}, set()
    for item in store.get_test(test_id)["questions"]:
        source = store.bank.by_id[item["question_id"]]
        right = item["choices"].index(source["choices"][source["answer"]])
        if item["section"] in WRONG_SECTIONS and item["section"] not in missed:
            missed.add(item["section"])
            answers[str(item["position"])] = (right + 1) % len(item["choices"])
            continue
        answers[str(item["position"])] = right
    return answers


def seed_demo_state(store: Store, clock: DemoClock) -> int:
    """A few days of use ending yesterday: one test a day, vocabulary added and reviewed. Returns the last test's id."""
    end = clock.now
    clock.now = end - timedelta(days=DEMO_DAYS)
    last_test = None
    for day in range(DEMO_DAYS):
        last_test = store.create_test(20)["id"]
        store.submit_test(last_test, answer_like_a_learner(store, last_test), seconds=900 + 60 * day)
        if day == 1:
            for item in store.get_test(last_test)["questions"]:
                for entry in store.bank.by_id[item["question_id"]].get("vocab", []):
                    store.add_card("vocab", entry, item["question_id"])
        if day >= 2:
            for index, card in enumerate(store.study_queue()["cards"][:len(DEMO_RATINGS)]):
                store.review_card(card["id"], DEMO_RATINGS[index])
        clock.now += timedelta(days=1)
    clock.now = end
    return last_test


def chrome_run(chrome: Path, url: str, *flags: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as profile:
        return subprocess.run(
            [str(chrome), "--headless", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={profile}",
             "--virtual-time-budget=5000", *flags, url],
            capture_output=True, text=True, encoding="utf-8", timeout=120, check=True,
        )


def capture(chrome: Path, url: str, marker: str, output: Path, height: int, scheme: str) -> Path:
    """Screenshot one page, after checking that the app has rendered it (so a blank page never becomes the figure)."""
    dom = chrome_run(chrome, url, scheme, "--dump-dom").stdout
    if marker not in dom:
        raise RuntimeError(f"{url} did not render {marker!r}")
    chrome_run(chrome, url, scheme, f"--window-size={WINDOW_WIDTH},{height}", f"--force-device-scale-factor={CAPTURE_SCALE}",
               f"--screenshot={output}")
    return output


def png_size(path: Path) -> tuple[int, int]:
    return struct.unpack(">II", path.read_bytes()[16:24])


def compose(chrome: Path, light: Path, dark: Path, output: Path) -> Path:
    """Lay the two screenshots out as overlapping panels on screentone paper and screenshot that page."""
    panel_width = 560
    light_height = round(panel_width * png_size(light)[1] / png_size(light)[0])
    dark_height = round(panel_width * png_size(dark)[1] / png_size(dark)[0])
    dark_top = 150
    height = max(28 + light_height, dark_top + dark_height) + 40
    page = output.with_suffix(".html")
    page.write_text(f"""<!DOCTYPE html>
<html><head><style>
  html, body {{ margin: 0; }}
  body {{
    width: {FIGURE_WIDTH}px; height: {height}px; position: relative; overflow: hidden;
    background-color: #f4efe3;
    background-image: radial-gradient(rgba(20, 20, 20, 0.13) 1px, transparent 1.5px),
                      radial-gradient(rgba(20, 20, 20, 0.13) 1px, transparent 1.5px);
    background-size: 8px 8px; background-position: 0 0, 4px 4px;
  }}
  img {{ position: absolute; width: {panel_width}px; border: 3px solid #141414; box-shadow: 7px 7px 0 #141414; }}
  .light {{ left: 28px; top: 28px; }}
  .dark {{ right: 34px; top: {dark_top}px; }}
</style></head>
<body><img class="light" src="{light.name}" alt=""><img class="dark" src="{dark.name}" alt=""></body></html>
""", encoding="utf-8")
    chrome_run(chrome, page.as_uri(), f"--window-size={FIGURE_WIDTH},{height}", f"--force-device-scale-factor={FIGURE_SCALE}",
               f"--screenshot={output}")
    return output


def demo_store(workdir: Path, clock: DemoClock) -> Store:
    """A fresh database over the public question bank only."""
    bank = QuestionBank.load(APP_DIR / "content" / "questions")
    return Store(workdir / "demo.sqlite3", bank, clock=clock, rng=random.Random(3))


def render(chrome: Path, target: Path) -> Path:
    with tempfile.TemporaryDirectory() as directory:
        workdir = Path(directory)
        empty_official = workdir / "official"
        empty_official.mkdir()
        clock = DemoClock(datetime.now(timezone.utc))
        store = demo_store(workdir, clock)
        server = AppServer(("127.0.0.1", 0), store, official_dir=empty_official)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            last_test = seed_demo_state(store, clock)
            base = f"http://127.0.0.1:{server.server_address[1]}"
            light = capture(chrome, base + "/#/", "hero card", workdir / "light.png", 760, LIGHT)
            dark = capture(chrome, f"{base}/#/review/{last_test}", "review-summary", workdir / "dark.png", 900, DARK)
            figure = compose(chrome, light, dark, workdir / "figure.png")
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(figure.read_bytes())
        finally:
            server.shutdown()
            server.server_close()
            store.close()
    return target


def main() -> int:
    chrome = find_chrome()
    if chrome is None:
        print("needs Chrome or Edge", file=sys.stderr)
        return 1
    target = render(chrome, TARGET)
    width, height = png_size(target)
    print(f"wrote {target} ({width}x{height}, {target.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
