import assert from "node:assert/strict";
import test from "node:test";
import { searchPage } from "../src/lib/selection.ts";
import { getShortcut, shortcutGroups } from "../src/lib/shortcuts.ts";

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

test("PDF search yields precise rectangles across adjacent text-layer lines", () => {
  const words = [
    [10, 20, 40, 30, "Alpha"],
    [10, 40, 60, 50, "Beta"],
    [65, 40, 95, 50, "alpha"],
  ];
  assert.deepEqual(searchPage(words, "alpha"), [[[10, 20, 30, 10]], [[65, 40, 30, 10]]]);
  assert.deepEqual(searchPage(words, "ha be"), [[[28, 20, 12, 10], [10, 40, 25, 10]]]);
});
