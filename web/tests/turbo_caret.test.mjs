import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
import test from "node:test";
import { build } from "esbuild";

const { outputFiles: [module] } = await build({
  entryPoints: [fileURLToPath(new URL("../src/lib/proseEdit.tsx", import.meta.url))],
  absWorkingDir: fileURLToPath(new URL("..", import.meta.url)),
  bundle: true, write: false, format: "esm", define: { "process.env.NODE_ENV": '"production"' },
});
const { headingEdit, matchTurboProse, pdfCaretX, reconcileTurboCaret, turboCursorAt, turboDisplayDpi, turboProseDelta } =
  await import(`data:text/javascript;base64,${Buffer.from(module.contents).toString("base64")}`);

test("Turbo display DPI follows physical zoom and device pixel ratio", () => {
  const page = [595, 842];
  const atZoom = (zoom, dpr = 1) => turboDisplayDpi(page[0] * (96 / 72) * zoom, page, dpr);
  assert.equal(atZoom(1), 144);
  assert.equal(atZoom(1.2), 144);
  assert.equal(atZoom(2.2), 216);
  assert.equal(atZoom(4), 406);
  assert.equal(turboDisplayDpi(1_600, [300, 400], 1), 432);
  assert.equal(atZoom(1, 2), 216);
  assert.equal(turboDisplayDpi(3_200, [300, 400], 2), 576);
});

test("Turbo display DPI caps large rasters between buckets and falls back for invalid dimensions", () => {
  const page = [1_000, 2_000];
  const dpi = turboDisplayDpi(5_000, page, 2);
  assert.equal(dpi, 203);
  const pixels = page.map(bp => Math.ceil(bp * dpi / 72));
  assert.ok(pixels[0] * pixels[1] <= 16_000_000);
  assert.equal(turboDisplayDpi(2_000, [4_000, 8_000], 1), 144, "minimum DPI");
  for (const [width, size, dpr] of [[0, page, 1], [NaN, page, 1], [500, [0, 400], 1],
    [500, [300, NaN], 1], [500, page, 0], [500, page, NaN]]) {
    assert.equal(turboDisplayDpi(width, size, dpr), 144);
  }
});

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

test("band metrics place the insertion caret at the last glyph edge, including PDF-elided trailing space", () => {
  const tex = "A test input ";
  const line = { text: tex.trimEnd(), x0_bp: 40, x1_bp: 88, width_bp: 48,
    char_xs_bp: [40, 45, 48, 53, 57, 61, 65, 68, 71, 76, 81, 86, 88],
    char_rights_bp: [45, 48, 53, 57, 61, 65, 68, 71, 76, 81, 86, 89] };
  const matches = matchTurboProse(tex, [line]);
  const caret = reconcileTurboCaret(matches, turboCursorAt(tex, tex.length), tex).caret;
  assert.deepEqual(caret, { lineIdx: 0, charIdx: line.text.length });
  assert.equal(pdfCaretX(line, caret.charIdx), 89);
  assert.equal(pdfCaretX({ ...line, char_rights_bp: [46] }, 1), 46);
});

test("paragraph splitting follows file EOL and aligns both halves of a split word", () => {
  const source = "Écart changes.";
  for (const eol of ["\n", "\r\n"]) {
    const { tex, cursor } = turboProseDelta(source, turboCursorAt(source, 2), { type: "paragraph" }, eol);
    assert.equal(tex, "Éc" + eol.repeat(2) + "art changes.");
    const lines = [{ text: "Éc" }, { text: "art changes." }];
    assert.deepEqual(reconcileTurboCaret(matchTurboProse(tex, lines), cursor, tex).caret, { lineIdx: 1, charIdx: 0 });
  }
});

test("a split can follow a scoped command and its labels only at the end of its argument", () => {
  const body = "Research \\emph{results}";
  const tail = "} \\label{sec:results}";
  assert.equal(turboProseDelta(body, turboCursorAt(body, 4), { type: "paragraph" }, "\n", tail), undefined);
  const nearEnd = turboCursorAt(body, body.length - 1);
  assert.equal(turboProseDelta(body, nearEnd, { type: "paragraph" }), undefined);
  const { tex, cursor } = turboProseDelta(body, nearEnd, { type: "paragraph" }, "\n", tail);
  assert.equal(tex, body + tail + "\n\n");
  assert.equal(cursor.offset, tex.length);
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

test("a Facility phrase anchor replaces the outer heading when heading metadata is missing", () => {
  const prefix = "  % 🌊\n  ";
  const base = 17;
  const length = text => Array.from(text).length;
  for (const shortTitle of ["", "*[{Short]} title] "]) {
    const heading = `\\subsection${shortTitle}{Facility}`;
    const label = "\\label{sec:facility}";
    const tex = prefix + heading + label;
    const start = base + length(prefix);
    const phraseStart = start + heading.indexOf("Facility");
    const anchor = { tex_snippet: tex, edit_span: [base, base + length(tex)],
      phrase_tex: "Facility", phrase_span: [phraseStart, phraseStart + "Facility".length] };
    assert.deepEqual(headingEdit({ ...anchor, heading_level: 2 }, "h1"), {
      replacement: `\\section${shortTitle}{Facility}`, overrideSpan: [start, start + heading.length], overrideOriginal: heading,
    });
    assert.deepEqual(headingEdit(anchor, "body"), {
      replacement: "Facility", overrideSpan: [start, start + heading.length], overrideOriginal: heading,
    });
    assert.deepEqual(headingEdit({ ...anchor, phrase_span: [phraseStart, anchor.edit_span[1]] }, "body"),
      headingEdit(anchor, "body"));
    assert.equal(headingEdit(anchor, "h2"), undefined);
  }
  assert.equal(headingEdit({ heading_level: 2, phrase_tex: "Facility" }, "h1"), undefined);
});

test("promoting plain prose with an attached \\label keeps the label outside the heading braces", () => {
  const anchor = { phrase_tex: "Facility\\label{sec:facility}", tex_snippet: "Facility\\label{sec:facility}", heading_level: 0, edit_span: [0, 28] };
  assert.equal(headingEdit(anchor, "h2").replacement, "\\subsection{Facility}\\label{sec:facility}");
  assert.equal(headingEdit(anchor, "h1").replacement, "\\section{Facility}\\label{sec:facility}");
  assert.equal(headingEdit(anchor, "h3").replacement, "\\subsubsection{Facility}\\label{sec:facility}");
  assert.equal(headingEdit({ ...anchor, phrase_tex: "Facility  \\label{a}\\label{b}\n" }, "h2").replacement,
    "\\subsection{Facility}  \\label{a}\\label{b}\n");
});

test("H2 -> Body -> H2 round trip preserves the trailing label", () => {
  const heading = { command: "subsection", span: [0, 20], tex: "\\subsection{Facility}", body: "Facility" };
  const down = headingEdit({ heading, tex_snippet: "\\subsection{Facility}\\label{sec:facility}", heading_level: 2 }, "body");
  assert.equal(down.replacement, "Facility");
  assert.deepEqual([down.overrideSpan, down.overrideOriginal], [[0, 20], "\\subsection{Facility}"]);
  const up = headingEdit({ phrase_tex: "Facility\\label{sec:facility}", tex_snippet: "Facility\\label{sec:facility}", heading_level: 1 }, "h2");
  assert.equal(up, undefined, "headingEdit refuses when a preceding-level conflict is flagged via heading_level");
});
