import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { build } from "esbuild";

const { outputFiles: [module] } = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/proseEdit.tsx", import.meta.url))],
  absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
  bundle: true, write: false, format: "esm", define: { "process.env.NODE_ENV": '"production"' },
});
const { headingEdit, matchTurboProse, reconcileTurboCaret, turboCursorAt, turboProseDelta } =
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

test("partial matching keeps prose beside opaque macros and ignores mismatched lines", () => {
  const tex = "Earlier copy. \\custom{turbulent} A turbulent flow persists.";
  const lines = [{ text: "content from the previous line" }, { text: "∗ A turbulent flow persists." }];
  const matches = matchTurboProse(tex, lines, "", true, true, true);
  const edge = matches.find(match => match.caret.lineIdx === 1 && match.caret.charIdx === 13);
  assert.equal(edge.cursor.offset, tex.lastIndexOf("turbulent") + "turbulent".length);
  assert.equal(turboProseDelta(tex, edge.cursor, { type: "insert", text: "!" }).tex,
    "Earlier copy. \\custom{turbulent} A turbulent! flow persists.");
  assert.equal(matches.some(match => match.caret.lineIdx === 0), false);
});

test("a unique visible word can anchor a click in a partial paragraph", () => {
  const tex = "Earlier text continues. A turbulent flow persists.";
  const matches = matchTurboProse(tex, [{ text: "A turbulent flow" }], "", true, true, true);
  const edge = matches.find(match => match.caret.charIdx === 11);
  assert.equal(edge.cursor.offset, tex.indexOf("turbulent") + "turbulent".length);
  assert.equal(matchTurboProse("turbulent turbulent", [{ text: "turbulent" }], "", true, true, true).length, 0);
});

test("heading controls promote prose and preserve attached labels, nested text and optional titles", () => {
  const label = "\\label{sec:lifetimes}";
  const heading = "\\subsection[Short]{Measured \\emph{lifetimes}}";
  const source = `Intro\n${heading}${label}\n`;
  const span = [6, 6 + heading.length];
  for (const [level, expected] of [["h1", "\\section[Short]{Measured \\emph{lifetimes}}"],
    ["h3", "\\subsubsection[Short]{Measured \\emph{lifetimes}}"], ["body", "Measured \\emph{lifetimes}"]]) {
    const edit = headingEdit({ heading: { command: "subsection", span, tex: heading,
      body: "Measured \\emph{lifetimes}" } }, level);
    assert.equal(edit.overrideOriginal, heading);
    assert.equal(source.slice(0, edit.overrideSpan[0]) + edit.replacement + source.slice(edit.overrideSpan[1]),
      `Intro\n${expected}${label}\n`);
  }
  assert.deepEqual(headingEdit({ phrase_tex: " Lifetimes " }, "h2"), { replacement: " \\subsection{Lifetimes} " });
  assert.equal(headingEdit({ phrase_tex: "Lifetimes" }, "body"), undefined);
});
