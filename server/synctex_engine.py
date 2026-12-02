"""Index SyncTeX nodes and resolve source text selections."""
from collections import defaultdict
from difflib import SequenceMatcher
import gzip
import hashlib
import os
from pathlib import Path
import re
import subprocess

from .win_proc import run_tool


def normalize(file, root):
    return os.path.normcase(str((Path(root) / file).resolve()))


def plain_text(value, strip_numbers=False):
    value = re.sub(r"\\(?:cite\w*|label|ref|eqref)\*?(?:\[[^]]*\])*\{[^{}]*\}", " ", value)
    value = re.sub(r"\\[a-zA-Z@]+\*?", " ", value)
    value = re.sub(r"\bet\s+al\.?(?:\s*\(?\d{4}[a-z]?\)?)?", " ", value, flags=re.I)
    tokens = re.findall(r"[a-zA-Z]{2,}|\w+", value.replace("~", " ").casefold())
    if strip_numbers:
        tokens = [t for t in tokens if not t.isdigit()]
    return " ".join(tokens)


_ABBREV_RE = re.compile(r"(?:e\.g|i\.e|cf|vs|fig|figs|eq|eqs|tab|sec|al|approx|ca)\.$", re.I)


def is_content_source(file_path):
    p = Path(file_path)
    if p.suffix.lower() not in (".tex", ".ltx", ".bib", ".bbl"):
        return False
    norm_file = os.path.normcase(str(p))
    return "miktex" not in norm_file and "texlive" not in norm_file


def decode_source(raw):
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def split_tex_sentence_spans(text):
    sentences = []
    brace_depth = 0
    in_math = False
    start = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
        elif ch == "$":
            if i + 1 < n and text[i + 1] == "$":
                i += 2
                continue
            in_math = not in_math
        elif ch in ".!?" and brace_depth == 0 and not in_math:
            if i + 1 < n and text[i + 1].isspace():
                prefix = text[max(0, i - 8):i + 1]
                if not _ABBREV_RE.search(prefix):
                    j = i + 1
                    while j < n and text[j].isspace():
                        j += 1
                    seg = text[start:i + 1].strip()
                    if seg:
                        sentences.append((i + 1 - len(seg), i + 1, seg))
                    start = j
                    i = j
                    continue
        i += 1
    tail = text[start:].strip()
    if tail:
        tail_start = len(text) - len(text[start:].lstrip())
        sentences.append((tail_start, tail_start + len(tail), tail))
    return sentences


def split_tex_sentences(text):
    return [sentence for _, _, sentence in split_tex_sentence_spans(text)]


_BLOCK_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
    "tabular", "tabular*", "figure", "figure*", "table", "table*",
}
_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")


def expand_tex_construct(lines, start, end):
    n = len(lines)
    if not n:
        return start, end
    start = max(1, min(start, n))
    end = max(start, min(end, n))
    # 1. If landed on blank/comment-only line, step outward to nearest non-empty line
    while start > 1 and not lines[start - 1].strip():
        start -= 1
    while end < n and not lines[end - 1].strip():
        end += 1

    # 2. Check if [start..end] sits inside or on the boundary of a math/figure/table block (<= 35 lines)
    search_up = max(0, start - 30)
    open_env = None
    open_line = None
    for idx in range(search_up, end):
        row = lines[idx].split("%", 1)[0]
        for m in _ENV_BEGIN_RE.finditer(row):
            if m.group(1) in _BLOCK_ENVS:
                open_env = m.group(1)
                open_line = idx + 1
        for m in _ENV_END_RE.finditer(row):
            if m.group(1) == open_env and (idx + 1) < start:
                open_env = None
                open_line = None

    if open_env and open_line is not None:
        close_line = None
        for idx in range(max(open_line - 1, start - 1), min(n, open_line + 35)):
            row = lines[idx].split("%", 1)[0]
            if any(m.group(1) == open_env for m in _ENV_END_RE.finditer(row)):
                close_line = idx + 1
                break
        if close_line is not None and open_line <= end and close_line >= start:
            start = min(start, open_line)
            end = max(end, close_line)
    return start, end


def slice_focused_tex(lines, start, end, selected_text):
    full_text = "\n".join(lines)
    line_offsets = [0, *(match.end() for match in re.finditer("\n", full_text))]
    snippet, before, after, _, _ = slice_focused_tex_span(full_text, line_offsets, start, end, selected_text)
    return snippet, before, after


def slice_focused_tex_span(full_text, line_offsets, start, end, selected_text):
    def line_end(line):
        if line >= len(line_offsets):
            return len(full_text)
        offset = line_offsets[line] - 1
        return offset - 1 if offset and full_text[offset - 1] == "\r" else offset

    block_char_start = line_offsets[start - 1]
    block_char_end = line_end(end)
    raw_block = full_text[block_char_start:block_char_end]
    default_before = full_text[line_offsets[max(0, start - 3)]:line_end(start - 1)][:300] if start > 1 else ""
    default_after = full_text[line_offsets[end]:line_end(end + 2)][:300] if end < len(line_offsets) else ""
    whole = raw_block, default_before, default_after, block_char_start, block_char_end
    if (
        not selected_text
        or len(raw_block) <= 220
        or "\\begin{" in raw_block
        or "\\includegraphics" in raw_block
    ):
        return whole

    wanted = plain_text(selected_text, strip_numbers=True)
    q_words = wanted.split()
    if len(q_words) < 2:
        return whole

    sentences = split_tex_sentence_spans(raw_block)
    if len(sentences) <= 1:
        return whole

    q_set = set(q_words)
    q_bigrams = {f"{q_words[k]} {q_words[k + 1]}" for k in range(len(q_words) - 1)}
    scored = []
    for _, _, sent in sentences:
        s_plain = plain_text(sent, strip_numbers=True)
        s_words = s_plain.split()
        if not s_words:
            scored.append(0.0)
            continue
        s_bigrams = {f"{s_words[k]} {s_words[k + 1]}" for k in range(len(s_words) - 1)}
        bigram_hits = len(q_bigrams & s_bigrams)
        word_hits = sum(1 for w in s_words if w in q_set and len(w) >= 3)
        score = bigram_hits * 2.5 + word_hits * 0.6
        scored.append(score)

    best_idx = max(range(len(scored)), key=lambda k: scored[k])
    if scored[best_idx] < 1.2:
        return whole

    threshold = max(1.2, scored[best_idx] * 0.28)
    hit_indices = [k for k, sc in enumerate(scored) if sc >= threshold]
    s_first, s_last = min(hit_indices), max(hit_indices)
    # Prevent accidental span across distant coincidental words unless selection itself is long
    if s_last - s_first > max(2, len(q_words) // 10 + 1):
        s_first = s_last = best_idx
        while s_first > 0 and scored[s_first - 1] >= threshold:
            s_first -= 1
        while s_last + 1 < len(scored) and scored[s_last + 1] >= threshold:
            s_last += 1

    if s_first == 0 and s_last == len(sentences) - 1:
        return whole
    span_start = block_char_start + sentences[s_first][0]
    span_end = block_char_start + sentences[s_last][1]
    ctx_before = sentences[s_first - 1][2] if s_first > 0 else default_before
    ctx_after = sentences[s_last + 1][2] if s_last + 1 < len(sentences) else default_after
    return full_text[span_start:span_end], ctx_before, ctx_after, span_start, span_end


def _scan_balanced_group(text, pos, open_ch="{", close_ch="}"):
    depth = 1
    i = pos + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _scan_math_end(text, pos, closing):
    i = pos
    n = len(text)
    while i < n:
        if text.startswith(closing, i):
            return i + len(closing)
        if text[i] == "\\":
            i += 2
        elif text[i] == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
        else:
            i += 1
    return n


_WORD_ATOM_RE = re.compile(r"[A-Za-z0-9\u00C0-\u024F\u4e00-\u9fff''-]+")
_CMD_HEAD_RE = re.compile(r"\\[A-Za-z@]+\*?|\\.")
_TEXT_MACRO_RE = re.compile(r"^\\(?:emph|textit|textbf|textrm|textsc|textsf|texttt|text|underline)\s*\{([\s\S]*)\}$")


def _top_level_atoms(text):
    atoms = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace() or ch == "~":
            j = i + 1
            while j < n and (text[j].isspace() or text[j] == "~"):
                j += 1
            atoms.append((i, j, "space"))
            i = j
        elif ch == "%":
            nl = text.find("\n", i)
            j = n if nl < 0 else nl + 1
            atoms.append((i, j, "comment"))
            i = j
        elif text.startswith("$$", i):
            j = _scan_math_end(text, i + 2, "$$")
            atoms.append((i, j, "math"))
            i = j
        elif ch == "$":
            j = _scan_math_end(text, i + 1, "$")
            atoms.append((i, j, "math"))
            i = j
        elif text.startswith((r"\(", r"\["), i):
            closing = r"\)" if text.startswith(r"\(", i) else r"\]"
            j = _scan_math_end(text, i + 2, closing)
            atoms.append((i, j, "math"))
            i = j
        elif ch == "\\":
            m = _CMD_HEAD_RE.match(text, i)
            j = m.end() if m else i + 2
            while j < n:
                k = j
                while k < n and text[k] in " \t":
                    k += 1
                if k < n and text[k] in "{[":
                    close_ch = "}" if text[k] == "{" else "]"
                    end_grp = _scan_balanced_group(text, k, text[k], close_ch)
                    j = end_grp
                else:
                    break
            atoms.append((i, j, "cmd"))
            i = j
        elif ch == "{":
            j = _scan_balanced_group(text, i, "{", "}")
            atoms.append((i, j, "group"))
            i = j
        else:
            wm = _WORD_ATOM_RE.match(text, i)
            if wm:
                atoms.append((i, wm.end(), "word"))
                i = wm.end()
            else:
                atoms.append((i, i + 1, "punct"))
                i += 1
    return atoms


def _atom_plain(piece, kind):
    if kind == "cmd":
        tm = _TEXT_MACRO_RE.match(piece)
        if tm:
            return plain_text(tm.group(1), strip_numbers=False)
        if re.match(r"^\\(?:cite\w*|label|ref|eqref|footnote)\b", piece):
            return ""
    return plain_text(piece, strip_numbers=False)


def narrow_phrase_span(snippet, selected_text):
    if not snippet or not selected_text or not selected_text.strip() or "\\begin{" in snippet:
        return 0, len(snippet)
    atoms = _top_level_atoms(snippet)
    valid_starts = {s for s, _, k in atoms if k not in ("space", "comment")}
    valid_ends = {e for _, e, k in atoms if k not in ("space", "comment")}
    parts = selected_text.strip().split()
    if parts:
        pattern = re.compile(r"(?:\s+|~)+".join(re.escape(p) for p in parts))
        exact = [m for m in pattern.finditer(snippet) if m.start() in valid_starts and m.end() in valid_ends]
        if len(exact) == 1:
            return exact[0].start(), exact[0].end()

    wanted = plain_text(selected_text, strip_numbers=False)
    if not wanted:
        return 0, len(snippet)
    content = [(s, e, _atom_plain(snippet[s:e], k)) for s, e, k in atoms if k not in ("space", "comment")]
    if len(content) <= 1:
        return 0, len(snippet)

    candidates = []
    for i in range(len(content)):
        if not content[i][2]:
            continue
        acc = []
        for j in range(i, min(len(content), i + max(16, len(wanted.split()) * 3))):
            if content[j][2]:
                acc.append(content[j][2])
                joined = " ".join(acc)
                ratio = SequenceMatcher(None, wanted, joined, autojunk=False).ratio()
                if ratio >= 0.82:
                    candidates.append((round(ratio, 3), -(j - i), content[i][0], content[j][1]))
    if not candidates:
        return 0, len(snippet)
    candidates.sort(reverse=True)
    best_score, best_neg_len, b_start, b_end = candidates[0]
    # Reject if another disjoint phrase has essentially the same top score
    ambiguous = any(
        sc >= best_score - 0.015 and nl == best_neg_len and (cs >= b_end or ce <= b_start)
        for sc, nl, cs, ce in candidates[1:]
    )
    if ambiguous:
        return 0, len(snippet)
    return b_start, b_end


def locate_text(lines, query, hint=None):
    wanted = plain_text(query, strip_numbers=True) or plain_text(query, strip_numbers=False)
    if not wanted:
        return None
    use_strip = bool(plain_text(query, strip_numbers=True))
    normalized = [plain_text(line, strip_numbers=use_strip) for line in lines]
    words = wanted.split()
    vocabulary = set(words)
    width = len(words)
    best = None
    for start, first in enumerate(normalized):
        if not first:
            continue
        candidate = first
        for end in range(start, min(start + 8, len(lines))):
            if end != start:
                if not normalized[end]:
                    break
                candidate += " " + normalized[end]
            if " " + wanted + " " in " " + candidate + " ":
                score = 1.0
            elif width > 1 and vocabulary.intersection(candidate.split()):
                tokens = candidate.split()
                score = max(
                    SequenceMatcher(None, wanted, " ".join(tokens[index:index + width]), autojunk=False).ratio()
                    for index in range(len(tokens))
                    if vocabulary.intersection(tokens[index:index + width])
                )
            else:
                score = 0
            rank = (score, -(end - start), -abs(start + 1 - hint) if hint else -start)
            if best is None or rank > best[0]:
                best = rank, start + 1, end + 1
            if score == 1 or len(candidate) > max(120, 3 * len(wanted)):
                break
    return (*best[1:], best[0][0]) if best and best[0][0] >= 0.76 else None


class SyncIndex:
    def __init__(self, tex_path, synctex_path, source_root=None):
        self.tex_path = Path(tex_path)
        self.source_root = Path(source_root) if source_root else self.tex_path.parent
        self.directory = Path(synctex_path).parent
        self.files = {}
        self.by_file = defaultdict(list)
        self.by_source_line = defaultdict(lambda: defaultdict(list))
        self.by_page = defaultdict(list)
        self.tags = defaultdict(list)
        try:
            with gzip.open(synctex_path, "rt", encoding="utf-8", errors="replace") as stream:
                self.parse(stream)
        except (OSError, EOFError, ValueError):
            self.by_file.clear()
            self.by_source_line.clear()
            self.by_page.clear()

    def parse(self, lines):
        unit, magnification, x_offset, y_offset = 1, 1000, 0, 0
        page = None
        stack = []
        node_pattern = re.compile(r"^([\[(xkg$hv])(\d+),(\d+)(?:,\d+)?:([+-]?\d+),([+-]?\d+)(?::([+-]?\d+)(?:,([+-]?\d+),([+-]?\d+))?)?")
        for raw in lines:
            row = raw.rstrip()
            if row.startswith("Input:"):
                _, tag, name = row.split(":", 2)
                if tag.isdigit():
                    file = str((self.source_root / name).resolve())
                    self.files[int(tag)] = file
                    self.tags[os.path.normcase(file)].append(int(tag))
            elif row.startswith("Unit:"):
                unit = int(row.split(":")[1])
            elif row.startswith("Magnification:"):
                magnification = int(row.split(":")[1])
            elif row.startswith("X Offset:"):
                x_offset = int(row.split(":")[1])
            elif row.startswith("Y Offset:"):
                y_offset = int(row.split(":")[1])
            elif row.startswith("{") and row[1:].isdigit():
                page = int(row[1:])
                stack.clear()
            elif row.startswith("}"):
                page = None
            elif page and row in ("]", ")"):
                if stack:
                    stack.pop()
            elif page and (match := node_pattern.match(row)):
                kind, tag, line, x, baseline, width, height, depth = match.groups()
                scale = unit / 65536 * magnification / 1000 * 72 / 72.27
                height = int(height or 0) * scale
                depth = int(depth or 0) * scale
                x = (int(x) + x_offset) * scale
                baseline = (int(baseline) + y_offset) * scale
                width = int(width or 0) * scale
                parent = next((box for box in reversed(stack) if box), None)
                if kind not in "[(" and parent and not height:
                    top, box_height = parent[1], parent[3]
                else:
                    top, box_height = baseline - (height or 12), (height + depth) if height else 12
                rect = [x + min(width, 0), top, abs(width) or 3, box_height]
                if kind in "[(":
                    stack.append(rect)
                file = self.files.get(int(tag))
                if file and int(line) > 0:
                    node = (page, file, int(line), rect, kind)
                    key = os.path.normcase(file)
                    self.by_file[key].append(node)
                    self.by_source_line[key][int(line)].append(node)
                    self.by_page[page].append(node)

    def cli(self, direction, spec):
        try:
            result = run_tool(["synctex", direction, "-d", str(self.directory), *spec],
                              cwd=self.source_root, timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        fields = {}
        for row in result.stdout.decode("utf-8", errors="replace").splitlines():
            if row.startswith("SyncTeX result end"):
                break
            key, separator, value = row.partition(":")
            if separator:
                fields.setdefault(key, value.strip())
        return fields

    def forward(self, file=None, line=None, search_text=None):
        path = normalize(file or self.tex_path, self.source_root)
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if search_text or line else []
        match = locate_text(lines, search_text, line) if search_text else None
        if not match and not line:
            return {"page": None, "rects_bp": [], "resolved_line_range": None, "matched_snippet": ""}
        start, end = match[:2] if match else (line, line)
        candidates = [node for node in self.by_file[path] if start <= node[2] <= end]
        if candidates:
            leaves = [node for node in candidates if node[4] not in "[("]
            selected = leaves or [node for node in candidates if node[4] == "("] or candidates
            page = selected[0][0]
            rects = list(dict.fromkeys(tuple(node[3]) for node in selected if node[0] == page))[:100]
        else:
            fields = self.cli("view", ["-i", f"{start}:1:{path}", "-o", str(self.directory / "doc.pdf")])
            page = int(fields["Page"]) if fields.get("Page", "").isdigit() else None
            rects = []
            if page:
                height = float(fields.get("H", 12))
                rects.append([float(fields.get("h", fields.get("x", 0))),
                              float(fields.get("v", fields.get("y", 12))) - height,
                              float(fields.get("W", 3)), height])
        return {"page": page, "rects_bp": [list(rect) for rect in rects], "resolved_line_range": [start, end],
                "matched_snippet": "\n".join(lines[start - 1:end])[:1200]}

    def inverse(self, page, x, y, rect=None, selected_text=""):
        def distance(node):
            left, top, width, height = node[3]
            dx = max(left - x, 0, x - left - width)
            dy = max(top - y, 0, y - top - height)
            vertical_span = abs(top + height / 2 - y)
            vbox_penalty = 1_000_000 if node[4] == "[" else (500 if node[4] == "(" else 0)
            return vbox_penalty + dx * dx + 2 * dy * dy + vertical_span**2 / 4, width * height

        all_nodes = self.by_page[page]
        tex_nodes = [
            node for node in all_nodes
            if is_content_source(node[1]) and Path(node[1]).is_file()
        ]
        existing_nodes = tex_nodes or [node for node in all_nodes if Path(node[1]).is_file()]
        sources = {}
        if existing_nodes:
            nearest = min(existing_nodes, key=distance)
            _, file, start, _, _ = nearest
            end = start
            raw_dist = distance(nearest)[0] % 500
            confidence = 0.9 if raw_dist < 144 else 0.65
            if selected_text:
                for node in existing_nodes:
                    candidate = sources.get(node[1])
                    if candidate is None or distance(node) < distance(candidate):
                        sources[node[1]] = node
            rect_hit = False
            if rect:
                left, top, width, height = rect
                hits = [
                    node[2]
                    for node in existing_nodes
                    if node[1] == file
                    and node[4] not in "[("
                    and node[3][0] + node[3][2] >= left - 2
                    and node[3][0] <= left + width + 2
                    and node[3][1] + node[3][3] >= top - 2
                    and node[3][1] <= top + height + 2
                ]
                if not hits:
                    hits = [
                        node[2]
                        for node in existing_nodes
                        if node[1] == file
                        and node[4] == "("
                        and node[3][3] < 500
                        and node[3][0] + node[3][2] >= left - 2
                        and node[3][0] <= left + width + 2
                        and node[3][1] + node[3][3] >= top - 2
                        and node[3][1] <= top + height + 2
                    ]
                if hits:
                    start, end = min(hits), max(hits)
                    rect_hit = True
                    confidence = max(confidence, 0.92)
        else:
            rect_hit = False
            fields = self.cli("edit", ["-o", f"{page}:{x}:{y}:{self.directory / 'doc.pdf'}"])
            if not fields.get("Input") or not fields.get("Line", "").isdigit():
                raise ValueError("No source location found for this page")
            file = str((self.source_root / fields["Input"]).resolve())
            start = end = int(fields["Line"])
            confidence = 0.75
        path = Path(file)
        raw = path.read_bytes()
        full_text, encoding_used = decode_source(raw)
        lines = [line.removesuffix("\r") for line in full_text.split("\n")]
        is_tall_box = bool(rect and rect[3] > 22)
        match = locate_text(lines, selected_text, start) if (selected_text and not (rect_hit and is_tall_box)) else None
        if selected_text and path.suffix.lower() == ".bbl" and (not match or match[2] < 1):
            # Generated bibliography can overlap chapter text; disambiguate nearby source files.
            candidates = sorted(sources.values(), key=distance)
            for _, candidate, nearby_line, _, _ in candidates:
                other = Path(candidate)
                if other == path or other.suffix.lower() not in (".tex", ".ltx", ".bib"):
                    continue
                try:
                    other_raw = other.read_bytes()
                except OSError:
                    continue
                other_text, other_encoding = decode_source(other_raw)
                other_lines = [line.removesuffix("\r") for line in other_text.split("\n")]
                refined = locate_text(other_lines, selected_text, nearby_line)
                if refined and (not match or refined[2] > match[2]):
                    path, raw, lines, match = other, other_raw, other_lines, refined
                    full_text, encoding_used = other_text, other_encoding
                    if refined[2] == 1:
                        break
        if match and (path.suffix.lower() != Path(file).suffix.lower() or abs(match[0] - start) <= 8 or not rect_hit):
            start, end, confidence = match
        start, end = expand_tex_construct(lines, start, end)
        line_offsets = [0, *(match.end() for match in re.finditer("\n", full_text))]
        eff_selected = "" if (is_tall_box and end > start) else selected_text
        snippet, ctx_before, ctx_after, span_start, span_end = slice_focused_tex_span(
            full_text, line_offsets, start, end, eff_selected
        )
        rel_p_start, rel_p_end = narrow_phrase_span(snippet, eff_selected)
        phrase_start = span_start + rel_p_start
        phrase_end = span_start + rel_p_end
        return {"file": str(path), "file_uri": path.as_uri(), "line_start": start, "line_end": end,
                "selected_text": selected_text, "tex_snippet": snippet,
                "edit_span": [span_start, span_end],
                "phrase_span": [phrase_start, phrase_end],
                "phrase_tex": full_text[phrase_start:phrase_end],
                "encoding_used": encoding_used,
                "editable": (path.suffix.lower() in (".tex", ".ltx", ".bib")
                             and path.resolve().is_relative_to(self.source_root.resolve())
                             and is_content_source(path.resolve())),
                "context_before": ctx_before,
                "context_after": ctx_after,
                "source_sha256": hashlib.sha256(raw).hexdigest(), "confidence": confidence}
