"""Academic LaTeX export helpers: PDF, Diff PDF, arXiv/Journal ZIP, and Source ZIP."""
from datetime import datetime
from difflib import SequenceMatcher
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from .compiler import probe
from .log_parser import recorder_files
from .remarks import extract_human_remarks
from .renderer import MUPDF_LOCK
from .synctex_engine import SyncIndex, _scan_balanced_group, _strip_tex_comment, decode_source, normalize
from .win_proc import retry_file_op, run_tool


_EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "exports", "__pycache__", "node_modules", ".vscode", ".idea",
}
_EXCLUDED_FILES = {".latex-studio.json", ".ds_store", "thumbs.db"}
_BUILD_ARTIFACT_EXTS = {
    ".aux", ".log", ".out", ".fls", ".fdb_latexmk", ".synctex", ".gz",
    ".toc", ".lof", ".lot", ".nav", ".snm", ".vrb", ".blg", ".bcf",
    ".dvi", ".xdv", ".fmt", ".tmp", ".idx", ".ilg", ".ind", ".glo", ".gls",
}
_IMAGE_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg", ".tif", ".tiff", ".mps")
_SOURCE_ZIP_EXTS = {
    ".tex", ".ltx", ".bib", ".bst", ".cls", ".sty", ".def", ".clo", ".cfg",
    ".pdf", ".png", ".jpg", ".jpeg", ".eps", ".svg", ".tif", ".tiff", ".mps",
    ".csv", ".dat", ".txt",
}
_MODE_META = {
    "pdf": ("clean", ".pdf"),
    "diff_pdf": ("diff", ".pdf"),
    "arxiv_zip": ("arxiv", ".zip"),
    "source_zip": ("source", ".zip"),
}

_NOTE_CMD_RE = re.compile(r"\\note\s*\{")
_NOTE_DEF_PREFIX_RE = re.compile(
    r"(?:\\(?:re|provide)?(?:new)?command\*?\s*\{?\s*|\\def\s*)$"
)
_DOCCLASS_OPTS_RE = re.compile(
    r"(?m)^(?P<indent>[ \t]*)(?P<cmd>\\documentclass)\s*\[(?P<opts>[^\]]*)\](?P<rest>\s*\{[^{}]+\})"
)
_USEPKG_LINENO_RE = re.compile(
    r"(?m)^(?P<indent>[ \t]*)\\usepackage(?:\[[^\]]*\])?\{(?P<pkgs>[^{}]*\blineno\b[^{}]*)\}[ \t]*(?:\r?\n|$)"
)
_LINENUMBERS_LINE_RE = re.compile(
    r"(?m)^[ \t]*\\(?:pagewise|running|switch|modulo)?linenumbers(?:\[[^\]]*\])?[ \t]*(?:%[^\r\n]*)?(?:\r?\n|$)"
)
_INPUT_CMD_RE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
_GRAPHICS_CMD_RE = re.compile(
    r"\\(?:includegraphics|overpic)\*?(?:\[[^\]]*\])*\s*\{([^{}]+)\}"
)
_GRAPHICS_PATH_RE = re.compile(r"\\graphicspath\s*\{")
_BIB_CMD_RE = re.compile(r"\\bibliography\s*\{([^{}]+)\}|\\addbibresource(?:\[[^\]]*\])?\s*\{([^{}]+)\}")
_BIBSTYLE_RE = re.compile(r"\\bibliographystyle\s*\{([^{}]+)\}")
_DOCCLASS_NAME_RE = re.compile(r"\\documentclass(?:\[[^\]]*\])?\s*\{([^{}]+)\}")


def _is_commented_at(text: str, pos: int) -> bool:
    line_start = text.rfind("\n", 0, pos) + 1
    i = line_start
    while i < pos:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return True
        i += 1
    return False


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


def strip_note_macros(text: str) -> str:
    """Brace-balanced removal of \\note{...} usages while preserving macro definitions."""
    out = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _NOTE_CMD_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        start = m.start()
        if _is_commented_at(text, start):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        line_start = text.rfind("\n", 0, start) + 1
        prefix_on_line = text[line_start:start]
        if _NOTE_DEF_PREFIX_RE.search(prefix_on_line):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        open_brace = m.end() - 1
        end = _scan_balanced_group(text, open_brace, "{", "}")
        before = text[pos:start]
        after_next = text[end:end + 1]
        # Cleanly collapse spaces around removed \note{...}
        if before.endswith(" ") and after_next in (" ", "\t", ".", ",", ";", ":", "!", "?", ")", "]"):
            before = before[:-1]
        elif before.endswith((" ", "\t")) and (end == n or after_next in ("\r", "\n")):
            before = before.rstrip(" \t")
        out.append(before)
        pos = end
    result = "".join(out)
    # Collapse residual double spaces inside prose lines without touching indentation
    result = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", result)
    return result


def strip_lineno_options(text: str) -> str:
    """Remove lineno from \\documentclass[...], \\usepackage{lineno}, and \\linenumbers."""
    def _clean_docclass(m: re.Match) -> str:
        if _is_commented_at(text, m.start("cmd")):
            return m.group(0)
        opts = [o.strip() for o in m.group("opts").split(",") if o.strip()]
        kept = [o for o in opts if not re.match(r"^lineno(?:\s*=.*)?$", o, re.I)]
        if kept:
            return f"{m.group('indent')}{m.group('cmd')}[{','.join(kept)}]{m.group('rest')}"
        return f"{m.group('indent')}{m.group('cmd')}{m.group('rest')}"

    def _clean_usepkg(m: re.Match) -> str:
        if _is_commented_at(text, m.start()):
            return m.group(0)
        pkgs = [p.strip() for p in m.group("pkgs").split(",") if p.strip()]
        kept = [p for p in pkgs if p.lower() != "lineno"]
        if not kept:
            return ""
        eol = "\r\n" if m.group(0).endswith("\r\n") else ("\n" if m.group(0).endswith("\n") else "")
        return f"{m.group('indent')}\\usepackage{{{','.join(kept)}}}{eol}"

    cleaned = _DOCCLASS_OPTS_RE.sub(_clean_docclass, text)
    cleaned = _USEPKG_LINENO_RE.sub(_clean_usepkg, cleaned)
    cleaned = _LINENUMBERS_LINE_RE.sub("", cleaned)
    return cleaned


def strip_tex_comments(text: str) -> str:
    """Remove pure comment lines and inline unescaped % comments while preserving \\%."""
    eol = "\r\n" if "\r\n" in text else "\n"
    trailing_nl = text.endswith("\n")
    kept_lines = []
    for raw_line in text.splitlines():
        if re.match(r"^[ \t]*%", raw_line):
            continue
        pct = _find_unescaped_percent(raw_line)
        if pct >= 0:
            prefix = raw_line[:pct]
            # Preserve bare TeX macro line-continuation % immediately after { } \ or #1
            if prefix and prefix[-1] in ("{", "}", "\\") or re.search(r"#\d$", prefix):
                kept_lines.append(prefix + "%")
            else:
                kept_lines.append(prefix.rstrip(" \t"))
        else:
            kept_lines.append(raw_line)
    out = eol.join(kept_lines)
    if trailing_nl and out and not out.endswith(eol):
        out += eol
    return out


def _resolve_tex_include(target_name: str, current_dir: Path, source_root: Path) -> Path | None:
    cleaned = target_name.strip().strip('"').strip("'")
    if not cleaned:
        return None
    for base in (current_dir, source_root):
        cand = base / cleaned
        if cand.suffix == "":
            cand = cand.with_suffix(".tex")
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if resolved.is_file() and resolved.is_relative_to(source_root):
            return resolved
    return None


def flatten_tex_inputs(main_tex_path: Path, source_root: Path, visited=None) -> str:
    """Recursively inline \\input{...} and \\include{...} residing inside source_root."""
    root = Path(source_root).resolve()
    current = Path(main_tex_path).resolve()
    seen = set(visited or ())
    key = os.path.normcase(str(current))
    if key in seen:
        return ""
    seen.add(key)

    text, _ = decode_source(retry_file_op(current.read_bytes))
    out = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _INPUT_CMD_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        if _is_commented_at(text, m.start()):
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        included = _resolve_tex_include(m.group(1), current.parent, root)
        if included is None:
            out.append(text[pos:m.end()])
            pos = m.end()
            continue
        out.append(text[pos:m.start()])
        inlined = flatten_tex_inputs(included, root, visited=seen)
        out.append(inlined)
        pos = m.end()
    return "".join(out)


def _collect_tex_tree(main_tex_path: Path, project_root: Path) -> list[Path]:
    root = project_root.resolve()
    ordered = []
    seen = set()

    def visit(path: Path):
        resolved = path.resolve()
        key = os.path.normcase(str(resolved))
        if key in seen or not resolved.is_file() or not resolved.is_relative_to(root):
            return
        seen.add(key)
        ordered.append(resolved)
        try:
            text, _ = decode_source(retry_file_op(resolved.read_bytes))
        except OSError:
            return
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _INPUT_CMD_RE.finditer(clean):
                target = _resolve_tex_include(m.group(1), resolved.parent, root)
                if target is not None:
                    visit(target)

    visit(main_tex_path)
    return ordered


def _is_excluded_rel(rel_parts: tuple[str, ...]) -> bool:
    if not rel_parts:
        return True
    for part in rel_parts[:-1]:
        if part.lower() in _EXCLUDED_DIRS:
            return True
    fname = rel_parts[-1].lower()
    if fname in _EXCLUDED_FILES or fname.endswith(".synctex.gz"):
        return True
    if Path(fname).suffix.lower() in _BUILD_ARTIFACT_EXTS:
        return True
    return False


def _parse_graphics_paths(tex_texts: list[str], project_root: Path, main_dir: Path) -> list[Path]:
    dirs = [main_dir, project_root]
    seen = {os.path.normcase(str(d.resolve())) for d in dirs}
    for text in tex_texts:
        pos = 0
        while True:
            m = _GRAPHICS_PATH_RE.search(text, pos)
            if not m:
                break
            open_b = m.end() - 1
            close_b = _scan_balanced_group(text, open_b, "{", "}")
            pos = close_b
            if _is_commented_at(text, m.start()):
                continue
            body = text[open_b + 1:close_b - 1]
            for sub in re.findall(r"\{([^{}]+)\}", body):
                for base in (main_dir, project_root):
                    cand = (base / sub.strip()).resolve()
                    key = os.path.normcase(str(cand))
                    if cand.is_dir() and cand.is_relative_to(project_root) and key not in seen:
                        seen.add(key)
                        dirs.append(cand)
    return dirs


def _resolve_asset(name: str, search_dirs: list[Path], project_root: Path, exts: tuple[str, ...]) -> Path | None:
    cleaned = name.strip().strip('"').strip("'")
    if not cleaned:
        return None
    for base in search_dirs:
        direct = base / cleaned
        candidates = [direct]
        if direct.suffix.lower() not in exts:
            for ext in exts:
                candidates.append(Path(str(direct) + ext))
        for cand in candidates:
            try:
                resolved = cand.resolve()
            except OSError:
                continue
            if resolved.is_file() and resolved.is_relative_to(project_root):
                return resolved
    return None


def _collect_graphics_refs(tex_texts: list[str], search_dirs: list[Path], project_root: Path) -> list[Path]:
    found = []
    seen = set()
    for text in tex_texts:
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _GRAPHICS_CMD_RE.finditer(clean):
                resolved = _resolve_asset(m.group(1), search_dirs, project_root, _IMAGE_EXTS)
                if resolved is not None:
                    key = os.path.normcase(str(resolved))
                    if key not in seen:
                        seen.add(key)
                        found.append(resolved)
    return found


def _collect_bib_files(tex_texts: list[str], project_root: Path, main_dir: Path) -> tuple[bool, list[Path]]:
    uses_bib = False
    found = []
    seen = set()
    search_dirs = [main_dir, project_root]
    for text in tex_texts:
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _BIB_CMD_RE.finditer(clean):
                uses_bib = True
                raw_list = m.group(1) or m.group(2) or ""
                for token in raw_list.split(","):
                    resolved = _resolve_asset(token, search_dirs, project_root, (".bib",))
                    if resolved is not None:
                        key = os.path.normcase(str(resolved))
                        if key not in seen:
                            seen.add(key)
                            found.append(resolved)
    return uses_bib, found


def _collect_local_cls_bst(tex_texts: list[str], project_root: Path, main_dir: Path) -> list[Path]:
    found = []
    seen = set()
    search_dirs = [main_dir, project_root]
    for text in tex_texts:
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _DOCCLASS_NAME_RE.finditer(clean):
                res = _resolve_asset(m.group(1), search_dirs, project_root, (".cls",))
                if res is not None:
                    k = os.path.normcase(str(res))
                    if k not in seen:
                        seen.add(k)
                        found.append(res)
            for m in _BIBSTYLE_RE.finditer(clean):
                res = _resolve_asset(m.group(1), search_dirs, project_root, (".bst",))
                if res is not None:
                    k = os.path.normcase(str(res))
                    if k not in seen:
                        seen.add(k)
                        found.append(res)
    return found


def _collect_fls_inputs(build_dir: Path | None, main_tex_path: Path, project_root: Path) -> list[Path]:
    fls_candidates = []
    if build_dir and build_dir.is_dir():
        fls_candidates.extend([build_dir / "studio.fls", build_dir / f"{main_tex_path.stem}.fls"])
    fls_candidates.append(main_tex_path.with_suffix(".fls"))
    found = []
    seen = set()
    for fls_path in fls_candidates:
        if not fls_path.is_file():
            continue
        try:
            fls_text = retry_file_op(lambda p=fls_path: p.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        for raw_p in recorder_files(fls_text, main_tex_path.parent):
            try:
                resolved = Path(raw_p).resolve()
            except OSError:
                continue
            if not resolved.is_file() or not resolved.is_relative_to(project_root):
                continue
            rel = resolved.relative_to(project_root)
            if _is_excluded_rel(rel.parts):
                continue
            key = os.path.normcase(str(resolved))
            if key not in seen:
                seen.add(key)
                found.append(resolved)
        if found:
            break
    return found


def _find_compiled_bbl(main_tex_path: Path, project_root: Path, build_dir: Path | None) -> Path | None:
    candidates = []
    if build_dir and build_dir.is_dir():
        candidates.extend([build_dir / "studio.bbl", build_dir / f"{main_tex_path.stem}.bbl"])
    candidates.extend([
        main_tex_path.with_suffix(".bbl"),
        project_root / f"{main_tex_path.stem}.bbl",
    ])
    for cand in candidates:
        try:
            if cand.is_file() and cand.stat().st_size > 0:
                return cand.resolve()
        except OSError:
            continue
    return None


def default_export_path(project_root: Path, project_name: str, mode: str) -> Path:
    tag, ext = _MODE_META.get(mode, ("export", ".pdf"))
    safe_name = re.sub(r'[\\/:*?"<>|\s]+', "_", (project_name or project_root.name or "manuscript").strip()).strip("_") or "manuscript"
    stamp = datetime.now().strftime("%Y%m%d")
    return (project_root / "exports" / f"{safe_name}_{tag}_{stamp}{ext}").resolve()


def _resolve_output_path(output_path: str | None, project_root: Path, project_name: str, mode: str) -> Path:
    _, expected_ext = _MODE_META.get(mode, ("export", ".pdf"))
    if isinstance(output_path, str) and output_path.strip():
        raw = output_path.strip().strip('"').strip("'")
        out = Path(raw).expanduser()
        if not out.is_absolute():
            out = project_root / out
        out = out.resolve()
        if out.suffix.lower() != expected_ext:
            out = out.with_suffix(expected_ext)
    else:
        out = default_export_path(project_root, project_name, mode)
    out.parent.mkdir(parents=True, exist_ok=True)
    return out


def _atomic_write_bytes(target: Path, data: bytes):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=f".latex-studio-exp-{os.getpid()}-", suffix=".tmp", delete=False
    ) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(data)
        retry_file_op(lambda: os.replace(tmp, target))
    finally:
        tmp.unlink(missing_ok=True)


def _compile_sanitized_pdf(
    main_tex_path: Path,
    project_root: Path,
    *,
    strip_notes: bool,
    strip_lineno: bool,
    annotate=None,
) -> bytes:
    executable = shutil.which("pdflatex")
    if not executable:
        raise ValueError("未找到 pdflatex，无法重新编译导出 PDF")
    flags = probe(executable)
    security = flags.get("shell-restricted") or flags.get("restrict-write18") or "-no-shell-escape"
    rel_main = main_tex_path.resolve().relative_to(project_root.resolve())

    with tempfile.TemporaryDirectory(prefix="latex-studio-exp-pdf-") as td:
        work_root = Path(td)
        uses_bib = False
        line_maps = {}
        for entry in project_root.rglob("*"):
            if not entry.is_file():
                continue
            rel = entry.relative_to(project_root)
            if _is_excluded_rel(rel.parts):
                continue
            if entry.suffix.lower() not in _SOURCE_ZIP_EXTS:
                continue
            dest = work_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if entry.suffix.lower() in (".tex", ".ltx"):
                raw = retry_file_op(entry.read_bytes)
                original, enc = decode_source(raw)
                text = original
                if _BIB_CMD_RE.search(text):
                    uses_bib = True
                if strip_notes:
                    text = strip_note_macros(text)
                if strip_lineno:
                    text = strip_lineno_options(text)
                if annotate and original != text:
                    matcher = SequenceMatcher(None, original.splitlines(), text.splitlines(), autojunk=False)
                    line_maps[entry.resolve()] = matcher.get_opcodes()
                dest.write_bytes(text.encode(enc, errors="replace"))
            else:
                shutil.copy2(entry, dest)

        work_main = work_root / rel_main
        cwd = work_main.parent
        argv = [executable, "-interaction=nonstopmode", security]
        if annotate:
            argv.append("-synctex=1")
        for name in ("disable-installer", "halt-on-error"):
            if name in flags:
                argv.append(flags[name])
        argv.append(work_main.name)

        res1 = run_tool(argv, cwd=cwd, timeout=90)
        pdf_out = work_main.with_suffix(".pdf")
        if res1.returncode != 0 or not pdf_out.is_file():
            tail = (res1.stdout + res1.stderr).decode(errors="replace")[-600:]
            raise ValueError(f"清理后重新编译 PDF 失败：{tail.strip() or 'pdflatex 返回非零退出码'}")

        aux_path = work_main.with_suffix(".aux")
        bibtex = shutil.which("bibtex")
        ran_bib = False
        if uses_bib and bibtex and aux_path.is_file():
            aux_raw = aux_path.read_bytes()
            if b"\\bibdata{" in aux_raw:
                run_tool([bibtex, work_main.stem], cwd=cwd, timeout=45)
                ran_bib = True

        passes = 2 if ran_bib else 1
        log_path = work_main.with_suffix(".log")
        if not ran_bib and log_path.is_file():
            log_txt = log_path.read_text(encoding="latin-1", errors="replace")
            if "Rerun" in log_txt or "Label(s) may have changed" in log_txt:
                passes = 1
            else:
                passes = 0

        for _ in range(passes):
            res_n = run_tool(argv, cwd=cwd, timeout=90)
            if res_n.returncode != 0 or not pdf_out.is_file():
                tail = (res_n.stdout + res_n.stderr).decode(errors="replace")[-600:]
                raise ValueError(f"清理后二次编译 PDF 失败：{tail.strip() or 'pdflatex 返回非零退出码'}")

        data = pdf_out.read_bytes()
        if not annotate:
            return data

        index = SyncIndex(work_main, work_main.with_suffix(".synctex.gz"), work_root)

        def project(file, line, search):
            source = Path(file or main_tex_path).resolve()
            if not source.is_relative_to(project_root):
                return {}
            for _, first, last, new_first, new_last in line_maps.get(source, ()):
                if first < line <= last:
                    line = min(new_first + line - first, max(new_first + 1, new_last))
                    break
            return _export_forward(index, work_root / source.relative_to(project_root), line, search)

        return annotate(data, project=project)


def collect_pdf_remarks(main_tex_path: Path, project_root: Path) -> list[dict]:
    return [remark for file in _collect_tex_tree(main_tex_path, project_root)
            for remark in extract_human_remarks(decode_source(retry_file_op(file.read_bytes))[0], str(file))]


def _export_forward(index, file, line, search=None):
    if not line:
        return {}
    match = index.forward(file, line, search)
    if match["rects_bp"]:
        return match
    # Standalone % remarks may have no SyncTeX node of their own.
    lines = index.by_source_line.get(normalize(file or index.tex_path, index.source_root), {})
    if lines:
        nearest = min(lines, key=lambda target: (abs(target - line), target < line))
        return index.forward(file, nearest)
    return match


def _write_standard_annotations(pdf_bytes, annotations, remarks, *, snapshot=None, project=None):
    import pymupdf as fitz

    if not (annotations or remarks):
        return pdf_bytes
    use_snapshot_geometry = project is None and snapshot is not None
    if use_snapshot_geometry:
        project = lambda file, line, search: _export_forward(snapshot.index, file, line, search)

    with MUPDF_LOCK, fitz.open(stream=pdf_bytes, filetype="pdf") as document:
        def locate(entry, search=""):
            page = entry.get("page")
            boxes = entry.get("rects_bp") or []
            pinned = use_snapshot_geometry and entry.get("build_id") == snapshot.build_id
            if boxes and page and 1 <= page <= document.page_count and (pinned or not project):
                matrix = document[page - 1].derotation_matrix
                return page, [fitz.Rect(x, y, x + w, y + h) * matrix for x, y, w, h in boxes]
            focus = project(entry.get("tex_file") or entry.get("file"),
                            entry.get("line") or entry.get("line_start"), search) if project else {}
            page = focus.get("page")
            if page and 1 <= page <= document.page_count:
                return page, [fitz.Rect(x, y, x + w, y + h) for x, y, w, h in focus["rects_bp"]]
            if search and len(search) <= 500:
                for pdf_page in document:
                    if found := pdf_page.search_for(search):
                        return pdf_page.number + 1, found
            return None, []

        changed = False
        for entry in annotations:
            if entry.get("resolved") or entry.get("status") == "resolved":
                continue
            selected = entry.get("selected_text") or entry.get("search_text") or ""
            region = entry.get("crop_box_bp")
            subtype = entry.get("pdf_subtype")
            sticky = subtype == "Text"
            box = region or subtype in {"Square", "FreeText"} or not selected
            number, rects = locate(entry, "" if box or sticky else selected)
            if not rects:
                continue
            page = document[number - 1]
            bounds = page.rect * page.derotation_matrix
            comment = entry.get("comment") or entry.get("instruction") or ""
            if sticky:
                annot = page.add_text_annot(rects[0].tl, comment, icon="Comment")
            elif box:
                rect = rects[0]
                original = region or (entry.get("rects_bp") or [None])[0]
                if original and (not use_snapshot_geometry or entry.get("build_id") != snapshot.build_id):
                    rect = fitz.Rect(rect.x0, rect.y0, rect.x0 + original[2], rect.y0 + original[3])
                rect &= bounds
                if rect.is_empty:
                    continue
                annot = page.add_rect_annot(rect)
                annot.set_colors(stroke=(0.14, 0.62, 0.43))
            else:
                if 0 < len(selected) <= 500:
                    matches = page.search_for(selected)
                    # Prefer selectable text geometry near the SyncTeX location.
                    nearby = [rect for rect in matches if any(
                        rect.intersects(anchor + (-4, -4, 4, 4)) for anchor in rects
                    )]
                    if nearby:
                        rects = nearby
                clipped = [rect & bounds for rect in rects]
                if not (clipped := [rect for rect in clipped if not rect.is_empty]):
                    continue
                annot = page.add_highlight_annot(clipped)
                annot.set_colors(stroke=(1, 0.92, 0.47))
                annot.set_opacity(0.45)
            annot.set_info(title="Agentic LaTeX Studio", content=comment)
            annot.update()
            changed = True

        for remark in remarks:
            number, rects = locate(remark)
            if not rects:
                continue
            page = document[number - 1]
            bounds = page.rect * page.derotation_matrix
            rect = rects[0]
            point = fitz.Point(max(bounds.x0, min(rect.x0, bounds.x1 - 22)),
                               max(bounds.y0, min(rect.y0, bounds.y1 - 22)))
            annot = page.add_text_annot(point, remark["text"], icon="Comment")
            annot.set_info(title="Agentic LaTeX Studio", content=remark["text"])
            annot.update()
            changed = True
        return document.tobytes(no_new_id=True) if changed else pdf_bytes


def export_pdf(
    main_tex_path: Path,
    project_root: Path,
    project_name: str,
    *,
    output_path: str | None = None,
    strip_notes: bool = False,
    strip_lineno: bool = False,
    normal_pdf_bytes: bytes | None = None,
    include_annotations: bool = False,
    annotations=(),
    remarks=(),
    snapshot=None,
) -> dict:
    out = _resolve_output_path(output_path, project_root, project_name, "pdf")
    if strip_notes or strip_lineno:
        def annotate(data, *, project):
            return _write_standard_annotations(data, annotations, remarks, project=project)

        pdf_bytes = _compile_sanitized_pdf(
            main_tex_path, project_root, strip_notes=strip_notes, strip_lineno=strip_lineno,
            annotate=annotate if include_annotations and (annotations or remarks) else None,
        )
    else:
        if not normal_pdf_bytes:
            raise ValueError("尚未生成当前文档的 PDF，请先编译文档后再导出")
        pdf_bytes = normal_pdf_bytes
        if include_annotations:
            pdf_bytes = _write_standard_annotations(pdf_bytes, annotations, remarks, snapshot=snapshot)
    _atomic_write_bytes(out, pdf_bytes)
    return {
        "status": "ok",
        "mode": "pdf",
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
        "file_count": 1,
        "figure_count": 0,
        "included_files": [out.name],
        "has_bbl": False,
        "warnings": [],
    }


def export_diff_pdf(
    project_root: Path,
    project_name: str,
    *,
    output_path: str | None = None,
    diff_pdf_bytes: bytes | None = None,
    include_annotations: bool = False,
    annotations=(),
    remarks=(),
    snapshot=None,
) -> dict:
    if not diff_pdf_bytes:
        raise ValueError("尚未生成 Diff 对比 PDF，请先切换到「对比」视图生成对比版本")
    out = _resolve_output_path(output_path, project_root, project_name, "diff_pdf")
    if include_annotations:
        diff_pdf_bytes = _write_standard_annotations(diff_pdf_bytes, annotations, remarks, snapshot=snapshot)
    _atomic_write_bytes(out, diff_pdf_bytes)
    return {
        "status": "ok",
        "mode": "diff_pdf",
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
        "file_count": 1,
        "figure_count": 0,
        "included_files": [out.name],
        "has_bbl": False,
        "warnings": [],
    }


def export_arxiv_zip(
    main_tex_path: Path,
    project_root: Path,
    project_name: str,
    *,
    output_path: str | None = None,
    build_dir: Path | None = None,
    record_dependencies: tuple[Path, ...] = (),
    strip_notes: bool = False,
    strip_comments: bool = True,
    strip_lineno: bool = False,
    flatten_inputs: bool = False,
) -> dict:
    root = project_root.resolve()
    main_path = main_tex_path.resolve()
    out = _resolve_output_path(output_path, root, project_name, "arxiv_zip")
    warnings = []

    tex_files = _collect_tex_tree(main_path, root)
    raw_tex_texts = []
    for tf in tex_files:
        try:
            txt, _ = decode_source(retry_file_op(tf.read_bytes))
            raw_tex_texts.append(txt)
        except OSError:
            continue

    def _sanitize_tex(text: str) -> str:
        res = text
        if strip_notes:
            res = strip_note_macros(res)
        if strip_lineno:
            res = strip_lineno_options(res)
        if strip_comments:
            res = strip_tex_comments(res)
        return res

    # Entries to write: arcname -> bytes
    entries: dict[str, bytes] = {}
    figure_arcs: set[str] = set()

    if flatten_inputs:
        flattened = flatten_tex_inputs(main_path, root)
        _, enc = decode_source(retry_file_op(main_path.read_bytes))
        arc = main_path.relative_to(root).as_posix()
        entries[arc] = _sanitize_tex(flattened).encode(enc, errors="replace")
    else:
        for tf in tex_files:
            raw = retry_file_op(tf.read_bytes)
            text, enc = decode_source(raw)
            arc = tf.relative_to(root).as_posix()
            entries[arc] = _sanitize_tex(text).encode(enc, errors="replace")

    uses_bib, bib_files = _collect_bib_files(raw_tex_texts, root, main_path.parent)
    bbl_path = _find_compiled_bbl(main_path, root, build_dir)
    has_bbl = False
    if bbl_path is not None:
        bbl_arc = main_path.relative_to(root).with_suffix(".bbl").as_posix()
        entries[bbl_arc] = retry_file_op(bbl_path.read_bytes)
        has_bbl = True
    elif uses_bib:
        for bf in bib_files:
            arc = bf.relative_to(root).as_posix()
            entries[arc] = retry_file_op(bf.read_bytes)
        warnings.append("未找到已编译的 .bbl 文件（arXiv 提交通常需要 .bbl），已附带 .bib 源文件；建议先编译正文后再导出")

    fls_inputs = _collect_fls_inputs(build_dir, main_path, root)
    cls_bst_files = _collect_local_cls_bst(raw_tex_texts, root, main_path.parent)
    for extra in fls_inputs:
        if extra.suffix.lower() in (".cls", ".bst", ".sty", ".def", ".clo", ".cfg"):
            cls_bst_files.append(extra)
    for asset in cls_bst_files:
        try:
            arc = asset.resolve().relative_to(root).as_posix()
        except ValueError:
            continue
        if arc not in entries and not _is_excluded_rel(Path(arc).parts):
            entries[arc] = retry_file_op(asset.read_bytes)

    # Collect referenced figures from graphics scan + fls INPUT + record_dependencies
    search_dirs = _parse_graphics_paths(raw_tex_texts, root, main_path.parent)
    main_pdf_key = os.path.normcase(str(main_path.with_suffix(".pdf")))
    fig_candidates: list[Path] = []
    fig_candidates.extend(_collect_graphics_refs(raw_tex_texts, search_dirs, root))
    for dep in (*fls_inputs, *(Path(p) for p in record_dependencies)):
        try:
            res = dep.resolve()
        except OSError:
            continue
        if not res.is_file() or not res.is_relative_to(root):
            continue
        if res.suffix.lower() in _IMAGE_EXTS:
            fig_candidates.append(res)

    # Deduplicate and skip compiled main PDF or redundant epstopdf intermediates when original .eps is included
    eps_stems = {
        os.path.normcase(str(p.with_suffix("")))
        for p in fig_candidates
        if p.suffix.lower() == ".eps"
    }
    for fig in fig_candidates:
        norm_fig = os.path.normcase(str(fig))
        if norm_fig == main_pdf_key:
            continue
        if fig.name.lower().endswith("-eps-converted-to.pdf"):
            base_stem = os.path.normcase(str(fig.parent / fig.name[:-len("-eps-converted-to.pdf")]))
            if base_stem in eps_stems:
                continue
        rel = fig.relative_to(root)
        if _is_excluded_rel(rel.parts):
            continue
        arc = rel.as_posix()
        if arc not in entries:
            entries[arc] = retry_file_op(fig.read_bytes)
            figure_arcs.add(arc)

    _write_zip_atomic(out, entries)
    included_sorted = sorted(entries.keys())
    return {
        "status": "ok",
        "mode": "arxiv_zip",
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
        "file_count": len(included_sorted),
        "figure_count": len(figure_arcs),
        "included_files": included_sorted,
        "has_bbl": has_bbl,
        "warnings": warnings,
    }


def export_source_zip(
    main_tex_path: Path,
    project_root: Path,
    project_name: str,
    *,
    output_path: str | None = None,
) -> dict:
    root = project_root.resolve()
    main_path = main_tex_path.resolve()
    out = _resolve_output_path(output_path, root, project_name, "source_zip")
    main_pdf_key = os.path.normcase(str(main_path.with_suffix(".pdf")))

    entries: dict[str, bytes] = {}
    figure_arcs: set[str] = set()
    has_bbl = False

    for entry in sorted(root.rglob("*")):
        if not entry.is_file():
            continue
        rel = entry.relative_to(root)
        if _is_excluded_rel(rel.parts):
            continue
        if os.path.normcase(str(entry.resolve())) == main_pdf_key:
            continue
        if entry.name.lower().endswith("-eps-converted-to.pdf"):
            continue
        suffix = entry.suffix.lower()
        if suffix not in _SOURCE_ZIP_EXTS and suffix != ".bbl":
            continue
        arc = rel.as_posix()
        entries[arc] = retry_file_op(entry.read_bytes)
        if suffix in _IMAGE_EXTS:
            figure_arcs.add(arc)
        if suffix == ".bbl":
            has_bbl = True

    _write_zip_atomic(out, entries)
    included_sorted = sorted(entries.keys())
    return {
        "status": "ok",
        "mode": "source_zip",
        "output_path": str(out),
        "size_bytes": out.stat().st_size,
        "file_count": len(included_sorted),
        "figure_count": len(figure_arcs),
        "included_files": included_sorted,
        "has_bbl": has_bbl,
        "warnings": [],
    }


def _write_zip_atomic(target: Path, entries: dict[str, bytes]):
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=target.parent, prefix=f".latex-studio-zip-{os.getpid()}-", suffix=".tmp", delete=False
    ) as stream:
        tmp = Path(stream.name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arc in sorted(entries.keys()):
                zf.writestr(arc, entries[arc])
        retry_file_op(lambda: os.replace(tmp, target))
    finally:
        tmp.unlink(missing_ok=True)


def pick_save_path(initial_dir: str | Path | None, default_name: str, ext: str) -> dict:
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    label = "PDF 文件" if clean_ext == ".pdf" else "ZIP 压缩包"
    script = """import ctypes, sys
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
init_dir = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None
init_file = sys.argv[2] if len(sys.argv) > 2 and sys.argv[2] else None
ext = sys.argv[3] if len(sys.argv) > 3 and sys.argv[3] else ".pdf"
label = sys.argv[4] if len(sys.argv) > 4 and sys.argv[4] else "文件"
chosen = filedialog.asksaveasfilename(
    initialdir=init_dir,
    initialfile=init_file,
    defaultextension=ext,
    filetypes=[(label, f"*{ext}"), ("所有文件", "*.*")],
    title="选择导出保存位置",
)
sys.stdout.buffer.write((chosen or "").encode("utf-8"))
"""
    start_dir = ""
    if initial_dir:
        try:
            cand = Path(initial_dir).expanduser()
            if cand.is_file():
                cand = cand.parent
            if cand.is_dir():
                start_dir = str(cand)
        except OSError:
            start_dir = ""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script, start_dir, default_name, clean_ext, label],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        chosen = result.stdout.decode("utf-8").strip()
    except subprocess.CalledProcessError as exc:
        stderr_text = (exc.stderr or b"").decode("utf-8", errors="replace").strip()
        return {"path": "", "error": stderr_text or str(exc)}
    except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
        return {"path": "", "error": str(exc) or type(exc).__name__}
    if not chosen:
        return {"path": "", "cancelled": True}
    return {"path": os.path.normpath(chosen)}


def reveal_in_explorer(target_path: str | Path) -> dict:
    if not target_path or not isinstance(target_path, (str, Path)):
        raise ValueError("必须提供有效的文件路径")
    raw = str(target_path).strip().strip('"').strip("'")
    if not raw:
        raise ValueError("必须提供有效的文件路径")
    resolved = Path(raw).expanduser().resolve()
    if not resolved.exists():
        raise ValueError(f"目标文件不存在：{resolved}")
    norm = os.path.normpath(str(resolved))
    if os.name == "nt":
        if resolved.is_file():
            subprocess.Popen(["explorer.exe", f"/select,{norm}"])
        else:
            subprocess.Popen(["explorer.exe", norm])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", norm])
    else:
        subprocess.Popen(["xdg-open", str(resolved.parent if resolved.is_file() else resolved)])
    return {"status": "ok", "path": norm}


def normal_build_dir_for(compiler_root: Path, tex_path: Path) -> Path:
    return (
        compiler_root
        / "normal"
        / hashlib.sha256(os.path.normcase(str(tex_path.resolve())).encode()).hexdigest()[:24]
    )
