import assert from "node:assert/strict";
import test from "node:test";
import { mergeAnnotationLineRects, searchPage } from "../src/lib/selection.ts";
import { getShortcut, headingConflict, headingLevels, shortcutGroups } from "../src/lib/shortcuts.ts";

test("every advertised shortcut resolves with Ctrl and Cmd", () => {
  for (const mod of ["ctrlKey", "metaKey"]) {
    for (const [, rows] of shortcutGroups) {
      for (const [action, , chords] of rows) {
        for (const chord of chords) {
          const key = chord.at(-1).replace("−", "-");
          assert.equal(getShortcut({ [mod]: true, key, shiftKey: chord.includes("Shift"), altKey: chord.includes("Alt") }), action);
        }
      }
    }
  }
});

test("modified chords distinguish academic actions from native copy and ignore IME", () => {
  assert.equal(getShortcut({ ctrlKey: true, key: "c" }), "copy");
  assert.equal(getShortcut({ ctrlKey: true, key: "C", shiftKey: true }), "citation");
  assert.equal(getShortcut({ metaKey: true, key: "+", shiftKey: true }), "zoomIn");
  assert.equal(getShortcut({ ctrlKey: true, key: "u", isComposing: true }), undefined);
  assert.equal(getShortcut({ ctrlKey: true, key: "u", defaultPrevented: true }), undefined);
  assert.equal(getShortcut({ ctrlKey: true, key: "u", altKey: true }), undefined);
  assert.equal(getShortcut({ ctrlKey: true, key: "0", altKey: true }), "body");
  assert.equal(getShortcut({ key: "u" }), undefined);
});

test("heading shortcuts use the same hierarchy guardrails as the dropdown", () => {
  const blockedBy = [2, 3, 4, 4];
  for (const [preceding, firstBlocked] of blockedBy.entries()) {
    for (const [depth, level] of headingLevels.entries()) {
      const action = getShortcut({ ctrlKey: true, altKey: true, key: String(depth) });
      assert.equal(action, level);
      const conflict = headingConflict(action, preceding);
      assert.equal(Boolean(conflict), depth >= firstBlocked);
      if (conflict) assert.ok(conflict.includes(preceding === 0 ? "H1" : "H2"));
    }
  }
  assert.equal(headingConflict("h3"), undefined, "supports older backends without hierarchy metadata");
});

test("PDF search yields precise rectangles across adjacent text-layer lines", () => {
  const words = [
    [10, 20, 40, 30, "Alpha"],
    [10, 40, 60, 50, "Beta"],
    [65, 40, 95, 50, "alpha"],
  ];
  assert.deepEqual(searchPage(words, "alpha"), [[[10, 20, 30, 10]], [[65, 40, 30, 10]]]);
  assert.deepEqual(searchPage(words, "ha be"), [[[28, 20, 12, 10], [10, 40, 25, 10]]]);
});

test("annotation bands join word gaps across each line and omit margin numbers", () => {
  const rects = [[77, 84, 25, 11], [12, 58, 10, 10], [62, 61, 25, 10], [40, 59, 17, 12], [40, 83, 22, 12]];
  const marginNumbers = new Set([[12, 58, 22, 68, "21"]]);
  assert.deepEqual(mergeAnnotationLineRects(rects, marginNumbers), [[40, 59, 47, 12], [40, 83, 62, 12]]);
});
