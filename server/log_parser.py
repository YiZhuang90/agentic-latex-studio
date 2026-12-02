"""Extract compact, source-linked diagnostics from TeX output."""
import ntpath
import os
from pathlib import Path
import re


_TEX_WARNING_RE = re.compile(
    r"(?:(?:LaTeX(?:\s+Font)?|Package\s+\S+|Class\s+\S+|pdfTeX|LuaTeX|XeTeX|BibTeX|natbib|hyperref|font)\s+Warning\b|\bpdfTeX\s+warning\b)",
    re.I,
)
_EXTERNAL_EXTS = (".sty", ".cls", ".def", ".fd", ".cfg", ".clo")


def _is_inside_root(file_path, root_path):
    if not file_path or not root_path:
        return False
    try:
        fp = os.path.normcase(ntpath.normpath(str(file_path)))
        rp = os.path.normcase(ntpath.normpath(str(root_path))).rstrip("\\/")
        if not rp:
            return False
        return fp == rp or fp.startswith(rp + "\\") or fp.startswith(rp + "/")
    except (OSError, ValueError):
        return False


def _classify_warning(file_path, message, project_root):
    low = message.lower()
    auto_fix_id = ""
    if "destination with the same identifier" in low:
        auto_fix_id = "hyperref_hypertexnames"
    elif "incompatible color definition" in low:
        auto_fix_id = "xcolor_colormodel"
    if auto_fix_id:
        return "auto", auto_fix_id
    if file_path:
        in_project = _is_inside_root(file_path, project_root)
        if not in_project:
            return "readonly_notice", ""
        if str(file_path).lower().endswith(_EXTERNAL_EXTS) and not in_project:
            return "readonly_notice", ""
    return "agent", ""


def normalize_path(value, cwd):
    value = value.strip('"')
    if ntpath.splitdrive(value)[0]:
        return ntpath.normpath(value)
    if not Path(value).is_absolute():
        value = value.replace("\\", "/")
    return str((Path(cwd) / value).resolve())


def recorder_files(text, cwd):
    files = []
    for line in text.splitlines():
        if line.startswith("PWD "):
            cwd = normalize_path(line[4:], cwd)
        if line.startswith("INPUT "):
            files.append(normalize_path(line[6:], cwd))
    return list(dict.fromkeys(files))


def unwrap(text, print_line=79):
    pending = ""
    for line in text.splitlines():
        if pending and re.match(r"!\s|l\.\d+|(?:Over|Under)full \\|(?:LaTeX|Package \S+) Warning:", line):
            yield pending
            pending = ""
        pending += line
        if len(line) != print_line:
            yield pending
            pending = ""
    if pending:
        yield pending


def parse_log(log="", blg="", fls="", cwd=".", main_file=None, print_line=79):
    files = recorder_files(fls, cwd)
    aliases = {}
    for file in files:
        aliases.setdefault(ntpath.basename(file).casefold(), file)
    extensions = r"tex|sty|cls|aux|bbl|bib|bst|def|fd|cfg|out|clo|ltx|map|pdf|png|jpg|eps"
    file_events = re.compile(r'\(\s*(?:"([^"]+)"|([^()"]+?\.(?:' + extensions + r'))(?=[\s()]|$))|[()]', re.I)
    stack = []
    errors, boxes, citations, refs, warning_items = [], [], [], [], []
    seen_warnings = set()
    warnings = 0
    pending_error = None
    norm_main = normalize_path(main_file, cwd) if main_file else None
    project_root = ntpath.dirname(norm_main) if norm_main else normalize_path(".", cwd)

    def resolve(value):
        resolved = normalize_path(value, cwd)
        if "/" not in value and "\\" not in value:
            return aliases.get(value.casefold(), resolved)
        return resolved

    file_line_error = re.compile(
        r'^((?:[A-Za-z]:[\\/])?[^:\r\n]+?\.(?:' + extensions + r')):(\d+):\s+(.+)$',
        re.I,
    )
    for row in unwrap(log, print_line):
        active = next((file for file in reversed(stack) if file), main_file)
        explicit = file_line_error.match(row)
        source_line = re.match(r"l\.(\d+)\b", row)
        if explicit:
            file, line, message = explicit.groups()
            errors.append({"file": resolve(file), "line": int(line), "message": message})
        elif row.startswith("! "):
            pending_error = {"file": active, "line": None, "message": row[2:]}
            errors.append(pending_error)
        elif source_line and pending_error:
            pending_error["line"] = int(source_line[1])
            pending_error = None
        box = re.search(r"Overfull \\hbox \(([\d.]+)pt too wide\).*?(?:at lines? (\d+)(?:--(\d+))?)?$", row)
        if box and float(box[1]) > 2:
            boxes.append({"file": active, "line": int(box[2]) if box[2] else None,
                          "line_end": int(box[3]) if box[3] else None, "excess_pt": float(box[1])})
        undef_hit = False
        for kind, target in (("Citation", citations), ("Reference", refs)):
            matched = re.search(rf"{kind} [\x60'](.+?)' .*undefined", row, re.I)
            if matched:
                undef_hit = True
                if matched[1] not in target:
                    target.append(matched[1])
        if _TEX_WARNING_RE.search(row):
            warnings += 1
            if not undef_hit and len(warning_items) < 40:
                clean = re.sub(r"\s+", " ", row.strip())
                line_match = re.search(r"\bon input line (\d+)\b", clean)
                line_no = int(line_match[1]) if line_match else None
                fix_kind, auto_fix_id = _classify_warning(active, clean, project_root)
                dedup_key = ("auto", auto_fix_id) if auto_fix_id else (active, line_no, clean)
                if dedup_key not in seen_warnings:
                    seen_warnings.add(dedup_key)
                    warning_items.append({
                        "file": active, "line": line_no, "message": clean,
                        "fix_kind": fix_kind, "auto_fix_id": auto_fix_id,
                    })
        if not (explicit or source_line or box or row.startswith("! ")):
            for event in file_events.finditer(row):
                if event.group() == ")":
                    if stack:
                        stack.pop()
                else:
                    name = event[1] or event[2]
                    stack.append(resolve(name.strip()) if name else None)
    for row in blg.splitlines():
        if row.startswith("Warning--"):
            warnings += 1
            missing = re.search(r'database entry for "([^"]+)"', row)
            if missing:
                if missing[1] not in citations:
                    citations.append(missing[1])
            elif len(warning_items) < 40:
                clean = f"BibTeX: {row[9:].strip()}"
                dedup_key = (main_file, None, clean)
                if dedup_key not in seen_warnings:
                    seen_warnings.add(dedup_key)
                    warning_items.append({
                        "file": main_file, "line": None, "message": clean,
                        "fix_kind": "agent", "auto_fix_id": "",
                    })
        elif re.search(r"I couldn't open|I found no \\(?:bibdata|bibstyle)|---line \d+ of file", row):
            errors.append({"file": main_file, "line": None, "message": row})
    return {"error_count": len(errors), "first_error": errors[0] if errors else None,
            "errors": errors, "overfull_boxes": boxes, "undefined_citations": citations,
            "undefined_refs": refs, "warnings": warning_items, "warnings_count": warnings}
