const JAPANESE = /[぀-ヿ㐀-䶿一-鿿豈-﫿々〆ヶ]/;
const NOT_JAPANESE = /[^぀-ヿ㐀-䶿一-鿿豈-﫿々〆ヶ]+/;
const BRACKET = /[（(]([^（）()]*)[）)]/;
const KANA_OPTIONS = /^[぀-ヿ]+(?:[／/][぀-ヿ]+)*$/;
const TILDE = /^[〜～~]/;
const SENTENCE_END = /[。！？!?\n]/;
const SELECTION_MAX = 30;

function bracketVariants(pattern) {
  const match = pattern.match(BRACKET);
  if (!match) return { variants: [pattern], alternatives: [] };
  const before = pattern.slice(0, match.index);
  const after = pattern.slice(match.index + match[0].length);
  const inner = match[1].trim();
  const rest = bracketVariants(after);
  if (KANA_OPTIONS.test(inner)) {
    const choices = ["", ...inner.split(/[／/]/)];
    const variants = choices.flatMap((choice) => rest.variants.map((tail) => before + choice + tail));
    return { variants, alternatives: rest.alternatives };
  }
  const alternatives = TILDE.test(inner) ? [inner, ...rest.alternatives] : rest.alternatives;
  return { variants: rest.variants.map((tail) => `${before} ${tail}`), alternatives };
}

export function patternFragments(pattern) {
  const { variants, alternatives } = bracketVariants(String(pattern));
  const fragments = [...variants, ...alternatives]
    .flatMap((variant) => variant.split(NOT_JAPANESE))
    .filter(Boolean);
  return [...new Set(fragments)];
}

export function longestCommonRun(left, right) {
  let best = 0;
  let previous = new Array(right.length + 1).fill(0);
  for (let leftIndex = 1; leftIndex <= left.length; leftIndex += 1) {
    const current = new Array(right.length + 1).fill(0);
    for (let rightIndex = 1; rightIndex <= right.length; rightIndex += 1) {
      if (left[leftIndex - 1] !== right[rightIndex - 1]) continue;
      current[rightIndex] = previous[rightIndex - 1] + 1;
      best = Math.max(best, current[rightIndex]);
    }
    previous = current;
  }
  return best;
}

function fragmentScore(target, fragment) {
  if (fragment.length === 1) return target === fragment ? { run: 1, coverage: 1 } : null;
  const run = longestCommonRun(target, fragment);
  return run >= 2 ? { run, coverage: run / fragment.length } : null;
}

export function matchGrammar(selection, entries) {
  const target = String(selection).split(NOT_JAPANESE).join("");
  if (!target) return [];
  const scored = [];
  for (const entry of entries) {
    let best = null;
    for (const fragment of patternFragments(entry.pattern)) {
      const score = fragmentScore(target, fragment);
      if (score && (!best || score.run > best.run || (score.run === best.run && score.coverage > best.coverage))) best = score;
    }
    if (best) scored.push({ entry, ...best });
  }
  scored.sort((left, right) => right.run - left.run || right.coverage - left.coverage
    || left.entry.pattern.length - right.entry.pattern.length);
  return scored.map((item) => item.entry);
}

export function isLookupText(text) {
  return text.length >= 1 && text.length <= SELECTION_MAX && JAPANESE.test(text);
}

export function sentenceAround(text, start, end) {
  let from = start;
  while (from > 0 && !SENTENCE_END.test(text[from - 1])) from -= 1;
  let to = Math.max(end, from);
  while (to < text.length && !SENTENCE_END.test(text[to - 1] ?? "")) to += 1;
  return text.slice(from, to).trim();
}
