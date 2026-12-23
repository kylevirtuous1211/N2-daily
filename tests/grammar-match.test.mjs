import assert from "node:assert/strict";
import { test } from "node:test";

import { isLookupText, longestCommonRun, matchGrammar, patternFragments, sentenceAround } from "../static/grammar-match.js";

const entry = (pattern) => ({ pattern });
const patterns = (entries) => entries.map((item) => item.pattern);

test("a pattern splits into the Japanese pieces between its 〜 marks", () => {
  assert.deepEqual(patternFragments("〜べきだ"), ["べきだ"]);
  assert.deepEqual(patternFragments("必ずしも〜ない"), ["必ずしも", "ない"]);
  assert.deepEqual(patternFragments("〜からすると／〜からすれば"), ["からすると", "からすれば"]);
  assert.deepEqual(patternFragments("〜くて / 〜で (joining adjectives)"), ["くて", "で"]);
});

test("kana in brackets is optional, a 〜 alternative is its own piece, labels are dropped", () => {
  assert.deepEqual(patternFragments("〜ず（に）"), ["ず", "ずに"]);
  assert.deepEqual(patternFragments("〜(よ)うとする"), ["うとする", "ようとする"]);
  assert.deepEqual(patternFragments("〜かけ（の／だ）／〜かける"), ["かけ", "かける", "かけの", "かけだ"]);
  assert.deepEqual(patternFragments("〜ことになる（〜ことにならない）"), ["ことになる", "ことにならない"]);
  assert.deepEqual(patternFragments("〜そうだ（伝聞）"), ["そうだ"]);
  assert.deepEqual(patternFragments("〜ため（に） (reason)"), ["ため", "ために"]);
  assert.deepEqual(patternFragments("Noun + で (cause)"), ["で"]);
});

test("longest common run counts the longest shared stretch of characters", () => {
  assert.equal(longestCommonRun("ことになった", "ことになる"), 4);
  assert.equal(longestCommonRun("べき", "べきだ"), 2);
  assert.equal(longestCommonRun("あいう", "えお"), 0);
});

test("a conjugated selection finds its dictionary-form pattern first", () => {
  const bank = ["〜ことだ", "〜ことにする", "〜ことになる", "〜べきだ"].map(entry);
  assert.deepEqual(patterns(matchGrammar("ことになった", bank)), ["〜ことになる", "〜ことにする", "〜ことだ"]);
  assert.deepEqual(patterns(matchGrammar("守るべきだった", bank)), ["〜べきだ"]);
});

test("a fuller match beats a pattern that is only partly covered", () => {
  const bank = ["〜ばかりか", "〜ばかり", "〜ばかりに"].map(entry);
  assert.deepEqual(patterns(matchGrammar("ばかりに", bank)), ["〜ばかりに", "〜ばかり", "〜ばかりか"]);
});

test("one-character patterns need an exact selection, others share at least two characters", () => {
  const bank = ["〜と (quotation)", "〜て (reason)", "〜とたん（に）"].map(entry);
  assert.deepEqual(patterns(matchGrammar("と", bank)), ["〜と (quotation)"]);
  assert.deepEqual(patterns(matchGrammar("とた", bank)), ["〜とたん（に）"]);
  assert.deepEqual(patterns(matchGrammar("言うと", bank)), []);
  assert.deepEqual(matchGrammar("、。", bank), []);
});

test("only short Japanese selections can be looked up", () => {
  assert.equal(isLookupText("ずにはいられない"), true);
  assert.equal(isLookupText("the"), false);
  assert.equal(isLookupText(""), false);
  assert.equal(isLookupText("あ".repeat(31)), false);
});

test("the sentence around a selection ends at 。！？ or a line break", () => {
  const passage = "雨が降った。それでも、彼は出かけずにはいられなかった。\n次の日は晴れた！";
  const start = passage.indexOf("ずには");
  assert.equal(sentenceAround(passage, start, start + 3), "それでも、彼は出かけずにはいられなかった。");
  assert.equal(sentenceAround(passage, 0, 2), "雨が降った。");
  const last = passage.indexOf("晴れ");
  assert.equal(sentenceAround(passage, last, last + 2), "次の日は晴れた！");
  assert.equal(sentenceAround("終わりのない文", 1, 3), "終わりのない文");
});
