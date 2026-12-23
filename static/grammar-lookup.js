import { isLookupText, matchGrammar, sentenceAround } from "./grammar-match.js";
import { escapeHtml } from "./markup.js";

const FIRST_RESULTS = 5;

function plainText(node) {
  for (const furigana of node.querySelectorAll("rt, rp")) furigana.remove();
  for (const lineBreak of node.querySelectorAll("br")) lineBreak.replaceWith("\n");
  return node.textContent;
}

function markableHost(node) {
  const element = node.nodeType === Node.ELEMENT_NODE ? node : node.parentElement;
  return element?.closest("[data-markable]") || null;
}

function readSelection() {
  const selection = document.getSelection();
  if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
  const range = selection.getRangeAt(0);
  const host = markableHost(range.commonAncestorContainer);
  if (!host) return null;
  const selected = plainText(range.cloneContents());
  const text = selected.trim();
  if (!isLookupText(text)) return null;
  const before = document.createRange();
  before.setStart(host, 0);
  before.setEnd(range.startContainer, range.startOffset);
  const start = plainText(before.cloneContents()).length;
  return {
    text,
    sentence: sentenceAround(plainText(host.cloneNode(true)), start, start + selected.length),
    translation: host.dataset.translation || null,
    source: host.dataset.source || null,
  };
}

export function setupGrammarLookup({ api, toast, closeIcon }) {
  const panel = document.createElement("aside");
  panel.className = "lookup";
  panel.hidden = true;
  panel.setAttribute("aria-label", "Grammar lookup");
  document.body.append(panel);

  let picked = null;
  let pressingPanel = false;
  let dictionary = null;
  let matches = [];
  let deckKeys = new Set();
  let showAll = false;

  const hide = () => {
    panel.hidden = true;
    panel.dataset.state = "";
    picked = null;
  };

  const head = (action) => `
    <div class="lookup-head">
      <span class="lookup-text ja">「${escapeHtml(picked.text)}」</span>
      ${action}
      <button class="icon-button" data-lookup-close title="Close" aria-label="Close">${closeIcon}</button>
    </div>`;

  const showBar = () => {
    panel.dataset.state = "bar";
    panel.innerHTML = head(`<button class="button primary small" data-lookup>Look up</button>`);
    panel.hidden = false;
  };

  const resultRow = (entry, index) => `
    <div class="vocab-item grammar-item">
      <div class="vocab-word"><span class="vocab-kanji ja grammar-pattern">${escapeHtml(entry.pattern)}</span></div>
      <div class="vocab-body">
        <p><strong>${escapeHtml(entry.meaning)}</strong></p>
        <p class="formation">${escapeHtml(entry.formation)}</p>
      </div>
      <div class="vocab-action">
        ${deckKeys.has(`grammar:${entry.pattern}`) ? `<span class="in-deck">✓ In deck</span>` : `<button class="button small" data-lookup-add="${index}">+ Deck</button>`}
      </div>
    </div>`;

  const showResults = () => {
    const shown = showAll ? matches : matches.slice(0, FIRST_RESULTS);
    panel.dataset.state = "results";
    panel.innerHTML = `
      ${head("")}
      <div class="lookup-body">
        ${shown.length ? `<div class="vocab-list">${shown.map(resultRow).join("")}</div>` : `<p class="muted">No grammar pattern in the app matches this.</p>`}
        ${matches.length > shown.length ? `<button class="link-button" data-lookup-more>Show all ${matches.length}</button>` : ""}
        <div class="lookup-inbox">
          <span class="muted small">${shown.length ? "Not here?" : "Save it and ask Claude to fill your grammar inbox later."}</span>
          <button class="button small ${shown.length ? "" : "primary"}" data-lookup-save>Save to inbox</button>
        </div>
      </div>`;
    panel.hidden = false;
  };

  const lookUp = async () => {
    const [entries, keys] = await Promise.all([dictionary || api("GET", "/api/grammar"), api("GET", "/api/cards/keys")]);
    dictionary = entries;
    deckKeys = new Set(keys);
    matches = matchGrammar(picked.text, entries);
    showAll = false;
    showResults();
    panel.querySelector("[data-lookup-add], [data-lookup-save]")?.focus();
  };

  document.addEventListener("pointerdown", (event) => {
    pressingPanel = panel.contains(event.target);
  }, true);

  document.addEventListener("selectionchange", () => {
    const found = readSelection();
    if (found) {
      picked = found;
      showBar();
      return;
    }
    // Tapping the panel clears the selection before the tap lands, so the panel must outlive it.
    if (pressingPanel || panel.dataset.state === "results") return;
    hide();
  });

  panel.addEventListener("keydown", (event) => {
    event.stopPropagation();
    if (event.key === "Escape") hide();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) hide();
  });
  window.addEventListener("hashchange", hide);

  const onClick = async (event) => {
    if (!picked) return;
    if (event.target.closest("[data-lookup-close]")) {
      hide();
      return;
    }
    if (event.target.closest("[data-lookup]")) {
      await lookUp();
      return;
    }
    if (event.target.closest("[data-lookup-more]")) {
      showAll = true;
      showResults();
      return;
    }
    const add = event.target.closest("[data-lookup-add]");
    if (add) {
      const entry = matches[Number(add.dataset.lookupAdd)];
      add.disabled = true;
      await api("POST", "/api/cards", { kind: "grammar", data: entry, source_question: picked.source });
      deckKeys.add(`grammar:${entry.pattern}`);
      toast(`Added ${entry.pattern} to your deck`);
      showResults();
      return;
    }
    if (event.target.closest("[data-lookup-save]")) {
      await api("POST", "/api/inbox", picked);
      toast(`Saved 「${picked.text}」 to your grammar inbox`);
      document.getSelection()?.removeAllRanges();
      hide();
    }
  };
  panel.addEventListener("click", (event) => onClick(event).catch((error) => toast(error.message)));
}
