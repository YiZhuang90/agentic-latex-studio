"""Source spans and PDF geometry for double-click selections."""
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from server.annotations import Annotations
from server.synctex_engine import pdf_line_metric, resolve_paragraph_edit_anchor, semantic_pdf_field


def metric(text, x=40, y=45):
    return pdf_line_metric({"text": text, "bbox": (x, y, x + 8 * len(text), y + 13), "baseline_y": y + 10})


class SemanticFields(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name).resolve() / "main.tex"
        self.index = SimpleNamespace(
            by_page={1: []}, _get_bib_map=lambda: {},
            _get_label_map=lambda: {"sec:test": {"key": "sec:test", "number": "2.1", "category": "sec"}},
        )

    def field(self, source, lines, point, source_lines=(1, 1), *, live=False):
        self.source.write_bytes(source.encode("utf-8"))
        anchor = {"file": str(self.source), "line_start": source_lines[0], "line_end": source_lines[1], "editable": True}
        field = semantic_pdf_field(self.index, anchor, 1, *point, lines, live=live)
        if field and "phrase_span" in field:
            start, end = field["phrase_span"]
            self.assertEqual(source[start:end], field["phrase_tex"])
            left, right = field["phrase_byte_span"]
            self.assertEqual(source.encode()[left:right].decode(), field["phrase_tex"])
        return field

    def test_author_year_citation_wraps_across_rows(self):
        rows = [metric("See (Author"), metric("1929) for context.", y=59)]
        field = self.field("See (Author 1929) for context.", rows, (52, 67))
        self.assertEqual(field["selected_text"], "(Author 1929)")
        self.assertEqual(field["phrase_tex"], "(Author 1929)")
        self.assertEqual(field["rects_bp"], [[72, 45, 56, 13], [40, 59, 40, 13]])

    def test_numeric_citation_selects_command_and_optional_arguments(self):
        tex = r"See \citep[see][p. 2]{first,second} for context."
        field = self.field(tex, [metric("See [1, 2] for context.")], (100, 52))
        self.assertTrue(field["is_citation"])
        self.assertEqual(field["phrase_tex"], r"\citep[see][p. 2]{first,second}")
        self.assertEqual(field["selected_text"], "[1, 2]")

    def test_inline_formula_includes_all_glyphs_and_preserves_unicode_byte_offset(self):
        field = self.field(r"Écart $2.5\times10^3$, since then.", [metric("Écart 2.5 × 10³, since then.")], (96, 52))
        self.assertTrue(field["is_math"])
        self.assertEqual(field["phrase_tex"], r"$2.5\times10^3$")
        self.assertEqual(field["selected_text"], "2.5 × 10³")
        self.assertEqual(field["rects_bp"], [[88, 45, 72, 13]])

    def test_cross_reference_includes_the_prefix(self):
        field = self.field(r"See section~\ref{sec:test} for details.", [metric("See section 2.1 for details.")], (146, 52))
        self.assertTrue(field["is_cross_ref"])
        self.assertEqual(field["phrase_tex"], r"section~\ref{sec:test}")
        self.assertEqual(field["selected_text"], "section 2.1")

    def test_bare_equation_reference_keeps_parentheses(self):
        field = self.field(r"See \eqref{sec:test} for details.", [metric("See (2.1) for details.")], (84, 52))
        self.assertTrue(field["is_cross_ref"])
        self.assertEqual(field["phrase_tex"], r"\eqref{sec:test}")
        self.assertEqual(field["selected_text"], "(2.1)")

    def test_display_math_selects_every_row_and_no_adjacent_prose(self):
        for opening, closing in [(r"\begin{align}", r"\end{align}"), (r"\begin{gather*}", r"\end{gather*}"),
                                 (r"\begin{equation}", r"\end{equation}"), (r"\[", r"\]"), ("$$", "$$")]:
            with self.subTest(environment=opening):
                block = f"{opening}\nx = 1 \\\\\ny = 2\n{closing}"
                tex = f"Before the equations.\n{block}\nAfter the equations."
                rows = [metric("Before the equations."), metric("x = 1", 80, 72), metric("y = 2", 80, 91),
                        metric("After the equations.", y=121)]
                self.index.by_page[1] = [(1, str(self.source), 3, (80, 72, 40, 13), "x"),
                                         (1, str(self.source), 4, (80, 91, 40, 13), "x")]
                field = self.field(tex, rows, (102, 99), (4, 4))
                self.assertTrue(field["is_math"])
                self.assertEqual(field["phrase_tex"], block)
                self.assertEqual(field["selected_text"], "x = 1\ny = 2")
                self.assertEqual(field["rects_bp"], [[80, 72, 40, 13], [80, 91, 40, 13]])

    def test_no_field_on_adjacent_prose(self):
        self.assertIsNone(self.field(r"The value is $e=1$.", [metric("The value is e=1.")], (78, 51)))

    def test_paragraph_edit_scopes_preserve_structural_delimiters(self):
        cases = (
            (r"\caption [Short caption] {Long caption" + "\ncontinued}", "Long caption\ncontinued", "caption", "continued"),
            (r"\title{Printed title}", "Printed title", "title", "Printed title"),
            (r"\shorttitle{Running title}", "Running title", "title", "Running title"),
            (r"\section{A heading}", "A heading", "heading", "A heading"),
            (r"\subsection{Subheading}", "Subheading", "heading", "Subheading"),
            (r"\subsubsection*{Deeper heading}", "Deeper heading", "heading", "Deeper heading"),
            (r"\paragraph[Short]{Paragraph heading}", "Paragraph heading", "heading", "Paragraph heading"),
            (r"\author{Éloïse Example\aff{1}}", r"Éloïse Example\aff{1}", "metadata", "Éloïse Example"),
            (r"\affiliation{Institute of Flow}", "Institute of Flow", "metadata", "Institute of Flow"),
            (r"\affil[1]{Institute of Flow}", "Institute of Flow", "metadata", "Institute of Flow"),
            (r"\address{University Avenue}", "University Avenue", "metadata", "University Avenue"),
            (r"\corresp{Contact author\email{a@b.org}}", "a@b.org", "metadata", "a@b.org"),
            (r"\textcolor{red}{laminar to turbulent flow}", r"\textcolor{red}{laminar to turbulent flow}", "prose", "laminar to turbulent flow"),
            (r"\color{red}laminar flow", r"\color{red}laminar flow", "prose", "laminar flow"),
            (r"\hl{laminar flow}", r"\hl{laminar flow}", "prose", "laminar flow"),
            (r"\begin{tabular}{ll}\toprule First \& second & 42 \\ \bottomrule\end{tabular}", "42", "cell", "42"),
            (r"\begin{tabular*}{200pt}{ll}\hline First & 42 \\\end{tabular*}", "42", "cell", "42"),
            (r"\begin{array}{cc}a & 42 \\\end{array}", "42", "cell", "42"),
        )
        for source, expected, kind, word in cases:
            with self.subTest(source=source):
                self.source.write_bytes(source.encode())
                start = source.index(word) if word in source else source.index("continued")
                self.index.inverse = lambda *_args, **_kwargs: {
                    "file": str(self.source), "line_start": source.count("\n", 0, start) + 1,
                    "phrase_span": [start, start + len(word)],
                }
                self.index.by_source_line = {}
                snap = SimpleNamespace(index=self.index, page_sizes=[(300, 400)])
                result = resolve_paragraph_edit_anchor(snap, 1, 43, 52, word, self.source.parent, self.source,
                                                       live_lines=[metric(word)])
                self.assertTrue(result["direct_editable"], result)
                self.assertEqual((result["tex_snippet"], result["block_kind"]), (expected, kind))
                a, b = result["byte_span"]
                self.assertEqual(source.encode()[a:b].decode(), expected)

    def test_paragraph_click_returns_editable_display_formula(self):
        for opening, closing in [(r"\begin{align}", r"\end{align}"), (r"\begin{gather}", r"\end{gather}"),
                                 (r"\begin{equation}", r"\end{equation}"), (r"\[", r"\]")]:
            with self.subTest(environment=opening):
                formula = f"{opening}\nx=42\n{closing}"
                self.source.write_bytes(formula.encode())
                self.index.inverse = lambda *_args, **_kwargs: {"file": str(self.source), "line_start": 2}
                snap = SimpleNamespace(index=self.index, page_sizes=[(300, 400)])
                result = resolve_paragraph_edit_anchor(snap, 1, 46, 54, "x", self.source.parent, self.source,
                                                       live_lines=[metric("x = 42")])
                self.assertTrue(result["direct_editable"], result)
                self.assertEqual(result["tex_snippet"], formula)
                self.assertEqual(result["block_kind"], "math")
                self.assertEqual(result["math_inner"].strip(), "x=42")

    def test_annotation_keeps_precise_geometry_for_the_selected_build(self):
        store = Annotations(self.source.parent)
        rects = [[80, 72, 40, 13], [80, 91, 40, 13]]
        entries = store.apply("add", self.source, {
            "build_id": "original", "page": 1, "semantic_kind": "math", "selected_text": "x = 1\ny = 2", "rects_bp": rects,
        })
        self.assertEqual(store.project(entries, SimpleNamespace(build_id="original"))[0]["rects_bp"], rects)
        moved = dict(page=2, rects_bp=[[120, 95, 44, 14]])
        after = store.project(entries, SimpleNamespace(build_id="new", forward=lambda *_: moved))[0]
        self.assertEqual((after["page"], after["rects_bp"]), (2, moved["rects_bp"]))

    @unittest.skipUnless(shutil.which("pdflatex"), "Requires pdflatex")
    def test_compiled_pdf_lookup_resolves_source_and_complete_fields(self):
        import pymupdf
        from server.mcp_server import Studio

        self.source.write_text(r"""\documentclass{article}
\usepackage{amsmath,natbib}
\begin{document}
The inline value is $2.5\times 10^3$ and is discussed by \citet{author}.
Further results are in equation~\eqref{eq:align}.
\begin{align}
  x &= 712 \label{eq:align}\\
  y &= 823
\end{align}
\begin{thebibliography}{1}
\bibitem[Author(1929)]{author} A. Author. Example. 1929.
\end{thebibliography}
\end{document}
""", encoding="utf-8")
        studio = Studio(self.source.parent / "studio")
        self.addCleanup(studio.close)
        built = studio.build(self.source, use_fmt=False, origin="app")
        if built["status"] != "ok":
            logs = [log.read_text(errors="replace")[-4000:] for log in self.source.parent.rglob("*.log")]
            self.fail(f"{built}\n{logs}")
        snapshot = studio.snapshot_for(self.source, "normal")
        with pymupdf.open(stream=snapshot.pdf, filetype="pdf") as pdf:
            for fragment, raw, kind in [("2.5", r"$2.5\times 10^3$", "math"), ("1929", r"\citet{author}", "cite"),
                                        ("equation", r"equation~\eqref{eq:align}", "ref"), ("823", r"\begin{align}", "math")]:
                with self.subTest(fragment=fragment):
                    box = pdf[0].search_for(fragment)[0]
                    _, result = studio.synctex(snapshot.build_id, "inverse", page=1, x_bp=(box.x0 + box.x1) / 2,
                                               y_bp=(box.y0 + box.y1) / 2, selected_text=fragment,
                                               tex_path=str(self.source), semantic_field=True)
                    self.assertEqual(result.get("semantic_kind"), kind, result)
                    self.assertTrue(result["phrase_tex"].startswith(raw), result)
                    self.assertTrue(result["direct_editable"], result)
                    if fragment == "823":
                        self.assertIn("712", result["selected_text"])
                        self.assertGreaterEqual(len(result["rects_bp"]), 2)
