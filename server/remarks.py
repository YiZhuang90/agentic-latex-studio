"""In-flow % remarks extraction, pdflatex-safe instrumentation, PyMuPDF localization, and anchor insertion."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from .synctex_engine import (
    _MATH_ONLY_ENVS, _format_available_cites, _format_available_labels, _project_files, _strip_tex_comment,
    decode_source, is_content_source, parse_bib_database, parse_document_labels,
)
from .win_proc import retry_file_op


_VERBATIM_ENVS = {"verbatim", "verbatim*", "lstlisting", "minted", "comment"}
_DEFER_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
    "subequations", "split", "cases", "matrix", "pmatrix", "bmatrix", "vmatrix",
    "tabular", "tabular*", "tabularx", "array", "tikzpicture", "pgfpicture",
    "figure", "figure*", "table", "table*", "math", "displaymath",
}
_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")
_DOC_BEGIN_RE = re.compile(r"\\begin\s*\{document\}")
_DOC_END_RE = re.compile(r"\\end\s*\{document\}")
_DECORATIVE_RE = re.compile(r"^[\s%\-=*#_+~.:;/\\|<>!]+$")
_CODE_COMMENT_START_RE = re.compile(
    r"^(?:\\[A-Za-z@]+|\\[\[\]()\\]|[!%-]*\s*!TEX\b|-\*-[^*]+-\*-|[{}&])"
)
_EXCLUDED_FIG_DIRS = {
    ".git", ".hg", ".svn", "exports", "builds", "__pycache__", "node_modules", ".vscode", ".idea",
}
_FIGURE_EXTS = {".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg"}

_LATEX_TEXT_ESCAPES = str.maketrans({
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "&": r"\&",
    "#": r"\#",
    "%": r"\%",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
})


def _find_unescaped_percent(line: str) -> int:
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return i
        i += 1
    return -1


def _has_odd_unescaped_dollars(text: str) -> bool:
    count = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "$":
            if i + 1 < n and text[i + 1] == "$":
                i += 2
                continue
            count += 1
        i += 1
    return (count % 2) == 1


def _is_human_remark(comment_text: str) -> bool:
    cleaned = comment_text.strip()
    if len(cleaned) < 2:
        return False
    if _DECORATIVE_RE.match(cleaned) or re.match(r"^[\-=*#~_]{3,}", cleaned):
        return False
    if _CODE_COMMENT_START_RE.match(cleaned):
        return False
    # Must contain at least one letter or CJK character
    if not re.search(r"[A-Za-z\u4e00-\u9fff\u3400-\u4dbf]", cleaned):
        return False
    return True


def extract_human_remarks(tex_text: str, file_path: str = "") -> list[dict]:
    """Extract meaningful human % remarks inside \\begin{document}...\\end{document}."""
    lines = tex_text.splitlines()
    has_doc_begin = any(
        _DOC_BEGIN_RE.search(_strip_tex_comment(ln)) for ln in lines
    )
    in_document = not has_doc_begin
    verbatim_stack: list[str] = []
    defer_stack: list[str] = []
    remarks: list[dict] = []
    idx = 0

    for line_no, raw_line in enumerate(lines, 1):
        pct = _find_unescaped_percent(raw_line)
        code_before = raw_line[:pct] if pct >= 0 else raw_line

        if not in_document:
            if _DOC_BEGIN_RE.search(code_before):
                in_document = True
            continue

        if _DOC_END_RE.search(code_before):
            break

        # Track verbatim/comment blocks first
        if verbatim_stack:
            for em in _ENV_END_RE.finditer(code_before):
                if em.group(1) == verbatim_stack[-1]:
                    verbatim_stack.pop()
            continue

        begins = [bm.group(1) for bm in _ENV_BEGIN_RE.finditer(code_before)]
        ends = [em.group(1) for em in _ENV_END_RE.finditer(code_before)]

        entered_verbatim = False
        for b in begins:
            if b in _VERBATIM_ENVS:
                verbatim_stack.append(b)
                entered_verbatim = True
            elif b in _DEFER_ENVS:
                defer_stack.append(b)
        if entered_verbatim:
            continue

        in_unsafe_before_end = bool(defer_stack)
        for e_name in ends:
            for pos in range(len(defer_stack) - 1, -1, -1):
                if defer_stack[pos] == e_name:
                    del defer_stack[pos]
                    break

        if pct < 0:
            continue

        raw_comment = raw_line[pct + 1:]
        comment_text = raw_comment.lstrip("% \t").rstrip()
        if not _is_human_remark(comment_text):
            continue

        defer_after = (
            bool(defer_stack)
            or (in_unsafe_before_end and not ends)
            or _has_odd_unescaped_dollars(code_before)
        )
        idx += 1
        remarks.append({
            "idx": idx,
            "id": f"rem_{line_no}_{idx}",
            "file": str(file_path),
            "line": line_no,
            "text": comment_text,
            "is_inline": bool(code_before.strip()),
            "defer_after_env": defer_after,
            "has_non_ascii_fallback": False,
        })

    return remarks


def _escape_latex_text(text: str) -> str:
    return text.translate(_LATEX_TEXT_ESCAPES)


def _format_remark_tex(remark: dict, *, is_unicode_engine: bool) -> str:
    idx = remark["idx"]
    text = remark["text"]
    has_non_ascii = any(ord(ch) > 127 for ch in text)
    use_fallback = (not is_unicode_engine) and has_non_ascii
    remark["has_non_ascii_fallback"] = use_fallback
    if use_fallback:
        remark["search_prefix"] = f"[Note #{idx}]"
        remark["expected_text"] = f"[Note #{idx}]"
        return (
            rf"{{\color[HTML]{{6D28D9}}\sffamily\footnotesize "
            rf"[\textbf{{Note \#{idx}}}]}}"
        )
    escaped = _escape_latex_text(text)
    remark["search_prefix"] = f"[Note #{idx}:"
    remark["expected_text"] = f"[Note #{idx}: {text}]"
    return (
        rf"{{\color[HTML]{{6D28D9}}\sffamily\footnotesize "
        rf"[\textbf{{Note \#{idx}}}: {escaped}]}}"
    )


def instrument_tex_with_remarks(
    tex_text: str,
    *,
    file_path: str = "",
    is_unicode_engine: bool = False,
    first_index: int = 1,
    load_color: bool = False,
) -> tuple[str, list[dict]]:
    """Produce an in-memory instrumented .tex copy rendering human % remarks in-flow (1:1 line count)."""
    remarks = extract_human_remarks(tex_text, file_path=file_path)
    if not remarks and not load_color:
        return tex_text, []

    eol = "\r\n" if "\r\n" in tex_text else "\n"
    trailing_nl = tex_text.endswith("\n")
    lines = tex_text.splitlines()

    doc_begin_idx = -1
    for i, ln in enumerate(lines):
        if _DOC_BEGIN_RE.search(_strip_tex_comment(ln)):
            doc_begin_idx = i
            break

    # Ensure xcolor is loaded on the same line as \begin{document} (preserving 1:1 line count)
    if doc_begin_idx >= 0:
        preamble_clean = "\n".join(_strip_tex_comment(ln) for ln in lines[:doc_begin_idx])
        has_xcolor = bool(
            re.search(r"\\(?:use|Require)package(?:\[[^\]]*\])?\{[^}]*\bxcolor\b[^}]*\}", preamble_clean, re.I)
        )
        if not has_xcolor:
            lines[doc_begin_idx] = _DOC_BEGIN_RE.sub(
                r"\\usepackage{xcolor}\\begin{document}", lines[doc_begin_idx], count=1
            )

    by_line = {r["line"]: r for r in remarks}
    for idx, r in enumerate(remarks, first_index):
        r.update(idx=idx, id=f"rem_{r['line']}_{idx}")
        r["_tex"] = _format_remark_tex(r, is_unicode_engine=is_unicode_engine)

    defer_stack: list[str] = []
    pending_deferred: list[str] = []
    in_document = doc_begin_idx < 0

    for i, raw_line in enumerate(lines):
        line_no = i + 1
        pct = _find_unescaped_percent(raw_line)
        code_before = raw_line[:pct] if pct >= 0 else raw_line

        if not in_document:
            if i == doc_begin_idx:
                in_document = True
            continue
        if _DOC_END_RE.search(code_before):
            if pending_deferred:
                flushed = " ".join(pending_deferred)
                pending_deferred.clear()
                lines[i] = _DOC_END_RE.sub(
                    lambda m, fl=flushed: f"\\par {fl}\\par {m.group(0)}",
                    raw_line,
                    count=1,
                )
            break

        begins = [bm.group(1) for bm in _ENV_BEGIN_RE.finditer(code_before)]
        ends = [em.group(1) for em in _ENV_END_RE.finditer(code_before)]
        for b in begins:
            if b in _DEFER_ENVS:
                defer_stack.append(b)

        was_deferred = bool(defer_stack)
        for e_name in ends:
            for pos in range(len(defer_stack) - 1, -1, -1):
                if defer_stack[pos] == e_name:
                    del defer_stack[pos]
                    break

        rem = by_line.get(line_no)
        current_line = raw_line
        if rem is not None and pct >= 0:
            if rem["defer_after_env"]:
                pending_deferred.append(rem["_tex"])
                current_line = code_before.rstrip(" \t")
            else:
                if code_before.strip():
                    current_line = f"{code_before.rstrip()} {rem['_tex']}"
                else:
                    current_line = rem["_tex"]

        # Flush deferred remarks right after leaving the enclosing unsafe environment
        if was_deferred and not defer_stack and pending_deferred:
            flushed = " ".join(pending_deferred)
            pending_deferred.clear()
            current_line = f"{current_line} {flushed}" if current_line.strip() else flushed

        lines[i] = current_line

    for r in remarks:
        r.pop("_tex", None)

    out = eol.join(lines)
    if trailing_nl:
        out += eol
    return out, remarks


def locate_turbo_remarks(lines, remarks, page):
    """Project note markers from the live glyph geometry, including wrapped note text."""
    text = "\n".join(line["text"] for line in lines)
    by_idx = {remark["idx"]: remark for remark in remarks}
    located = []
    for match in re.finditer(r"\[Note\s*#(\d+)\s*[:\]]", text):
        remark = by_idx.get(int(match[1]))
        if not remark:
            continue
        end = match.end()
        # The fallback marker ends at ]. A full marker has as many closing brackets
        # as its source text plus the one added by the instrumenter.
        if match[0].endswith(":"):
            for _ in range(remark["text"].count("]") + 1):
                close = text.find("]", end)
                if close < 0:
                    break
                end = close + 1
        offset, rects = 0, []
        for line in lines:
            size = len(line["text"])
            a, b = max(0, match.start() - offset), min(size, end - offset)
            if a < b:
                xs = line["char_xs_bp"]
                rects.append([xs[a], line["y0_bp"], xs[b], line["y1_bp"]])
            offset += size + 1
            if offset >= end:
                break
        if rects:
            located.append({**remark, "page": page, "rects_bp": rects, "union_box_bp": _union_box(rects)})
    return located


def _group_word_boxes_by_line(boxes: list[tuple[float, float, float, float]]) -> list[list[float]]:
    if not boxes:
        return []
    ordered = sorted(boxes, key=lambda b: (round(b[1], 1), b[0]))
    lines: list[list[float]] = []
    for x0, y0, x1, y1 in ordered:
        if lines and abs(y0 - lines[-1][1]) <= max(4.0, (lines[-1][3] - lines[-1][1]) * 0.55):
            lines[-1][0] = min(lines[-1][0], x0)
            lines[-1][1] = min(lines[-1][1], y0)
            lines[-1][2] = max(lines[-1][2], x1)
            lines[-1][3] = max(lines[-1][3], y1)
        else:
            lines.append([x0, y0, x1, y1])
    return [[round(v, 2) for v in rect] for rect in lines]


def _union_box(rects: list[list[float]]) -> list[float]:
    if not rects:
        return [0.0, 0.0, 0.0, 0.0]
    return [
        round(min(r[0] for r in rects), 2),
        round(min(r[1] for r in rects), 2),
        round(max(r[2] for r in rects), 2),
        round(max(r[3] for r in rects), 2),
    ]


def _find_remark_rects_on_page(page, remark: dict) -> list[list[float]]:
    idx = remark["idx"]
    if remark.get("has_non_ascii_fallback"):
        hits = page.search_for(f"[Note #{idx}]")
        if not hits:
            return []
        return _group_word_boxes_by_line([(r.x0, r.y0, r.x1, r.y1) for r in hits[:2]])

    prefix = f"[Note #{idx}:"
    prefix_hits = page.search_for(prefix)
    if not prefix_hits:
        return []
    anchor = prefix_hits[0]

    words = page.get_text("words")  # (x0, y0, x1, y1, text, block_no, line_no, word_no)
    if not words:
        return [[round(anchor.x0, 2), round(anchor.y0, 2), round(anchor.x1, 2), round(anchor.y1, 2)]]

    # Locate the starting word matching the search_for anchor
    start_i = None
    best_dist = 1e9
    for i, w in enumerate(words):
        wx0, wy0, wx1, wy1, wtxt = w[:5]
        if "[Note" in wtxt or f"#{idx}:" in wtxt:
            dist = abs(wx0 - anchor.x0) + abs(wy0 - anchor.y0)
            if dist < best_dist and dist < 24.0:
                best_dist = dist
                start_i = i
    if start_i is None:
        return [[round(anchor.x0, 2), round(anchor.y0, 2), round(anchor.x1, 2), round(anchor.y1, 2)]]

    # If start_i landed on "#k:" and previous word is "[Note", step back 1
    if start_i > 0 and "[Note" in words[start_i - 1][4] and "[Note" not in words[start_i][4]:
        start_i -= 1

    expected_words = len(remark.get("text", "").split())
    max_words = max(6, expected_words + 16)
    collected = []
    bracket_depth = 0
    for j in range(start_i, min(len(words), start_i + max_words)):
        wx0, wy0, wx1, wy1, wtxt = words[j][:5]
        collected.append((wx0, wy0, wx1, wy1))
        bracket_depth += wtxt.count("[") - wtxt.count("]")
        if j > start_i and bracket_depth <= 0 and "]" in wtxt:
            break

    return _group_word_boxes_by_line(collected)


def locate_rendered_remarks(
    pdf_source: Path | bytes,
    remarks: list[dict],
    synctex_index=None,
) -> list[dict]:
    """Find exact per-line 72-DPI top-left bp bounding boxes for each rendered [Note #k] remark."""
    if not remarks:
        return []
    import pymupdf as fitz

    if isinstance(pdf_source, (bytes, bytearray)):
        doc = fitz.open(stream=bytes(pdf_source), filetype="pdf")
    else:
        doc = fitz.open(str(pdf_source))

    located: list[dict] = []
    try:
        page_count = len(doc)
        for rem in remarks:
            hint_page = None
            if synctex_index is not None:
                try:
                    fwd = synctex_index.forward(None, rem["line"], None)
                    if fwd and fwd.get("page") and 1 <= fwd["page"] <= page_count:
                        hint_page = int(fwd["page"])
                except Exception:
                    hint_page = None

            page_order = list(range(1, page_count + 1))
            if hint_page is not None:
                page_order.remove(hint_page)
                page_order.insert(0, hint_page)

            matched_page = None
            matched_rects: list[list[float]] = []
            for pno in page_order:
                rects = _find_remark_rects_on_page(doc[pno - 1], rem)
                if rects:
                    matched_page = pno
                    matched_rects = rects
                    break

            if matched_page is not None and matched_rects:
                located.append({
                    "id": rem["id"],
                    "file": rem["file"],
                    "line": rem["line"],
                    "text": rem["text"],
                    "page": matched_page,
                    "rects_bp": matched_rects,
                    "union_box_bp": _union_box(matched_rects),
                    "has_non_ascii_fallback": bool(rem.get("has_non_ascii_fallback")),
                })
    finally:
        doc.close()
    return located


def _atomic_write_text(path: Path, text: str, encoding: str):
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".latex-studio-rem-{os.getpid()}-", suffix=".tmp", delete=False
    ) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(text.encode(encoding))
        retry_file_op(lambda: os.replace(tmp, path))
    finally:
        tmp.unlink(missing_ok=True)


def update_remark_in_tex(tex_path: Path, line: int, new_text: str) -> str:
    """Update the % remark on 1-based line (or delete if new_text is empty)."""
    path = Path(tex_path).resolve()
    updated, encoding = decode_source(edit_remark_bytes(retry_file_op(path.read_bytes), line, new_text))
    _atomic_write_text(path, updated, encoding)
    return updated


def delete_remark_in_tex(tex_path: Path, line: int) -> str:
    """Delete the % remark on 1-based line (drops standalone line or strips inline % suffix)."""
    return update_remark_in_tex(tex_path, line, "")


def edit_remark_bytes(raw: bytes, line: int, new_text: str) -> bytes:
    cleaned = " ".join((new_text or "").splitlines()).strip()
    text, encoding = decode_source(raw)
    eol = "\r\n" if "\r\n" in text else "\n"
    trailing_nl = text.endswith("\n")
    lines = text.splitlines()
    if not 1 <= line <= len(lines):
        raise ValueError(f"备注行号超出范围：{line}")
    target_line = lines[line - 1]
    pct = _find_unescaped_percent(target_line)
    if pct < 0:
        raise ValueError(f"第 {line} 行未找到 % 备注")
    code_before = target_line[:pct]
    if cleaned:
        prefix = code_before.rstrip(" \t") + " " if code_before.strip() else code_before
        lines[line - 1] = f"{prefix}% {cleaned}"
    elif code_before.strip():
        lines[line - 1] = code_before.rstrip(" \t")
    else:
        del lines[line - 1]
    updated = eol.join(lines) + (eol if trailing_nl and lines else "")
    return updated.encode(encoding)


def list_project_figures(project_root: Path, main_tex_path: Path | None = None) -> list[str]:
    """Return sorted relative POSIX paths of image/PDF figure assets inside project_root."""
    root = Path(project_root).resolve()
    main_pdf_key = (
        os.path.normcase(str(Path(main_tex_path).resolve().with_suffix(".pdf")))
        if main_tex_path
        else ""
    )
    found = []
    try:
        for entry in root.rglob("*"):
            if not entry.is_file():
                continue
            rel = entry.relative_to(root)
            if any(part.lower() in _EXCLUDED_FIG_DIRS for part in rel.parts[:-1]):
                continue
            if entry.suffix.lower() not in _FIGURE_EXTS:
                continue
            if entry.name.lower().endswith("-eps-converted-to.pdf"):
                continue
            if main_pdf_key and os.path.normcase(str(entry.resolve())) == main_pdf_key:
                continue
            found.append(rel.as_posix())
    except OSError:
        pass
    found.sort(key=lambda s: (0 if s.lower().startswith("figures/") else 1, s.lower()))
    return found


def pick_open_file(initial_dir: Path, title: str, filetypes: list[tuple[str, str]]) -> str:
    """Open the native file picker in a DPI-aware subprocess."""
    script = """import ctypes, json, sys
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
import tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
try:
    root.iconbitmap("")
except Exception:
    pass
try:
    root.attributes("-topmost", True)
except Exception:
    pass
chosen = filedialog.askopenfilename(
    initialdir=sys.argv[1], title=sys.argv[2], filetypes=json.loads(sys.argv[3]),
)
sys.stdout.buffer.write((chosen or "").encode("utf-8"))
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, str(initial_dir), title, json.dumps(filetypes)],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.CalledProcessError as exc:
        raise ValueError((exc.stderr or b"").decode("utf-8", errors="replace").strip() or str(exc)) from exc
    return result.stdout.decode("utf-8").strip()


def import_figure_dialog(project_root: Path, main_tex_path: Path | None = None) -> dict:
    """Open OS file picker for image/PDF and copy chosen file into <project_root>/figures/."""
    root = Path(project_root).resolve()
    try:
        chosen = pick_open_file(
            root, "导入图像文件",
            [("图像与 PDF 文件", "*.pdf *.png *.jpg *.jpeg *.eps *.svg"), ("所有文件", "*.*")],
        )
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return {"imported_path": "", "error": str(exc) or type(exc).__name__,
                "available_figures": list_project_figures(root, main_tex_path)}

    if not chosen:
        return {"imported_path": "", "cancelled": True,
                "available_figures": list_project_figures(root, main_tex_path)}

    src = Path(chosen).expanduser().resolve()
    if not src.is_file():
        return {"imported_path": "", "error": "所选文件不存在",
                "available_figures": list_project_figures(root, main_tex_path)}

    # If already inside project_root, return relative path directly without duplicating
    if src.is_relative_to(root):
        rel_existing = src.relative_to(root).as_posix()
        return {"imported_path": rel_existing, "available_figures": list_project_figures(root, main_tex_path)}

    ext = src.suffix.lower()
    if ext not in _FIGURE_EXTS:
        return {"imported_path": "", "error": f"不支持的图像格式：{ext}",
                "available_figures": list_project_figures(root, main_tex_path)}

    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", src.stem).strip("._-") or "figure"
    figs_dir = root / "figures"
    figs_dir.mkdir(parents=True, exist_ok=True)
    dest = figs_dir / f"{safe_stem}{ext}"
    counter = 2
    while dest.exists():
        try:
            if hashlib.sha256(dest.read_bytes()).digest() == hashlib.sha256(src.read_bytes()).digest():
                break
        except OSError:
            pass
        dest = figs_dir / f"{safe_stem}_{counter}{ext}"
        counter += 1
    if not dest.exists():
        shutil.copy2(src, dest)
    return {
        "imported_path": dest.relative_to(root).as_posix(),
        "available_figures": list_project_figures(root, main_tex_path),
    }


def _clean_preview_text(raw: str) -> str:
    txt = _strip_tex_comment(raw)
    txt = re.sub(r"\\(?:cite\w*|ref|eqref|label)\*?\{[^{}]*\}", "", txt)
    txt = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", "", txt)
    txt = re.sub(r"[{}$~]", " ", txt)
    return " ".join(txt.split())


def _compute_block_after_line(lines: list[str], start_line: int) -> int:
    """Find the 1-based line at the end of the current paragraph or enclosing block."""
    n = len(lines)
    idx = max(0, min(n - 1, start_line - 1))
    # Track if we are inside a float/equation env; if so advance to its \end{...}
    env_stack = []
    for k in range(idx + 1):
        clean = _strip_tex_comment(lines[k])
        for bm in _ENV_BEGIN_RE.finditer(clean):
            if bm.group(1) != "document":
                env_stack.append(bm.group(1))
        for em in _ENV_END_RE.finditer(clean):
            for p in range(len(env_stack) - 1, -1, -1):
                if env_stack[p] == em.group(1):
                    del env_stack[p]
                    break
    if env_stack:
        target_env = env_stack[-1]
        for k in range(idx, n):
            clean = _strip_tex_comment(lines[k])
            if re.search(rf"\\end\s*\{{{re.escape(target_env)}\}}", clean):
                return k + 1
    # Otherwise advance to end of current paragraph (stop before blank line or structural command)
    cur = idx
    while cur + 1 < n:
        nxt = lines[cur + 1]
        stripped = nxt.strip()
        if not stripped or _DOC_END_RE.search(stripped):
            break
        if re.match(r"^\\(?:section|subsection|subsubsection|chapter|paragraph|begin\{|end\{)", stripped):
            break
        cur += 1
    return cur + 1


def resolve_insert_anchor_info(
    snapshot,
    page: int,
    x_bp: float,
    y_bp: float,
    selected_text: str,
    project_root: Path,
    main_tex_path: Path,
    *,
    caret_file: str | None = None,
    caret_offset: int | None = None,
    source_sha256: str | None = None,
    source_overrides=None,
    live_word=None,
    context_before="",
    context_after="",
) -> dict:
    """Resolve right-click PDF coordinates to a source-free insertion anchor."""
    live = {}
    if source_overrides:
        live["source_overrides"] = source_overrides
    if live_word is not None:
        live["live_word"] = live_word
    if context_before or context_after:
        live.update(context_before=context_before, context_after=context_after)
    inv = snapshot.inverse(page, x_bp, y_bp, None, selected_text or "", **live)
    root = Path(project_root).resolve()
    main_path = Path(main_tex_path).resolve()

    raw_file = Path(inv["file"]).resolve()
    if caret_file is not None:
        target_file = Path(caret_file).resolve()
        if (
            not target_file.is_relative_to(root)
            or not target_file.is_file()
            or target_file.suffix.lower() not in (".tex", ".ltx")
            or not is_content_source(target_file)
        ):
            raise ValueError("只能向项目内的 LaTeX 源码文件插入内容")
    elif not raw_file.is_relative_to(root) or not raw_file.is_file():
        # Notes/diff temp source -> map cleanly back to the real main_tex_path
        target_file = main_path
    else:
        target_file = raw_file

    line = max(1, int(inv.get("line_start") or 1))
    raw = (source_overrides[target_file] if source_overrides and target_file in source_overrides
           else retry_file_op(target_file.read_bytes))
    full_text, _ = decode_source(raw)
    lines = full_text.splitlines()
    if lines:
        line = min(line, len(lines))

    inline_offset = None
    if caret_file is not None:
        if not source_sha256 or hashlib.sha256(raw).hexdigest() != source_sha256:
            raise ValueError("源码文件已在外部发生变动，请重新定位插入位置")
        if caret_offset is None or not 0 <= caret_offset <= len(full_text):
            raise ValueError("插入位置超出源码范围")
        inline_offset = caret_offset

    # Inline offset: prefer phrase_span end when valid inside target_file
    p_span = inv.get("phrase_span")
    if (
        inline_offset is None
        and raw_file == target_file
        and isinstance(p_span, list)
        and len(p_span) == 2
        and 0 <= p_span[1] <= len(full_text)
    ):
        inline_offset = int(p_span[1])

    if inline_offset is not None:
        line = min(max(1, len(lines)), 1 + len(re.findall(r"\r\n?|\n", full_text[:inline_offset])))
    else:
        # Compute end of target line (before any inline % comment)
        offsets = [0]
        for ln in full_text.splitlines(keepends=True):
            offsets.append(offsets[-1] + len(ln))
        line_start_off = offsets[min(line - 1, len(offsets) - 1)]
        line_str = lines[line - 1] if lines else ""
        pct = _find_unescaped_percent(line_str)
        code_part = line_str[:pct] if pct >= 0 else line_str
        inline_offset = line_start_off + len(code_part.rstrip(" \t"))

    block_after_line = _compute_block_after_line(lines, line) if lines else 1

    # Build source-free human-readable preview hint (NEVER exposes filename or line number)
    preview_src = (selected_text or "").strip()
    if not preview_src:
        tail_chunk = full_text[max(0, inline_offset - 48):inline_offset]
        preview_src = _clean_preview_text(tail_chunk)
    if not preview_src and lines:
        preview_src = _clean_preview_text(lines[line - 1])
    if len(preview_src) > 22:
        preview_src = "…" + preview_src[-20:].lstrip()
    anchor_preview = f"“{preview_src}” 后" if preview_src else "当前段落后"

    project_tex = list(_project_files(root, {".tex", ".ltx"}))
    index = getattr(snapshot, "index", None)
    directory = getattr(index, "directory", None)
    bib_map = parse_bib_database(root, directory, main_tex=main_path, project_tex=project_tex,
                                 source_overrides=source_overrides)
    label_map = parse_document_labels(root, directory, main_tex=main_path, project_tex=project_tex,
                                      source_overrides=source_overrides)

    return {
        "file": str(target_file),
        "line": line,
        "anchor_preview": anchor_preview,
        "inline_char_offset": inline_offset,
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "block_after_line": block_after_line,
        "available_cites": _format_available_cites(bib_map, limit=len(bib_map)),
        "available_labels": _format_available_labels(label_map, limit=len(label_map)),
        "math_macros": inv.get("math_macros") or {},
        "available_figures": list_project_figures(root, main_path),
    }


def _with_graphicx(text: str) -> str:
    doc_m = re.search(r"(?m)^(?![ \t]*%)[^\r\n]*\\begin\s*\{document\}", text)
    if not doc_m:
        return text
    preamble_clean = "\n".join(_strip_tex_comment(ln) for ln in text[:doc_m.start()].splitlines())
    if re.search(r"\\(?:use|Require)package(?:\[[^\]]*\])?\{[^}]*\bgraphicx\b[^}]*\}", preamble_clean, re.I):
        return text
    eol = "\r\n" if "\r\n" in text else "\n"
    insert_pos = doc_m.start()
    block = r"\usepackage{graphicx}" + eol
    if insert_pos > 0 and text[insert_pos - 1] not in ("\n", "\r"):
        block = eol + block
    return text[:insert_pos] + block + text[insert_pos:]


def _format_inline_payload(insert_kind: str, payload) -> str:
    if isinstance(payload, str):
        val = payload.strip()
        if insert_kind == "inline_math" and val and not (val.startswith("$") or val.startswith(r"\(")):
            return f"${val}$"
        return val
    if not isinstance(payload, dict):
        raise ValueError("插入参数 payload 无效")

    if insert_kind == "cite":
        if isinstance(payload.get("tex"), str) and payload["tex"].strip():
            return payload["tex"].strip()
        cmd = str(payload.get("command") or "citep").strip().lstrip("\\")
        keys = payload.get("keys") or ([payload["key"]] if payload.get("key") else [])
        keys_clean = [str(k).strip() for k in keys if str(k).strip()]
        if not keys_clean:
            raise ValueError("请选择至少一条文献引文")
        return f"\\{cmd}{{{','.join(keys_clean)}}}"

    if insert_kind == "ref":
        if isinstance(payload.get("tex"), str) and payload["tex"].strip():
            return payload["tex"].strip()
        key = str(payload.get("key") or "").strip()
        if not key:
            raise ValueError("请选择交叉引用目标标签")
        cmd = str(payload.get("command") or "ref").strip().lstrip("\\")
        prefix = str(payload.get("prefix") or "")
        return f"{prefix}\\{cmd}{{{key}}}"

    if insert_kind == "inline_math":
        raw_math = str(payload.get("tex") or payload.get("latex") or "").strip()
        if not raw_math:
            raise ValueError("请输入公式内容")
        if raw_math.startswith("$") or raw_math.startswith(r"\("):
            return raw_math
        return f"${raw_math}$"

    raise ValueError(f"不支持的行内插入类型：{insert_kind}")


def plan_insert_at_anchor(
    target_file: Path,
    main_tex_path: Path,
    project_root: Path,
    *,
    line: int,
    insert_kind: str,
    payload,
    inline_char_offset: int | None = None,
    block_after_line: int | None = None,
    source_overrides=None,
) -> dict[Path, bytes]:
    """Return the source buffers changed by an anchored insertion."""
    root = Path(project_root).resolve()
    target = Path(target_file).resolve()
    main_path = Path(main_tex_path).resolve()
    if (
        not target.is_relative_to(root)
        or not target.is_file()
        or target.suffix.lower() not in (".tex", ".ltx")
        or not is_content_source(target)
    ):
        raise ValueError("只能向项目内的 LaTeX 源码文件插入内容")

    overrides = source_overrides or {}
    raw = overrides[target] if target in overrides else retry_file_op(target.read_bytes)
    text, encoding = decode_source(raw)
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines()

    # A live caret can be inside a word. Split blocks at its nearest word edge.
    split = None
    if insert_kind in ("remark", "display_math") and inline_char_offset is not None and 0 < inline_char_offset < len(text):
        pos = inline_char_offset
        start = text.rfind("\n", 0, pos) + 1
        end = text.find("\n", pos)
        end = len(text) if end < 0 else end
        row = text[start:end].rstrip("\r")
        code_end = start + len(_strip_tex_comment(row).rstrip())
        if start < pos < code_end:
            if re.match(r"\w\w", text[pos - 1:pos + 1]):
                left = re.search(r"\w+$", text[start:pos]).start() + start
                right = pos + re.match(r"\w+", text[pos:code_end]).end()
                pos = left if pos - left < right - pos else right
            if text[start:pos].strip() and text[pos:code_end].strip():
                split = (text[:pos].rstrip(" \t"), text[pos:].lstrip(" \t"))

    if insert_kind == "remark":
        rem_text = payload.get("text", "") if isinstance(payload, dict) else str(payload or "")
        cleaned = " ".join(str(rem_text).splitlines()).strip()
        if not cleaned:
            raise ValueError("请输入备注内容")
        if split:
            return {target: eol.join((split[0], f"% {cleaned}", split[1])).encode(encoding)}
        ins_line = max(1, min(len(lines), int(line))) if lines else 1
        lines.insert(ins_line, f"% {cleaned}")
        updated = eol.join(lines) + eol
        return {target: updated.encode(encoding)}

    if insert_kind in ("cite", "ref", "inline_math"):
        snippet = _format_inline_payload(insert_kind, payload)
        pos = inline_char_offset
        if pos is None or not (0 <= pos <= len(text)):
            offsets = [0]
            for ln in text.splitlines(keepends=True):
                offsets.append(offsets[-1] + len(ln))
            ln_idx = max(0, min(len(lines) - 1, int(line) - 1)) if lines else 0
            line_str = lines[ln_idx] if lines else ""
            pct = _find_unescaped_percent(line_str)
            code_part = line_str[:pct] if pct >= 0 else line_str
            pos = offsets[ln_idx] + len(code_part.rstrip(" \t"))
        before = text[:pos]
        after = text[pos:]
        need_lead_space = bool(before and re.search(r"[A-Za-z0-9)\]}.,;:]$", before)) and not snippet.startswith((" ", "~"))
        need_trail_space = bool(after and re.match(r"^[A-Za-z0-9(\\$]", after))
        inserted = (" " if need_lead_space else "") + snippet + (" " if need_trail_space else "")
        updated = before + inserted + after
        return {target: updated.encode(encoding)}

    if insert_kind == "display_math":
        env = "equation"
        if isinstance(payload, dict):
            body = str(payload.get("tex") or payload.get("latex") or "")
            label = str(payload.get("label") or "").strip()
            env = payload.get("math_env") or env
            if not isinstance(env, str) or env not in _MATH_ONLY_ENVS:
                raise ValueError("不支持的独立公式环境")
            if "math_env" not in payload:
                body = body.strip()
        else:
            body = str(payload or "").strip()
            label = ""
        if not body.strip():
            raise ValueError("请输入独立公式内容")
        # Strip outer $ / $$ / \[ \] if present
        if body.startswith("$$") and body.endswith("$$") and len(body) > 4:
            body = body[2:-2].strip()
        elif body.startswith("$") and body.endswith("$") and len(body) > 2:
            body = body[1:-1].strip()
        elif body.startswith(r"\[") and body.endswith(r"\]") and len(body) > 4:
            body = body[2:-2].strip()
        block_lines = [rf"\begin{{{env}}}", f"  {body}"]
        if label:
            block_lines.append(f"  \\label{{{label}}}")
        block_lines.append(rf"\end{{{env}}}")
        if split:
            return {target: eol.join((split[0], *block_lines, split[1])).encode(encoding)}
        ins_after = max(1, min(len(lines), int(block_after_line or line))) if lines else 0
        lines[ins_after:ins_after] = ["", *block_lines, ""]
        updated = eol.join(lines) + eol
        return {target: updated.encode(encoding)}

    if insert_kind == "figure":
        if not isinstance(payload, dict):
            raise ValueError("插入图像需要提供图像路径与参数")
        fig_path = str(payload.get("path") or payload.get("figure_path") or payload.get("file") or "").strip()
        if not fig_path:
            raise ValueError("请选择或导入图像文件")
        width = str(payload.get("width") or r"0.8\textwidth").strip()
        caption = str(payload.get("caption") or "").strip()
        label = str(payload.get("label") or "").strip()
        block_lines = [
            "",
            r"\begin{figure}[htbp]",
            r"  \centering",
            f"  \\includegraphics[width={width}]{{{fig_path}}}",
        ]
        if caption:
            block_lines.append(f"  \\caption{{{caption}}}")
        if label:
            block_lines.append(f"  \\label{{{label}}}")
        block_lines.extend([r"\end{figure}", ""])
        ins_after = max(1, min(len(lines), int(block_after_line or line))) if lines else 0
        lines[ins_after:ins_after] = block_lines
        updated = eol.join(lines) + eol
        if main_path == target:
            return {target: _with_graphicx(updated).encode(encoding)}
        main_raw = overrides[main_path] if main_path in overrides else retry_file_op(main_path.read_bytes)
        main_text, main_encoding = decode_source(main_raw)
        changes = {target: updated.encode(encoding)}
        with_graphicx = _with_graphicx(main_text)
        if with_graphicx != main_text:
            changes[main_path] = with_graphicx.encode(main_encoding)
        return changes

    raise ValueError(f"不支持的插入类型：{insert_kind}")


def insert_at_anchor_in_tex(target_file, main_tex_path, project_root, **kwargs) -> Path:
    for path, content in plan_insert_at_anchor(target_file, main_tex_path, project_root, **kwargs).items():
        text, encoding = decode_source(content)
        _atomic_write_text(path, text, encoding)
    return Path(target_file).resolve()
