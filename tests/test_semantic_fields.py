"""Source spans and PDF geometry for double-click selections."""
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import unicodedata

from server.annotations import Annotations
from server.synctex_engine import (
    SyncIndex, _detect_math_expression, _extract_pdf_lines_fast, _MATH_ONLY_ENVS, extract_math_macros,
    pdf_line_metric, resolve_paragraph_edit_anchor, semantic_pdf_field,
)
from server.turbo_bridge import normalize_text_lines


def metric(text, x=40, y=45):
    return pdf_line_metric({"text": text, "bbox": (x, y, x + 8 * len(text), y + 13), "baseline_y": y + 10})


def live_metric(text, x=40, y=45, *, tall="", spaces=None, alternate_text=None):
    glyphs = []
    start_x = x
    for i, char in enumerate(text):
        width = (spaces or {}).get(i, 3 if char.isspace() else 4 if char.isdecimal() else 5)
        top, bottom = (y - 7, y + 15) if char in tall else (y, y + 11)
        glyphs.append(dict(c=ord(char), x0=x, y0=top, x1=x + width, y1=bottom))
        x += width
    return normalize_text_lines([dict(text=alternate_text or text, chars=glyphs, x0=start_x, x1=x,
                                      y0=min(g["y0"] for g in glyphs), y1=max(g["y1"] for g in glyphs),
                                      baseline_y=y + 8)])[0]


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
        for x in (40, 200):
            rows = [metric("See (Author", x=x), metric("1929) for context.", y=59)]
            for point in ((x + 60, 52), (52, 67)):
                field = self.field("See (Author 1929) for context.", rows, point)
                self.assertEqual(field["selected_text"], "(Author 1929)")
                self.assertEqual(field["phrase_tex"], "(Author 1929)")
                self.assertEqual(field["rects_bp"], [[x + 32, 45, 56, 13], [40, 59, 40, 13]])

    def test_document_math_macros_include_arity_and_optional_default(self):
        preamble = r"""
\documentclass{article}
% \newcommand{\skipped}{x}
\newcommand{\Rey}{\mathit{Re}}
\providecommand{\Rey}{\mathrm{wrong}}
\newcommand*{\pd}[2]{\frac{\partial #1}{\partial #2}}
\providecommand{\avg}[2][\{x\}]{\langle #2\rangle_{#1}}
\renewcommand{\avg}[2][{a]b}]{\overline{#2}_{#1}}
\DeclareMathOperator*{\argmax}{arg\,max}
\def\taud{\tau_d}
\def\grad#1{\nabla#1}
\def\ratio#1/#2{\frac{#1}{#2}}
\begin{document}
\newcommand{\local}{y}
"""
        macros = extract_math_macros(preamble)
        self.assertEqual(macros, {
            r"\Rey": {"body": r"\mathit{Re}", "args": 0},
            r"\pd": {"body": r"\frac{\partial #1}{\partial #2}", "args": 2},
            r"\avg": {"body": r"\overline{#2}_{#1}", "args": 2, "optional_default": "{a]b}"},
            r"\argmax": {"body": r"\operatorname*{arg\,max}", "args": 0},
            r"\taud": {"body": r"\tau_d", "args": 0},
            r"\grad": {"body": r"\nabla#1", "args": 1},
            r"\ratio": {"body": r"\frac{#1}{#2}", "args": 2, "delimited": True},
        })
        field = _detect_math_expression(r"$\pd{u}{t}+\Rey$", macros)
        self.assertEqual(field["math_macros"], macros)
        self.assertEqual(field["math_inner"], r"\pd{u}{t}+\Rey")

    def test_plain_article_has_no_seeded_math_macros(self):
        source = r"\documentclass{article}\begin{document}$x^2$\end{document}"
        self.assertEqual(extract_math_macros(source, source_path=self.source), {})
        self.assertEqual(_detect_math_expression("$x^2$")["math_macros"], {})

    def test_document_class_contributes_only_referenced_local_macros(self):
        (self.source.parent / "journal.cls").write_text(
            r"\newcommand{\Rey}{\mathit{Re}}\newcommand{\Imag}{\mathrm{Im}}", encoding="utf-8",
        )
        source = r"\documentclass{journal}\begin{document}$\Rey$\end{document}"
        self.assertEqual(extract_math_macros(source, source_path=self.source),
                         {r"\Rey": {"body": r"\mathit{Re}", "args": 0}})

    def test_display_math_metadata_preserves_aligned_rows_and_extracts_outer_metadata(self):
        row_source = "x&=1\\label{eq:x}\\\\\ny&=2\\notag % comment\n"
        for env in sorted(_MATH_ONLY_ENVS):
            with self.subTest(env=env):
                single = env in {"equation", "equation*"}
                body = " x=1 \\tag*{A{1}} \\label {eq:x} " if single else row_source
                open_delim, close_delim = rf"\begin{{{env}}}", rf"\end{{{env}}}"
                field = _detect_math_expression(open_delim + body + close_delim)
                self.assertEqual(field["math_delim"], [open_delim, close_delim])
                self.assertEqual(field["math_env"], env)
                self.assertEqual(field["math_numbered"], not env.endswith("*"))
                self.assertEqual(field["math_label"], "eq:x" if single else None)
                self.assertEqual(field["math_inner"], "x=1" if single else row_source.strip())
                if single:
                    self.assertEqual(field["math_tag"], r"\tag*{A{1}}")
                    a, b = field["math_meta_spans"]["label"]
                    self.assertEqual(body[a:b], r"\label {eq:x}")

        for opening, closing in [(r"\[", r"\]"), ("$$", "$$"), (r"\begin{displaymath}", r"\end{displaymath}")]:
            with self.subTest(opening=opening):
                field = _detect_math_expression(opening + r"\text{\label{nested}}x\label{eq:display}" + closing)
                self.assertEqual(field["math_inner"], r"\text{\label{nested}}x")
                self.assertEqual(field["math_label"], "eq:display")
                self.assertFalse(field["math_numbered"])

        field = _detect_math_expression("\\[x % \\label{ignored}\n+ y\\label{eq:display}\\]")
        self.assertEqual(field["math_label"], "eq:display")
        self.assertEqual(field["math_inner"], "x % \\label{ignored}\n+ y")

    def test_wygnanski_citation_resolves_from_each_pdf_span(self):
        key = "wygnanski1973transition"
        cmd = rf"\citep{{{key}}}"
        bib = {f"paper{i}": {"key": f"paper{i}", "label": f"Paper {i}"} for i in range(62)}
        bib[key] = {"key": key, "label": "Wygnanski & Champagne (1973)", "search": "wygnanski champagne 1973"}
        self.index._get_bib_map = lambda: bib
        rows = [metric("See (Wygnanski", x=40), metric("&", x=157), metric("Champagne 1973) for context.", x=170)]
        for x in (98, 161, 240, 280):
            with self.subTest(x=x):
                field = self.field(rf"See {cmd} for context; see also \citep{{paper61}}.", rows, (x, 52), live=True)
                self.assertTrue(field["is_citation"])
                self.assertEqual((field["phrase_tex"], field["cite_cmd"], field["cite_keys"]), (cmd, "citep", [key]))
                self.assertEqual(field["selected_text"], "(Wygnanski & Champagne 1973)")
                self.assertEqual(field["rects_bp"], [[72, 45, 80, 13], [157, 45, 8, 13], [170, 45, 120, 13]])
                self.assertEqual({item["key"] for item in field["available_cites"]}, set(bib))

    def test_citation_styles_and_numeric_keys_among_multiple_commands(self):
        entries = {"lupi2024": ("lupi 2024", "1"), "avila2011": ("avila 2011", "2"),
                   "nishi2008": ("nishi 2008", "3"), "shimizu2014": ("shimizu 2014", "4")}
        self.index._get_bib_map = lambda: {k: {"key": k, "label": k, "search": search, "number": number}
                                           for k, (search, number) in entries.items()}
        for display, cmd in (("Lupi et al. (2024)", r"\citet{lupi2024}"),
                             ("(Avila et al. 2011)", r"\citep{avila2011}"),
                             ("(Nishi et al. 2008; Shimizu et al. 2014)", r"\citep{nishi2008,shimizu2014}"),
                             ("[1, 2]", r"\citep{lupi2024,avila2011}")):
            with self.subTest(display=display):
                field = self.field(rf"See {cmd} and \citep{{shimizu2014}}.", [metric(f"See {display} for details.")], (82, 52))
                self.assertTrue(field["is_citation"])
                self.assertEqual((field["selected_text"], field["phrase_tex"]), (display, cmd))

    @unittest.skipUnless(Path(r"D:\Projects\Puff\main_v2.pdf").is_file(), "Puff PDF fixture is unavailable")
    def test_wygnanski_citation_on_a_puff_pdf_copy(self):
        import pymupdf
        from server.renderer import Renderer

        puff = Path(r"D:\Projects\Puff")
        root = self.source.parent
        for name in ("main_v2.tex", "main_v2.pdf", "ref.bib"):
            shutil.copyfile(puff / name, root / name)
        source, pdf_path = root / "main_v2.tex", root / "main_v2.pdf"
        citation = r"\citep{wygnanski1973transition}"
        tex = source.read_text(encoding="utf-8")
        line = tex.count("\n", 0, tex.index(citation)) + 1
        renderer = Renderer(root)
        self.addCleanup(renderer.close)
        snapshot = renderer.snapshot(pdf_path, root / "unused.synctex.gz", source)
        printed = "(Wygnanski & Champagne 1973)"
        with pymupdf.open(stream=snapshot.pdf, filetype="pdf") as pdf:
            page = pdf[0]
            bounds = page.search_for(printed)[0]
            snapshot.index.by_page[1] = [(1, str(source), line, (bounds.x0, bounds.y0, bounds.width, bounds.height), "h")]
            for part in ("Wygnanski", "Champagne", "1973"):
                box = next(box for box in page.search_for(part) if bounds.contains(box))
                x, y = (box.tl + box.br) / 2
                field = snapshot.inverse(1, x, y, selected_text=part, semantic=True)
                self.assertTrue(field["is_citation"], field)
                self.assertEqual((field["selected_text"], field["phrase_tex"]), (printed, citation))
                self.assertAlmostEqual(min(rect[0] for rect in field["rects_bp"]), bounds.x0, delta=1.0)
                self.assertAlmostEqual(max(rect[0] + rect[2] for rect in field["rects_bp"]), bounds.x1, delta=1.0)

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

    def test_screenshot_math_fields_follow_exact_glyphs_and_stop_before_the_next_line(self):
        cases = [
            ("perceptible, to ", r"$2.5\times10^{-3}$", "2.5 × 10−3", ". Puffs persist", "in the Reynolds number"),
            ("sensitive to curvatures of order ", r"$10^{-4}$", "10−4", " that leave", "their longer measurements"),
            ("without altering ", r"\(e = m \times c^2\)", "e = m × c²", " its nature", "tive to curvatures"),
            ("the two balance, at ", r"$\mathrm{Re} \approx 2040$", "Re ≈2040", ", and", "at this critical point"),
        ]
        for before, tex, printed, after, next_text in cases:
            with self.subTest(formula=tex):
                # The line payload can expand a ligature and trim whitespace.
                # Neither transformation should alter the glyph offsets used for the result.
                prefix = "  Hﬀ " + before
                text = prefix + printed + after
                row = live_metric(text, tall="−³²≈", alternate_text=text.strip().replace("ﬀ", "ff"))
                next_row = live_metric(next_text, y=56)
                rows = [live_metric("A plain preceding prose line", y=31), row, next_row]
                start, end = len(prefix), len(prefix) + len(printed)
                left, right = row["char_xs_bp"][start], row["char_rights_bp"][end - 1]
                source = "Hff " + before + tex + after + "\n" + next_text
                self.assertEqual(row["text"], text)
                self.assertEqual(len(row["char_xs_bp"]), len(text) + 1)
                for x in (left + 1, right - 1):
                    field = self.field(source, rows, (x, 51), live=True)
                    self.assertEqual((field["phrase_tex"], field["selected_text"]), (tex, printed))
                    self.assertEqual(field["rects_bp"], [[left, 45, right - left, 10.5]])
                if after[0] in ".,":
                    self.assertIsNone(self.field(source, rows, (right + 1, 51), live=True))

    def test_screenshot_citations_bound_opening_and_closing_glyphs(self):
        cases = [
            ("to lower values. ", "(Avila et al. 2011)", r"\citep{avila2011}"),
            ("advective time units. ", "Hof (2023)", r"\citet{hof2023directed}"),
            ("decay or split into two ", "(Nishi et al. 2008; Shimizu et al. 2014)", r"\citep{nishi2008laminar,shimizu2014splitting}"),
        ]
        for before, printed, tex in cases:
            with self.subTest(citation=printed):
                row = live_metric("An eﬀect " + before + printed + ", then proceed.")
                start = row["text"].index(printed)
                end = start + len(printed)
                left, right = row["char_xs_bp"][start], row["char_rights_bp"][end - 1]
                source = "An effect " + before + tex + ", then proceed."
                for x in (left + 1, right - 1):
                    field = self.field(source, [row], (x, 51), live=True)
                    self.assertEqual((field["phrase_tex"], field["selected_text"]), (tex, printed))
                    self.assertEqual(field["rects_bp"], [[left, 45, right - left, 11]])
                self.assertIsNone(self.field(source, [row], (left - 4, 51), live=True))

    def test_wrapped_puff_citation_ignores_fused_left_and_detached_right_margin_numbers(self):
        first = live_metric("30 the splitting time decreasing (Hof et al. 2008;", x=17, spaces={2: 15})
        second = live_metric("Avila et al. 2011). Sustained turbulence.", y=56)
        right_margin = live_metric("31", x=300, y=56)
        third = live_metric("The critical point is reached.", y=68)
        rows = [first, second, right_margin, third]
        tex = r"\citep{hof2008repeller,avila2011}"
        source = "the splitting time decreasing " + tex + ". Sustained turbulence. The critical point is reached."
        left, right = first["char_xs_bp"][first["text"].index("(")], first["x1_bp"]
        end = second["char_rights_bp"][second["text"].index(")")]
        for point in ((left + 1, 51), (end - 1, 61)):
            field = self.field(source, rows, point, live=True)
            self.assertEqual((field["phrase_tex"], field["selected_text"]), (tex, "(Hof et al. 2008; Avila et al. 2011)"))
            self.assertEqual(field["rects_bp"], [[left, 45, right - left, 10.5], [40, 56, end - 40, 11]])
        for point in ((20, 50), (302, 62)):
            self.assertIsNone(self.field(source, rows, point, live=True))

    def test_vector_radical_uses_space_after_source_neighbor_and_includes_exponent(self):
        before, printed, after = "remain super-exponential ", "20⁵", " in the Reynolds number."
        prose = live_metric(before.rstrip())
        left = prose["x1_bp"] + 3
        inline = live_metric(before + printed + after, spaces={len(before) - 1: 10}, tall="⁵")
        split = live_metric(printed + after, x=prose["x1_bp"] + 11, tall="⁵")
        for rows, start in (([inline], len(before)), ([prose, split], 0)):
            row = rows[-1]
            right = row["char_rights_bp"][start + len(printed) - 1]
            self.assertLess(left, row["char_xs_bp"][start])
            for x in (left + 2, right - 1):
                field = self.field(before + r"$\sqrt{20^5}$" + after, rows, (x, 51), live=True)
                self.assertEqual(field["math_inner"], r"\sqrt{20^5}")
                self.assertEqual(field["rects_bp"], [[left, 45, right - left, 11]])

    def test_inline_root_with_or_without_a_pdf_radical_glyph(self):
        for rendered, expected in (("Take √4 now.", r"\sqrt{4}"), ("Take 4 now.", r"\sqrt{4}"),
                                   ("Take sqrt now.", "sqrt")):
            with self.subTest(rendered=rendered):
                field = self.field(f"Take ${expected}$ now.", [metric(rendered)], (83, 51))
                self.assertEqual(field["math_inner"], expected)
                self.assertEqual(field["selected_text"], rendered.split()[1])

    def test_dean_formula_uses_its_prose_and_citation_boundaries(self):
        inner = r"\De = \Rey\sqrt{\delta} \approx 12"
        source = (r"\newcommand{\De}{\mathrm{De}}\newcommand{\Rey}{\mathit{Re}}" + "\n"
                  r"At a given $\Rey$, the critical point would move to higher $\Rey$, "
                  rf"and change only above a Dean number ${inner}$ \citep{{white1929streamline,ito1959friction}}.")
        before = "and change only above a Dean number "
        formula = "De = Re 𝛿≈12"
        x0, x1 = 40 + 8 * len(before), 40 + 8 * (len(before) + len(formula))
        radical_x = x0 + 8 * len("De = Re")
        rows = [metric("At a given Re, the critical point would move to higher Re,", y=31),
                metric("√", x=radical_x, y=37), metric(f"{before}{formula} (White 1929; Ito 1959).")]
        for x in (x0 + 4, x0 + 48, radical_x + 4, x1 - 4):
            with self.subTest(x=x):
                field = self.field(source, rows, (x, 51), (2, 2))
                self.assertEqual(field["math_inner"], inner)
                self.assertEqual(field["selected_text"], "De = Re√𝛿≈12")
                self.assertEqual(field["rects_bp"], [[x0, 45, x1 - x0, 13]])
        earlier = self.field(source, rows, (40 + 8 * rows[0]["text"].rindex("Re") + 4, 37), (2, 2))
        self.assertEqual(earlier["math_inner"], r"\Rey")
        self.assertEqual(earlier["phrase_span"][0], source.index(r"$\Rey$", source.index("higher")))

    def test_repeated_references_resolve_to_the_contextual_source_span(self):
        for command, printed in ((r"section~\ref{sec:test}", "section 2.1"), (r"\eqref{sec:test}", "(2.1)")):
            source = f"First see {command} for methods. Then consult {command} for results."
            rendered = f"First see {printed} for methods. Then consult {printed} for results."
            x = 40 + 8 * rendered.rindex(printed) + 12
            field = self.field(source, [metric(rendered)], (x, 52))
            self.assertEqual(field["phrase_span"], [source.rindex(command), source.rindex(command) + len(command)])

    def test_repeated_citations_resolve_to_the_contextual_source_span(self):
        cmd = r"\citep{author1929}"
        source = f"Earlier {cmd} describes methods. Later {cmd} discusses results."
        rendered = "Earlier (Author 1929) describes methods. Later (Author 1929) discusses results."
        x = 40 + 8 * rendered.rindex("Author") + 12
        field = self.field(source, [metric(rendered)], (x, 52))
        self.assertEqual(field["phrase_span"], [source.rindex(cmd), source.rindex(cmd) + len(cmd)])

    def test_cross_reference_includes_the_prefix(self):
        field = self.field(r"See section~\ref{sec:test} for details.", [metric("See section 2.1 for details.")], (146, 52))
        self.assertTrue(field["is_cross_ref"])
        self.assertEqual(field["phrase_tex"], r"section~\ref{sec:test}")
        self.assertEqual(field["selected_text"], "section 2.1")

    def test_section_symbol_and_number_are_one_cross_reference(self):
        rows = [metric("See §", x=40), metric("2.1 for details.", x=80)]
        for x in (75, 91):
            field = self.field(r"See \S\ref{sec:test} for details.", rows, (x, 52), live=True)
            self.assertTrue(field["is_cross_ref"])
            self.assertEqual((field["selected_text"], field["phrase_tex"]), ("§2.1", r"\S\ref{sec:test}"))
            self.assertEqual(field["rects_bp"], [[72, 45, 8, 13], [80, 45, 24, 13]])

    def test_inline_formula_includes_a_separate_exponent_span(self):
        rows = [metric("See 2.5 × 10"), metric("−3", 136, 39), metric("for details.", 157),
                metric("Reynolds", 136, 59)]
        field = self.field(r"See $2.5 \times 10^{-3}$ for details. Reynolds", rows, (143, 46))
        self.assertTrue(field["is_math"])
        self.assertEqual(field["phrase_tex"], r"$2.5 \times 10^{-3}$")
        self.assertEqual(field["rects_bp"], [[72, 45, 64, 13], [136, 45, 16, 13]])

    def test_trailing_exponent_with_different_pdf_text_layers(self):
        prose = "The detectors and the trigger are identical throughout."
        source = prose + " $5^{6}$\n\nThis paragraph starts below."
        x = 40 + 8 * (len(prose) + 1)
        for rows, exponent_x, exponent_y in (
            ([metric(prose + " 56")], x + 8, 51),
            ([metric(prose + " 5 6")], x + 16, 51),
            ([metric(prose + " 5"), metric("6", x + 12, 38)], x + 12, 43),
        ):
            rows += [metric("This paragraph starts below.", y=62)]
            for point in ((x + 4, 53), (exponent_x + 4, exponent_y)):
                with self.subTest(rows=rows, point=point):
                    field = self.field(source, rows, point, live=True)
                    self.assertTrue(field["is_math"])
                    self.assertEqual(field["math_inner"], "5^{6}")
                    self.assertEqual(min(rx for rx, *_ in field["rects_bp"]), x)
                    self.assertEqual(max(rx + rw for rx, _, rw, _ in field["rects_bp"]), exponent_x + 8)
            self.assertIsNone(self.field(source, rows, (x - 20, 52), live=True))

    def test_leading_parenthesized_math_and_trailing_detached_radical(self):
        leading = self.field(r"\(5^{6}\) starts the paragraph.",
                             [metric("5 6 starts the paragraph.")], (58, 52))
        self.assertEqual((leading["math_inner"], leading["math_delim"]), ("5^{6}", [r"\(", r"\)"]))
        self.assertEqual(leading["rects_bp"], [[40, 45, 24, 13]])
        prose = "The measurements are comparable."
        x = 40 + 8 * len(prose)
        for glyph, top, live in (("√\ufe01", 38, False), ("\ufffd", 36, True)):
            width = 8 * len(glyph)
            radicand = x + 5 + width
            rows = [metric(prose), metric(glyph, x + 3, top), metric("𝑓", radicand)]
            for point in ((x + 7, top + 4), (radicand + 4, 52)):
                field = self.field(prose + r" $\sqrt{f}$", rows, point, live=live)
                self.assertEqual(field["math_inner"], r"\sqrt{f}")
                self.assertTrue(field["selected_text"].startswith("√"))
                self.assertEqual(field["rects_bp"], [[x + 3, 45, width, 13], [radicand, 45, 8, 13]])

    @unittest.skipUnless(Path(r"D:\Projects\Puff\main_v2.tex").is_file() and shutil.which("pdflatex"),
                         "Puff source fixture or pdflatex is unavailable")
    def test_trailing_math_glyphs_on_a_compiled_puff_copy(self):
        import pymupdf
        from server.compiler import Compiler, Request
        from server.renderer import Renderer

        # MiKTeX needs an isolated output path without the spaces/8.3 alias of Windows TEMP.
        temp = TemporaryDirectory(prefix=".puff-test-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / "project"
        shutil.copytree(Path(r"D:\Projects\Puff"), root,
                        ignore=shutil.ignore_patterns("build", ".git", ".vscode", "review"))
        source = root / "main_v2.tex"
        compiler = Compiler(temp.name)
        self.addCleanup(compiler.close)
        renderer = Renderer(temp.name)
        self.addCleanup(renderer.close)
        info, pdf, sync, compiled, *_ = compiler.compile(source, Request(None, None), lambda *args: args, use_fmt=False)
        self.assertEqual(info["status"], "ok", info["diagnostics"].get("first_error"))
        snapshot = renderer.snapshot(pdf, sync, compiled)

        with pymupdf.open(stream=snapshot.pdf, filetype="pdf") as document:
            for prose, formula, expected_glyphs in (("identical throughout.", "5^{6}", "56"),
                    ("to be comparable.", r"\sqrt{f}", "√f")):
                page, prose_box = next((page, boxes[0]) for page in document if (boxes := page.search_for(prose)))
                glyphs = {}
                for block in page.get_text("rawdict", flags=0)["blocks"]:
                    for line in block.get("lines", ()):
                        for span in line["spans"]:
                            for glyph in span["chars"]:
                                char = unicodedata.normalize("NFKC", glyph["c"])
                                box = pymupdf.Rect(glyph["bbox"])
                                if char in expected_glyphs and 0 <= box.x0 - prose_box.x1 <= 28 and box.intersects(
                                        prose_box + (0, -8, 38, 0)):
                                    glyphs[char] = box
                self.assertEqual(set(glyphs), set(expected_glyphs))
                for char, box in glyphs.items():
                    with self.subTest(formula=formula, glyph=char):
                        x, y = (box.tl + box.br) / 2
                        field = snapshot.inverse(page.number + 1, x, y, selected_text=char, semantic=True)
                        self.assertTrue(field.get("is_math"), field)
                        self.assertEqual(field["math_inner"], formula)
                        rects = field["rects_bp"]
                        self.assertAlmostEqual(min(rect[0] for rect in rects), min(b.x0 for b in glyphs.values()), delta=0.3)
                        self.assertAlmostEqual(max(rx + rw for rx, _, rw, _ in rects), max(b.x1 for b in glyphs.values()), delta=0.3)
                        self.assertTrue(any(rx - 0.3 <= x <= rx + rw + 0.3 for rx, _, rw, _ in rects), rects)
                        self.assertTrue(all(height <= prose_box.height * 1.15 for _, _, _, height in rects), rects)
                        paragraph = resolve_paragraph_edit_anchor(snapshot, page.number + 1, x, y, char, root, source)
                        self.assertEqual((paragraph["block_kind"], paragraph.get("math_inner")), ("math", formula), paragraph)
                        self.assertTrue(paragraph["direct_editable"])
                        self.assertEqual(paragraph["rects_bp"], rects)

        rows, margins, *_ = _extract_pdf_lines_fast(snapshot.pdf, 1, keep_math_glyphs=True)
        live_rows = [pdf_line_metric(row, semantic=True) for row in rows + margins]
        # The live manuscript can reflow the prose around these formulas and citations.
        rendered = " ".join(row["text"] for row in rows)
        cases = [
            (r"$2.5\times10^{-3}$", ("", "2.5 × 10−3")),
            (r"$10^{-4}$", ("", "10−4")),
            (r"$e = m \times c^{2}$", ("altering ", "𝑒= 𝑚× 𝑐2")),
            (r"$\Rey \approx 2040$", ("at ", "Re ≈2040")),
            (r"$\sqrt{20^{5}}$", ("", "205")),
            (r"\citep{avila2011}", ("values. ", "(Avila et al. 2011)")),
            (r"\citet{hof2023directed}", ("units. ", "Hof (2023)")),
            (r"\citep{nishi2008laminar,shimizu2014splitting}", ("two ", "(Nishi et al. 2008; Shimizu et al. 2014)")),
            (r"\citep{hof2008repeller,avila2011}", ("decreasing ", "(Hof et al. 2008; Avila et al. 2011)")),
        ]
        for expected_tex, (before, printed) in cases:
            with self.subTest(field=expected_tex):
                expected_bounds, points = [], []
                ink = r"\s*".join(map(re.escape, printed.split())) if expected_tex.startswith("$") else re.escape(printed)
                match = re.search(re.escape(before) + f"({ink})", rendered)
                self.assertIsNotNone(match, printed)
                start, stop = match.span(1)
                fragments = []
                offset = 0
                for row in rows:
                    end = offset + len(row["text"])
                    if offset < stop and start < end:
                        fragments.append((row, max(0, start - offset), min(end, stop) - offset))
                    offset = end + 1
                for row, start, end in fragments:
                    line_y = row["baseline_y"]
                    glyphs = row["char_boxes"][start:end]
                    left, right = glyphs[0][1], glyphs[-1][2]
                    if expected_tex.startswith(r"$\sqrt"):
                        radical = next(stub for stub in rows if stub["text"].startswith("√")
                                       and 0 < left - stub["bbox"][0] < 14 and 0 < line_y - stub["baseline_y"] < 12)
                        left = radical["bbox"][0]
                    points.append(((glyphs[0][1] + glyphs[0][2]) / 2, line_y - 4))
                    next_row = next((ln for ln in rows if ln["baseline_y"] > line_y + 5 and len(ln["text"]) >= 12), None)
                    next_top = (next_row["text_band_bp"][0] if next_row and "text_band_bp" in next_row
                                else (next_row["baseline_y"] - 7.5 if next_row else float("inf")))
                    expected_bounds.append((left, right, line_y, next_top))
                for x, y in points:
                    field = snapshot.inverse(1, x, y, semantic=True)
                    self.assertEqual(field.get("phrase_tex"), expected_tex, field)
                    for live in (None, live_rows):
                        paragraph = resolve_paragraph_edit_anchor(snapshot, 1, x, y, "", root, source, live_lines=live)
                        self.assertEqual(paragraph.get("rects_bp"), field["rects_bp"],
                                         (paragraph.get("block_kind"), paragraph.get("tex_snippet")))
                    rects = field["rects_bp"]
                    if expected_tex.startswith(r"$\sqrt") and len(rects) == 2:
                        # Reflow can split the radical and radicand into adjacent PDF text runs.
                        (left, top, width, height), (right, right_top, right_width, right_height) = sorted(rects)
                        self.assertAlmostEqual(left + width, right, delta=0.3)
                        self.assertAlmostEqual(top, right_top, delta=0.3)
                        self.assertAlmostEqual(top + height, right_top + right_height, delta=0.3)
                        rects = [(left, top, right + right_width - left, height)]
                    self.assertEqual(len(rects), len(fragments), field)
                    for (left, right, base_y, next_top), (x0, y0, width, height) in zip(expected_bounds, rects):
                        self.assertAlmostEqual(x0, left, delta=0.3)
                        self.assertAlmostEqual(x0 + width, right, delta=0.3)
                        self.assertGreaterEqual(y0 + height, base_y - 0.05)
                        self.assertLessEqual(y0 + height, next_top - 0.45)
                        self.assertLessEqual(height, 12.1)
                        self.assertTrue(all(x0 > margin["bbox"][2] for margin in margins
                                            if margin["text"].isdecimal() and y0 <= margin["baseline_y"] <= y0 + height))

    @unittest.skipUnless(Path(r"D:\Projects\Puff\main_v2.pdf").is_file(), "Puff PDF fixture is unavailable")
    def test_dean_formula_and_prose_height_on_a_puff_pdf_copy(self):
        import pymupdf
        from server.renderer import Renderer

        puff = Path(r"D:\Projects\Puff")
        root = self.source.parent
        for name in ("main_v2.tex", "main_v2.pdf", "ref.bib", "jfm.cls"):
            shutil.copyfile(puff / name, root / name)
        source = root / "main_v2.tex"
        renderer = Renderer(root)
        self.addCleanup(renderer.close)
        snapshot = renderer.snapshot(root / "main_v2.pdf", root / "unused.synctex.gz", source)
        source_lines = source.read_text(encoding="utf-8").splitlines()
        dean = r"\De = \Rey\sqrt{\delta} \approx 12"
        scientific = r"2.5\times10^{-3}"
        dean_line = next(i for i, line in enumerate(source_lines, 1) if dean in line)
        scientific_line = next(i for i, line in enumerate(source_lines, 1) if scientific in line)
        with pymupdf.open(stream=snapshot.pdf, filetype="pdf") as pdf:
            page = pdf[1]
            beginning = page.search_for("De = Re")[0]
            end = next(box for box in page.search_for("12") if 0 < box.x0 - beginning.x1 < 40
                       and abs(box.y0 - beginning.y0) < 4)
            click = next(box for box in page.search_for("Re") if beginning.contains(box))
            point = (click.tl + click.br) / 2
            snapshot.index.by_page[2] = [(2, str(source), dean_line, (beginning.x0, beginning.y0, 120, 13), "h")]
            field = snapshot.inverse(2, point.x, point.y, selected_text="Re", semantic=True)
            self.assertEqual(field["math_inner"], dean)
            self.assertIn("√", field["selected_text"])
            self.assertAlmostEqual(min(rect[0] for rect in field["rects_bp"]), beginning.x0, delta=0.1)
            self.assertAlmostEqual(max(rect[0] + rect[2] for rect in field["rects_bp"]), end.x1, delta=0.1)
            prose = next(box for box in page.search_for("Dean number") if abs(box.y0 - beginning.y0) < 4)
            for _, top, _, height in field["rects_bp"]:
                self.assertGreaterEqual(top, prose.y0 - 0.1)
                self.assertLessEqual(top, prose.y0 + 1.2)
                self.assertGreaterEqual(top + height, prose.y1 - 0.1)
                self.assertLessEqual(top + height, prose.y1 + 2.5)

            abstract = pdf[0]
            number = abstract.search_for("2.5")[0]
            prose = next(box for box in abstract.search_for("perceptible") if abs(box.y0 - number.y0) < 3)
            next_line = next(box for box in abstract.search_for("Reynolds") if 0 < box.y0 - prose.y1 < 5)
            snapshot.index.by_page[1] = [(1, str(source), scientific_line, (number.x0, number.y0, 55, 13), "h")]
            point = (number.tl + number.br) / 2
            field = snapshot.inverse(1, point.x, point.y, selected_text="2.5", semantic=True)
            self.assertEqual(field["math_inner"], scientific)
            for _, top, _, height in field["rects_bp"]:
                self.assertGreaterEqual(height, prose.height - 0.1)
                self.assertLessEqual(height, prose.height + 1.5)
                self.assertLess(top + height, next_line.y0)

    def test_bare_equation_reference_keeps_parentheses(self):
        field = self.field(r"See (the derivation at \eqref{sec:test}) for details.",
                           [metric("See (the derivation at (2.1)) for details.")], (228, 52))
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

    def test_live_display_math_includes_equation_numbers_outside_the_formula_spans(self):
        formula = "\\begin{gather}\nx = 1 \\\\\ny = 2\n\\end{gather}"
        rows = [metric("x = 1", 80, 72), metric("(1)", 270, 72), metric("y = 2", 80, 91), metric("(2)", 270, 91)]
        for point in ((102, 99), (283, 78)):
            field = self.field(formula, rows, point, (3, 3), live=True)
            self.assertTrue(field["is_math"])
            self.assertEqual(field["phrase_tex"], formula)
            self.assertEqual(field["rects_bp"], [[80, 72, 40, 13], [270, 72, 24, 13], [80, 91, 40, 13], [270, 91, 24, 13]])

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

    def test_heading_hierarchy_from_numbered_phrase_and_paragraph_anchors(self):
        tex = "\n".join([r"% \section{Ignored}", "Opening prose", r"\section{Introduction}\label{sec:intro}",
                         "Under introduction", r"\subsection*[Short]{Research", "methods}", "Under methods",
                         r"\subsubsection{Measurements}", "Under measurements", r"\section{Results}", "Under results"])
        self.source.write_bytes(tex.encode())
        index = SyncIndex(self.source, self.source.parent / "unused.synctex.gz")
        cases = [(2, "Opening prose", "Opening prose", (0, 0, False)),
                 (3, "1. Introduction", "Introduction", (1, 0, True)),
                 (4, "Under introduction", "Under introduction", (0, 1, False)),
                 (6, "Research methods", "Research\nmethods", (2, 1, True)),
                 (7, "Under methods", "Under methods", (0, 2, False)),
                 (8, "1.1.1. Measurements", "Measurements", (3, 2, False)),
                 (9, "Under measurements", "Under measurements", (0, 3, False)),
                 (10, "2. Results", "Results", (1, 3, False)),
                 (11, "Under results", "Under results", (0, 1, False))]
        keys = ("heading_level", "preceding_heading_level", "has_child_headings")
        for line, printed, phrase, expected in cases:
            with self.subTest(line=line):
                row = metric(printed, y=90)
                index.by_page[1] = [(1, str(self.source), line, (40, 90, len(printed) * 8, 13), "h")]
                result = index.inverse(1, 70, 97, selected_text=printed)
                self.assertTrue(result["direct_editable"], result)
                self.assertEqual(tuple(result[k] for k in keys), expected)
                self.assertEqual(result["phrase_tex"].strip(), phrase)
                snap = SimpleNamespace(index=index, page_sizes=[(300, 400)])
                clicked = resolve_paragraph_edit_anchor(snap, 1, 76, 97, printed, self.source.parent, self.source,
                                                        live_lines=[row])
                self.assertTrue(clicked["direct_editable"], clicked)
                self.assertEqual(tuple(clicked[k] for k in keys), expected)

    def test_demoted_heading_with_label_round_trips_to_a_clean_promote(self):
        index = SyncIndex(self.source, self.source.parent / "unused.synctex.gz")
        label = r"\label{sec:facility}"
        original = "\\section{Experimental method}\n\\subsection{Facility}" + label + "\nBody prose.\n"
        demoted = "\\section{Experimental method}\nFacility" + label + "\nBody prose.\n"
        for source, line in ((original, 2), (demoted, 2), (demoted.replace("\n", "\r\n"), 2)):
            with self.subTest(heading=source.startswith("\\section") and "\\subsection" in source):
                self.source.write_bytes(source.encode())
                index.by_page[1] = [(1, str(self.source), line, (40, 90, 80, 13), "h")]
                result = index.inverse(1, 70, 97, selected_text="Facility")
                self.assertTrue(result["direct_editable"], result)
                self.assertEqual(result["phrase_tex"], "Facility")
                self.assertEqual(source[slice(*result["phrase_span"])], "Facility")
                self.assertEqual(result["attached_label"]["tex"], label)
                self.assertEqual(result["attached_label"]["keys"], ["sec:facility"])
                a, b = result["attached_label"]["span"]
                self.assertEqual(source[a:b], label)
                if "\\subsection" in source:
                    self.assertEqual(result["heading_level"], 2)
                    self.assertEqual(result["heading"]["tex"], r"\subsection{Facility}")
                else:
                    # Demoted body text still knows the section above it, so H2 is a legal promote target.
                    self.assertEqual((result["heading_level"], result["preceding_heading_level"]), (0, 1))
                    start, end = result["phrase_span"]
                    promoted = source[:start] + r"\subsection{Facility}" + source[end:]
                    self.assertIn(r"\subsection{Facility}" + label, promoted)
                    self.assertNotIn("{Facility" + label, promoted)

    def test_facility_phrase_keeps_outer_heading_command_and_excludes_label(self):
        index = SyncIndex(self.source, self.source.parent / "unused.synctex.gz")
        prefix = "\\section{Methods}\r\n"
        for short_title in ("", "*[{Short]} title] % heading comment\r\n  "):
            with self.subTest(short_title=short_title):
                command = rf"\subsection{short_title}{{Test Facility}}"
                self.source.write_bytes((prefix + command + r"\label{sec:facility}" + "\r\n").encode())
                line = 2 + short_title.count("\n")
                index.by_page[1] = [(1, str(self.source), line, (40, 90, 135, 13), "h")]
                result = index.inverse(1, 70, 97, selected_text="Facility")
                self.assertTrue(result["direct_editable"], result)
                self.assertEqual(result["phrase_tex"], "Facility")
                self.assertEqual(result["heading_level"], 2)
                self.assertEqual(result["heading"], {"command": "subsection", "tex": command,
                                                    "body": "Test Facility",
                                                    "span": [len(prefix), len(prefix + command)]})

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
