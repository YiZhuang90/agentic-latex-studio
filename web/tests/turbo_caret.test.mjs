import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { build } from "esbuild";

const { outputFiles: [module] } = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/proseEdit.tsx", import.meta.url))],
  absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
  bundle: true, write: false, format: "esm", define: { "process.env.NODE_ENV": '"production"' },
});
const { matchTurboProse, reconcileTurboCaret, turboCursorAt, turboProseDelta } =
  await import(`data:text/javascript;base64,${Buffer.from(module.contents).toString("base64")}`);

test("insertion maps to the trailing glyph edge before punctuation and through Unicode", () => {
  const tex = "Écart, then stop.";
  const { tex: edited, cursor } = turboProseDelta(tex, turboCursorAt(tex, 5), { type: "insert", text: "spéed" });
  assert.equal(edited, "Écartspéed, then stop.");
  const mapped = reconcileTurboCaret(matchTurboProse(edited, [{ text: edited }]), cursor, edited);
  assert.deepEqual(mapped.caret, { lineIdx: 0, charIdx: 10 });
  assert.equal(mapped.cursor.offset, edited.indexOf(","));
});

test("a caret inside a TeX ligature maps forward to its trailing PDF edge", () => {
  const tex = "A fine detail";
  const cursor = turboCursorAt(tex, 3);
  const mapped = reconcileTurboCaret(matchTurboProse(tex, [{ text: "A ﬁne detail" }]), cursor, tex);
  assert.deepEqual(mapped.caret, { lineIdx: 0, charIdx: 3 });
  assert.equal(mapped.cursor.offset, 4);
});

test("word boundaries at line wraps retain both visible edges without snapping back a character", () => {
  const tex = "Sample speed continues";
  const matches = matchTurboProse(tex, [{ text: "Sample speed" }, { text: "continues" }]);
  assert.deepEqual(reconcileTurboCaret(matches, turboCursorAt(tex, 12), tex).caret, { lineIdx: 0, charIdx: 12 });
  assert.deepEqual(reconcileTurboCaret(matches, turboCursorAt(tex, 13), tex).caret, { lineIdx: 1, charIdx: 0 });
});
