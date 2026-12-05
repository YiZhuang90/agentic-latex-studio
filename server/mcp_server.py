"""Agentic LaTeX Studio MCP server over newline-delimited JSON-RPC."""
from concurrent.futures import ThreadPoolExecutor
from collections import deque
from contextlib import contextmanager, redirect_stdout
from dataclasses import dataclass, field
import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Lock, RLock, Timer
import time
import traceback
import urllib.parse

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.annotations import Annotations
from server.checkpoints import Checkpoints
from server.compiler import Compiler, file_stamp, read
from server.differ import read_revision, write_diff
from server.exporter import (
    collect_pdf_remarks, default_export_path, export_arxiv_zip, export_diff_pdf, export_pdf,
    export_source_zip, normal_build_dir_for, pick_save_path, reveal_in_explorer,
)
from server.figures import edit_figure_bytes, figure_source_span, locate_rendered_figures, scan_includegraphics
from server.layout_guard import alert_delta, analyze_layout
from server.projects import (
    ProjectRegistry, data_dir, detect_active_agy_workspace, find_project_root,
    read_manifest, resolve_conversation_workspace, uri_or_path_to_dir,
)
from server.proofreader import Proofreader, format_chunks_for_model
from server.remarks import (
    edit_remark_bytes, extract_human_remarks, import_figure_dialog,
    insert_at_anchor_in_tex, instrument_tex_with_remarks, list_project_figures,
    locate_rendered_remarks, locate_turbo_remarks, plan_insert_at_anchor, resolve_insert_anchor_info,
    pick_open_file, update_remark_in_tex,
)
from server.renderer import Renderer
from server.superpowers import TITLES, SuperpowerEngine, manuscript_sources
from server.synctex_engine import (
    _strip_tex_comment, decode_source, is_content_source, resolve_paragraph_edit_anchor, turbo_word_at, utf8_byte_span,
)
from server.turbo_bridge import TurboError, TurboSession, is_turbo_available, normalize_text_lines, poll_turbo_availability
from server.win_proc import Cancelled, retry_file_op


ROOT = Path(__file__).resolve().parent.parent
URI = "ui://latex-studio/app.html"
RESOURCE = {"uri": URI, "name": "Agentic LaTeX Studio", "mimeType": "text/html;profile=mcp-app",
            "_meta": {"ui": {"prefersBorder": False, "csp": {"resourceDomains": ["data:"]}}}}
OPEN_META = {
    "ui": {"resourceUri": URI, "visibility": ["model", "app"]},
    "com.google.antigravity/ui": {"entrypoints": [
        {"type": "aux_pane", "title": "Agentic LaTeX Studio"},
        {"type": "global", "title": "Agentic LaTeX Studio"},
    ]},
}
TOOLS = {}
TURBO_WRITE_DELAY = 1.2
EDIT_HISTORY_LIMIT = 10


def prop(kind, **constraints):
    return {"type": kind, **constraints}


STRING = prop("string")
INDEX = prop("integer", minimum=1)
INTEGER = prop("integer")
NUMBER = prop("number")
RECT = prop("array", minItems=4, maxItems=4, items=NUMBER)


def choice(*values, **constraints):
    return prop("string", enum=list(values), **constraints)


def tool(name, title, description, properties, required=(), app=False, meta=None, read_only=False):
    def register(fn):
        definition = {
            "name": name, "title": title, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "additionalProperties": False},
            "_meta": meta if meta is not None else {"ui": {"visibility": ["app"] if app else ["model", "app"]}},
        }
        if required:
            definition["inputSchema"]["required"] = list(required)
        if read_only:
            definition["annotations"] = {"readOnlyHint": True}
        TOOLS[name] = definition, fn
        return fn
    return register


def app_html():
    value = os.environ.get("LATEX_STUDIO_APP_HTML", "")
    return Path(value) if value and "$" + "{" not in value else ROOT / "dist" / "app.html"


_SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "target", "out", ".pytest_cache"}


def discover(workspace):
    candidates = []
    try:
        for path in workspace.rglob("*.tex"):
            rel_parts = path.relative_to(workspace).parts
            if any(part.startswith(".") or part in _SKIP_DIRS for part in rel_parts):
                continue
            try:
                resolved = path.resolve()
                if resolved.is_relative_to(workspace) and re.search(
                        rb"(?m)^(?![ \t]*%)[^\r\n]*?\\documentclass\b", resolved.read_bytes()):
                    candidates.append((resolved.stat().st_mtime_ns, str(resolved)))
            except (OSError, RuntimeError):
                continue
    except OSError:
        pass
    candidates.sort(reverse=True)
    return list(dict.fromkeys(name for _, name in candidates))


def discover_projects(extra_dirs=()):
    roots = []
    for candidate in (*extra_dirs, Path("D:/Projects"), Path.home() / "Projects", Path.home() / "Documents"):
        try:
            if candidate and Path(candidate).is_dir():
                resolved = Path(candidate).resolve()
                if resolved not in roots:
                    roots.append(resolved)
        except OSError:
            continue
    candidates = []
    seen = set()

    def walk(folder, depth):
        if depth > 3:
            return
        try:
            entries = list(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.name.startswith(".") or entry.name in _SKIP_DIRS:
                continue
            if entry.is_file() and entry.suffix.lower() == ".tex":
                try:
                    full = str(entry.resolve())
                    if full not in seen and re.search(rb"(?m)^(?![ \t]*%)[^\r\n]*?\\documentclass\b", entry.read_bytes()):
                        seen.add(full)
                        candidates.append((entry.stat().st_mtime_ns, full))
                except OSError:
                    continue
            elif entry.is_dir() and depth < 3:
                walk(entry, depth + 1)

    for root in roots:
        walk(root, 0)
    candidates.sort(reverse=True)
    return [name for _, name in candidates[:40]]


def _clean_path_arg(value):
    if not isinstance(value, str):
        return ""
    text = value.strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    return text


def _is_excluded_workspace(path):
    try:
        resolved = Path(path).expanduser().resolve()
    except OSError:
        return True
    if resolved == ROOT.resolve() or resolved == Path(__file__).resolve().parent:
        return True
    parts = [part.lower() for part in resolved.parts]
    if ".gemini" in parts:
        idx = parts.index(".gemini")
        if "plugins" in parts[idx + 1:]:
            return True
    return False


def _uri_or_path_to_dir(value):
    return uri_or_path_to_dir(value)


def _is_rpc_response(message):
    return (isinstance(message, dict)
            and message.get("jsonrpc") == "2.0"
            and "method" not in message
            and type(message.get("id")) in (str, int)
            and ("result" in message or "error" in message))


def source_path(value, workspace=None, *, allow_missing=False):
    path = Path(value).expanduser()
    if workspace and not path.is_absolute():
        path = workspace / path
    path = path.resolve()
    if path.suffix.lower() != ".tex" or (not path.is_file() and (not allow_missing or path.exists())):
        raise ValueError(f"Expected an existing .tex file: {path}")
    return path


@dataclass
class Document:
    snapshots: dict = field(default_factory=dict)
    info: dict = field(default_factory=dict)
    dependencies: dict = field(default_factory=dict)
    hashes: dict = field(default_factory=dict)
    last_attempted: dict = field(default_factory=dict)
    old_target: str | None = None
    diff_engine: str = "python"
    focus: dict | None = None
    focus_anchor: tuple | None = None
    page_limit: int | None = None
    target_journal: str = ""
    layout_alerts: list = field(default_factory=list)
    layout_sources: dict = field(default_factory=dict)
    previous_layout_fingerprints: dict = field(default_factory=dict)
    guard_reported_build_id: str | None = None
    bibliography_logs: tuple = ("", "")
    show_remarks: bool = False
    remarks_count: int = 0
    rendered_remarks: list = field(default_factory=list)
    notes_source_hash: str = ""
    rendered_figures: dict = field(default_factory=dict)
    turbo_revision: int = 0
    turbo_disk_ahead: bool = False
    turbo_preserve_preview: bool = False
    turbo_written_hashes: dict = field(default_factory=dict)
    turbo_previews: dict = field(default_factory=dict)
    turbo_notes: dict = field(default_factory=dict)
    turbo_remarks: bool = False
    undo: deque = field(default_factory=lambda: deque(maxlen=EDIT_HISTORY_LIMIT))
    redo: deque = field(default_factory=lambda: deque(maxlen=EDIT_HISTORY_LIMIT))


@dataclass
class EditStep:
    changes: dict[Path, tuple[bytes, bytes]]
    page: int
    typed_at: float | None = None


def _extract_conversation_id(meta):
    if not isinstance(meta, dict):
        return None
    scopes = [meta]
    for nested_key in ("antigravity", "ui", "com.google.antigravity/ui", "com.google.antigravity"):
        nested = meta.get(nested_key)
        if isinstance(nested, dict):
            scopes.append(nested)
    for scope in scopes:
        for key in ("conversationId", "conversation_id", "cascadeId", "cascade_id", "sessionId", "session_id"):
            val = scope.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return None


def _extract_meta_workspace_dir(meta):
    if not isinstance(meta, dict):
        return None
    scopes = [meta]
    for nested_key in ("antigravity", "ui", "com.google.antigravity/ui", "com.google.antigravity"):
        nested = meta.get(nested_key)
        if isinstance(nested, dict):
            scopes.append(nested)
    for scope in scopes:
        for key in ("workspace_dir", "workspaceDir", "cwd"):
            directory = _uri_or_path_to_dir(scope.get(key))
            if directory is not None and not _is_excluded_workspace(directory):
                return directory
    return None


_SOUT_SAFE_PREAMBLE = (
    r"\providecommand{\sout}[1]{\leavevmode\setbox0=\hbox{#1}"
    r"\rlap{\raisebox{.55ex}{\rule{\wd0}{0.45pt}}}\box0}"
)


_STRUCTURE_TOKEN_RE = re.compile(
    r"\\(?:(?:sub){0,2}section|chapter|paragraph|caption|label|includegraphics|item|footnote|appendix)(?![A-Za-z@])"
    r"|\\begin\s*\{(?:figure|table|equation|align|gather|multline|eqnarray|flalign|enumerate|itemize|appendix)\*?\}"
    r"|\$\$|\\\[|\\ref(?![A-Za-z@])|\\eqref(?![A-Za-z@])"
)
_PARAGRAPH_BREAK_RE = re.compile(r"\n(?=[ \t]*\r?\n)")


def _paragraph_break_count(source):
    return len(_PARAGRAPH_BREAK_RE.findall(source))


def structural_flags(changes, page):
    """Flag edits that can renumber or reflow later pages (headings, floats, equations, labels, ...).

    changes maps path -> (before_bytes, after_bytes). The signature compares per-token counts of numbering-bearing
    constructs, so renaming prose never invalidates other pages while a heading level change always does.
    """
    def signature(raw):
        text = raw.decode("utf-8", errors="ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
        counts = {}
        uncommented = _strip_tex_comments_for_signature(text)
        counts["paragraph breaks"] = _paragraph_break_count(text)
        for match in _STRUCTURE_TOKEN_RE.finditer(uncommented):
            counts[match.group(0)] = counts.get(match.group(0), 0) + 1
        return counts

    structural = any(signature(before) != signature(after) for before, after in changes.values())
    return {"structural_change": structural, "invalidate_after_page": int(page) if structural and page else None}


def _strip_tex_comments_for_signature(text):
    return re.sub(r"(?<!\\)%[^\n]*", "", text)


def _ensure_preamble_packages(source_text, replacement):
    needs_ulem = r"\sout{" in replacement
    needs_xcolor = (r"\textcolor{" in replacement or r"\color{" in replacement)
    if not needs_ulem and not needs_xcolor:
        return source_text, False
    doc_match = re.search(r"(?m)^(?![ \t]*%)([^\r\n]*?)\\begin\s*\{document\}", source_text)
    if not doc_match:
        return source_text, False
    insert_pos = doc_match.start()
    preamble = source_text[:insert_pos]
    preamble_uncommented = "\n".join(
        re.sub(r"(?<!\\)%.*$", "", ln) for ln in preamble.splitlines()
    )
    to_add = []
    if needs_ulem:
        has_ulem = bool(re.search(r"\\usepackage(?:\[[^\]]*\])?\{[^}]*\bulem\b[^}]*\}", preamble_uncommented))
        has_sout_def = bool(re.search(
            r"\\(?:newcommand|renewcommand|providecommand)\*?\s*\{?\s*\\sout\b|\\def\s*\\sout\b",
            preamble_uncommented,
        ))
        if not has_ulem and not has_sout_def:
            to_add.append(_SOUT_SAFE_PREAMBLE)
    if needs_xcolor:
        has_color = bool(re.search(r"\\(?:use|Require)package(?:\[[^\]]*\])?\{[^}]*\bx?color\b[^}]*\}", preamble_uncommented, re.I))
        if not has_color:
            to_add.append(r"\usepackage{xcolor}")
    if not to_add:
        return source_text, False
    eol = "\r\n" if "\r\n" in source_text else "\n"
    block = eol.join(to_add) + eol
    if insert_pos > 0 and source_text[insert_pos - 1] not in ("\n", "\r"):
        block = eol + block
    return source_text[:insert_pos] + block + source_text[insert_pos:], True


def _apply_auto_fix_ids(source_text, auto_fix_ids):
    if not auto_fix_ids:
        return source_text, 0
    unique_ids = list(dict.fromkeys(str(x).strip() for x in auto_fix_ids if isinstance(x, str) and x.strip()))
    if not unique_ids:
        return source_text, 0
    eol = "\r\n" if "\r\n" in source_text else "\n"
    updated = source_text
    applied = 0

    docclass_re = re.compile(r"(?m)^(?![ \t]*%)([ \t]*)\\documentclass\b")

    if "xcolor_colormodel" in unique_ids:
        dc_m = docclass_re.search(updated)
        if dc_m:
            before_dc = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in updated[:dc_m.start()].splitlines())
            if not re.search(r"\\RequirePackage(?:\[[^\]]*\])?\{[^}]*\bxcolor\b[^}]*\}", before_dc):
                insert_line = r"\RequirePackage{xcolor}" + eol
                updated = updated[:dc_m.start()] + insert_line + updated[dc_m.start():]
                applied += 1

    if "hyperref_hypertexnames" in unique_ids:
        doc_m = re.search(r"(?m)^(?![ \t]*%)[^\r\n]*\\begin\s*\{document\}", updated)
        preamble = updated[:doc_m.start()] if doc_m else updated
        preamble_clean = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in preamble.splitlines())
        if not re.search(r"\bhypertexnames\s*=\s*false\b", preamble_clean):
            changed_hyper = False
            hs_m = re.search(r"(?m)^(?![ \t]*%)([^\r\n]*?\\hypersetup\s*\{)", preamble)
            if hs_m:
                pos = hs_m.end()
                updated = updated[:pos] + "hypertexnames=false, " + updated[pos:]
                changed_hyper = True
            dc_m = docclass_re.search(updated)
            if dc_m:
                before_dc = "\n".join(re.sub(r"(?<!\\)%.*$", "", ln) for ln in updated[:dc_m.start()].splitlines())
                if not re.search(r"\\PassOptionsToPackage\{[^}]*hypertexnames\s*=\s*false[^}]*\}\{hyperref\}", before_dc):
                    insert_line = r"\PassOptionsToPackage{hypertexnames=false}{hyperref}" + eol
                    updated = updated[:dc_m.start()] + insert_line + updated[dc_m.start():]
                    changed_hyper = True
            if changed_hyper:
                applied += 1

    return updated, applied


@dataclass
class TurboWrite:
    main: Path
    expected: bytes
    content: bytes
    first_revision: int
    timer: Timer


class Studio:
    def __init__(self, directory, rpc_sender=None, *, allow_active_detect=False):
        self.directory = Path(directory).expanduser().resolve()
        self.renderer = Renderer(self.directory)
        self.compiler = Compiler(self.directory)
        self.annotations = Annotations(self.directory)
        self.checkpoints = Checkpoints(self.directory)
        self.projects = ProjectRegistry(self.directory)
        self.proofreader = Proofreader(self.directory)
        self.superpowers = SuperpowerEngine()
        self.allow_active_detect = bool(allow_active_detect)
        self.build_submission = RLock()
        self.lock = RLock()
        self._turbo_lock = RLock()
        self._turbo_sessions = {}
        self._turbo_writes = {}
        self._turbo_write_errors = {}
        self._turbo_revision = 0
        self.seq = int(time.time() * 1000)
        self.active = None
        self.mode = "normal"
        self.documents = {}
        self.focus = None
        self.focus_anchor = None
        self.workspace = Path.cwd()
        self.available = []
        self.client_capabilities = {}
        self.client_meta = {}
        self._rpc_sender = rpc_sender
        self._rpc_lock = Lock()
        self._rpc_seq = 0
        self._pending_rpc = {}
        self._roots_cache = None
        self._roots_cache_time = 0.0
        self._roots_fetch_lock = Lock()
        self._load_session()

    def set_client_info(self, capabilities=None, meta=None):
        with self._rpc_lock:
            self.client_capabilities = dict(capabilities) if isinstance(capabilities, dict) else {}
            self.client_meta = dict(meta) if isinstance(meta, dict) else {}
            self._roots_cache = None
            self._roots_cache_time = 0.0

    def invalidate_roots(self):
        with self._rpc_lock:
            self._roots_cache = None
            self._roots_cache_time = 0.0

    def resolve_client_response(self, message):
        req_id = message.get("id")
        with self._rpc_lock:
            slot = self._pending_rpc.get(req_id)
            if slot is None:
                return False
            slot["response"] = message
            slot["event"].set()
            return True

    def _request_client(self, method, params, timeout=0.35):
        sender = self._rpc_sender
        if sender is None:
            return None
        with self._rpc_lock:
            self._rpc_seq += 1
            req_id = f"latex-studio-{self._rpc_seq}"
            event = Event()
            slot = {"event": event, "response": None}
            self._pending_rpc[req_id] = slot
        try:
            sender({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            if not event.wait(timeout):
                return None
            response = slot["response"]
        finally:
            with self._rpc_lock:
                self._pending_rpc.pop(req_id, None)
        if not isinstance(response, dict) or "error" in response:
            return None
        return response.get("result")

    def query_client_roots(self):
        roots_cap = self.client_capabilities.get("roots")
        if roots_cap is None or roots_cap is False or self._rpc_sender is None:
            return ()
        with self._rpc_lock:
            if self._roots_cache is not None and (time.monotonic() - self._roots_cache_time) < 30.0:
                return self._roots_cache
        with self._roots_fetch_lock:
            with self._rpc_lock:
                if self._roots_cache is not None and (time.monotonic() - self._roots_cache_time) < 30.0:
                    return self._roots_cache
            result = self._request_client("roots/list", {}, timeout=0.35)
            valid_dirs = []
            if isinstance(result, dict) and isinstance(result.get("roots"), list):
                for entry in result["roots"]:
                    if not isinstance(entry, dict):
                        continue
                    directory = _uri_or_path_to_dir(entry.get("uri"))
                    if directory is not None and not _is_excluded_workspace(directory) and directory not in valid_dirs:
                        valid_dirs.append(directory)
            cached = tuple(valid_dirs)
            with self._rpc_lock:
                self._roots_cache = cached
                self._roots_cache_time = time.monotonic()
            return cached

    def resolve_session_workspace(self, meta=None):
        for candidate_meta in (meta, self.client_meta):
            directory = _extract_meta_workspace_dir(candidate_meta)
            if directory is not None:
                return str(directory)
        for candidate_meta in (meta, self.client_meta):
            conv_id = _extract_conversation_id(candidate_meta)
            if conv_id:
                resolved = resolve_conversation_workspace(conv_id)
                if resolved is not None and not _is_excluded_workspace(resolved):
                    return str(resolved)
        roots = self.query_client_roots()
        if len(roots) == 1:
            return str(roots[0])
        if len(roots) > 1:
            return None
        if self.allow_active_detect:
            detected = detect_active_agy_workspace()
            if detected is not None and not _is_excluded_workspace(detected):
                return str(detected)
        return None

    def _session_file(self):
        return self.directory / "session.json"

    def _save_session(self):
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            data = {
                "docs": {
                    str(p): {
                        "snapshots": dict(doc.snapshots),
                        "old_target": doc.old_target,
                        "diff_engine": doc.diff_engine,
                        "page_limit": doc.page_limit,
                        "target_journal": doc.target_journal,
                    }
                    for p, doc in self.documents.items()
                },
            }
            tmp = self._session_file().with_suffix(".tmp")
            retry_file_op(lambda: tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8"))
            retry_file_op(lambda: tmp.replace(self._session_file()))
        except OSError:
            pass

    def _load_session(self):
        sf = self._session_file()
        if not sf.is_file():
            return
        try:
            data = json.loads(retry_file_op(lambda: sf.read_text(encoding="utf-8")))
            for p_str, info in (data.get("docs") or {}).items():
                p = Path(p_str)
                if p.is_file():
                    doc = Document(
                        snapshots=dict(info.get("snapshots") or {}),
                        old_target=info.get("old_target"),
                        diff_engine=info.get("diff_engine") or "python",
                        page_limit=info.get("page_limit"),
                        target_journal=info.get("target_journal", ""),
                    )
                    self.documents[p] = doc
        except (OSError, ValueError, TypeError):
            pass

    def resolve_snapshot(self, build_id, tex_path=None):
        try:
            return self.renderer.get(build_id)
        except ValueError:
            pass
        # Fallback 1: active or specified document's current snapshot on disk/memory
        if tex_path:
            try:
                target_path = source_path(tex_path, self.workspace)
            except ValueError:
                target_path = None
        else:
            with self.lock:
                target_path = self.active
        with self.lock:
            target_mode = self.mode if target_path == self.active else "normal"
        if target_path:
            snap = self.snapshot_for(target_path, target_mode)
            if snap:
                return snap
            # Fallback 2: compile on demand if snapshot directory was cleaned
            outcome = self.build(target_path, wait=False, activate=(self.active is None))
            if outcome.get("build_id"):
                return self.renderer.get(outcome["build_id"])
        raise ValueError("Build snapshot is unavailable. Compile the document again.")

    def _turbo_active(self, path):
        if path is None:
            return any(session.active for session in tuple(self._turbo_sessions.values()))
        session = self._turbo_sessions.get(path)
        return bool(session and session.active)

    def _lookup_preview(self, main, snapshot, page):
        with self._turbo_lock:
            with self.lock:
                pending = {path: write.content for path, write in self._turbo_writes.items()
                           if write.main == main and read(path) == write.expected}
                record = self.documents.get(main)
                if not record or (record.show_remarks and not record.turbo_remarks) or snapshot.build_id != record.snapshots.get("normal"):
                    return pending, None
                preview = record.turbo_previews.get(page)
                if not preview or preview[0] != snapshot.build_id or self.stale(main, "normal"):
                    return pending, None
                if preview[1] is not None:
                    return pending, preview[1]
            # The last frame skipped text extraction while typing. The Turbo lock keeps the engine
            # at that frame's source, so its geometry can still be read here.
            session = self._turbo_sessions.get(main)
            try:
                lines = normalize_text_lines(session.extract_page_text(page)["lines"]) if session else None
            except (TurboError, ValueError):
                lines = None
            with self.lock:
                if lines is not None and record.turbo_previews.get(page) is preview:
                    record.turbo_previews[page] = (preview[0], lines)
            return pending, lines

    def _record_edit(self, main, changes, page, *, typing=False):
        changes = {path: (before, after) for path, (before, after) in changes.items() if before != after}
        if not changes:
            return
        now = time.monotonic() if typing and len(changes) == 1 else None
        with self.lock:
            record = self.documents.setdefault(main, Document())
            previous = record.undo[-1] if record.undo else None
            if (now is not None and previous and previous.typed_at is not None
                    and now - previous.typed_at <= TURBO_WRITE_DELAY and previous.changes.keys() == changes.keys()):
                path, (before, after) = next(iter(changes.items()))
                initial, last = previous.changes[path]
                if last == before:
                    record.undo.pop()
                    if initial != after:
                        record.undo.append(EditStep({path: (initial, after)}, page or 1, now))
                else:
                    record.undo.append(EditStep(changes, page or 1, now))
            else:
                record.undo.append(EditStep(changes, page or 1, now))
            record.redo.clear()
            self.seq += 1

    def _history_state(self, record):
        return {"can_undo": bool(record and record.undo), "can_redo": bool(record and record.redo),
                "undo_count": len(record.undo) if record else 0, "redo_count": len(record.redo) if record else 0}

    @contextmanager
    def _capture_disk_edit(self, main, paths, page):
        before = {path: path.read_bytes() for path in paths}
        try:
            yield
        finally:
            self._record_edit(main, {path: (raw, path.read_bytes()) for path, raw in before.items()}, page)

    def _write_turbo_source(self, path, timer):
        with self._turbo_lock:
            write = self._turbo_writes.get(path)
            if write is None or write.timer is not timer:
                return

        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".latex-studio-turbo-",
                                             suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(write.content)

            def replace_if_current():
                with self._turbo_lock:
                    if self._turbo_writes.get(path) is not write:
                        return
                    if path.read_bytes() != write.expected:
                        self._turbo_writes.pop(path)
                        self._turbo_write_errors[path] = (write.main, "Source changed on disk before the Turbo edit could be saved")
                        return
                    with self.lock:
                        record = self.documents.setdefault(write.main, Document())
                        inputs = record.dependencies.get("normal", {})
                        previous = record.turbo_written_hashes.get(path)
                        disk_matches_build = (
                            path not in inputs or (inputs[path] == file_stamp(path)
                            and (previous is None or previous == hashlib.sha256(write.expected).digest()))
                        )
                        os.replace(temporary, path)
                        record.turbo_disk_ahead = True
                        record.turbo_written_hashes[path] = hashlib.sha256(write.content).digest()
                        if inputs and disk_matches_build:
                            inputs[path] = file_stamp(path)
                            if not self.stale(write.main, "normal"):
                                record.last_attempted["normal"] = self.source_sig(write.main, "normal")
                        self.seq += 1
                    self._turbo_sessions[write.main].source_written(path)
                    self._turbo_write_errors.pop(path, None)
                    self._turbo_writes.pop(path)

            retry_file_op(replace_if_current)
        except OSError as exc:
            with self._turbo_lock:
                if self._turbo_writes.get(path) is write:
                    self._turbo_write_errors[path] = (write.main, f"Could not save the Turbo edit: {exc}")
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _flush_turbo_writes(self, main):
        if not self._turbo_writes:
            return
        with self._turbo_lock:
            for path, write in tuple(self._turbo_writes.items()):
                if write.main == main:
                    write.timer.cancel()
                    self._write_turbo_source(path, write.timer)
                    if path in self._turbo_write_errors:
                        raise ValueError(self._turbo_write_errors[path][1])

    def _queue_turbo_write(self, main, path, disk, updated):
        previous = self._turbo_writes.pop(path, None)
        if previous is not None:
            previous.timer.cancel()
        self._turbo_write_errors.pop(path, None)
        if disk != updated:
            first_revision = previous.first_revision if previous else self._turbo_revision
            timer = Timer(TURBO_WRITE_DELAY, lambda: self._write_turbo_source(path, timer))
            timer.daemon = True
            self._turbo_writes[path] = TurboWrite(main, disk, updated, first_revision, timer)
            timer.start()

    def _edit_source(self, main, path):
        disk = path.read_bytes()
        pending = self._turbo_writes.get(path)
        if pending and (pending.main != main or pending.expected != disk):
            raise ValueError("Source changed on disk. Select the text again.")
        return disk, pending.content if pending else disk

    def _can_turbo_action(self, record, mode, paths):
        return (mode == "normal" and record.snapshots.get("normal") and is_turbo_available()
                and all(path.suffix.lower() == ".tex" for path in paths))

    def _commit_turbo_sources(self, main, root, page, started, disk, live, changes, *, asset=None):
        record = self.documents[main]
        session = None
        synced = []
        try:
            for content in changes.values():
                content.decode("utf-8")
            session = self._turbo_session(root, main)
            session.sync_project_tex(self._turbo_writes.keys())
            self._stage_turbo_asset(session, root, main, asset)
            for path, content in changes.items():
                session.sync_full_tex(path.relative_to(root).as_posix(), content)
                synced.append(path)
            frame = self._render_turbo_frame(main, session, page, 144, started, record.snapshots["normal"])
        except (OSError, TurboError, UnicodeDecodeError):
            for path in synced:
                try:
                    session.sync_full_tex(path.relative_to(root).as_posix(), live[path])
                except TurboError:
                    break
            return None
        self._turbo_revision += 1
        for path, content in changes.items():
            self._queue_turbo_write(main, path, disk[path], content)
        self._record_edit(main, {path: (live[path], content) for path, content in changes.items()}, page)
        return {**frame, **self._history_state(record), "turbo_revision": self._turbo_revision,
                **structural_flags({path: (live[path], content) for path, content in changes.items()}, page)}

    def _action_turbo_render_page(self, main, root, page, dpi, include_text, clip_band_bp,
                                  include_band_text=False, clip_band_raster=True):
        """Render any page from the live Instant Engine buffer (no edit, no pdflatex).

        Used after a structural edit on page P so the frontend can refresh numbering on pages Q > P.
        """
        if not is_turbo_available():
            return {"ok": False, "turbo_available": False, "turbo_active": False, "fallback": "pdflatex"}
        if (type(page) is not int or not 1 <= page < 2**31 or type(dpi) is not int or not 1 <= dpi <= 1200):
            raise ValueError("Turbo needs a valid page and DPI")
        if clip_band_bp is not None and not (
                isinstance(clip_band_bp, (list, tuple)) and len(clip_band_bp) == 2
                and all(type(value) in (int, float) and math.isfinite(value) for value in clip_band_bp)
                and 0 <= clip_band_bp[0] < clip_band_bp[1]):
            raise ValueError("Turbo clip_band_bp must be [y0, y1] page points with 0 <= y0 < y1")
        started = time.perf_counter()
        with self._turbo_lock:
            session = self._turbo_sessions.get(main)
            if session is None or not session.active:
                return {"ok": False, "turbo_available": True, "turbo_active": False, "fallback": "pdflatex"}
            with self.lock:
                record = self.documents.setdefault(main, Document())
                build_id = record.snapshots.get("normal")
            try:
                count = session.frame_page_count(page)
                if page > count:
                    raise ValueError(f"Page {page} is beyond the {count}-page document")
                return self._render_turbo_frame(main, session, page, dpi, started, build_id, include_text,
                                                clip_band_bp, include_band_text, clip_band_raster)
            except TurboError as exc:
                return {"ok": False, "turbo_available": True, "turbo_active": self._turbo_active(main),
                        "fallback": "pdflatex", "error": str(exc),
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}

    @staticmethod
    def _stage_turbo_asset(session, root, main, asset):
        if asset:
            for candidate in (main.parent / asset, root / asset):
                if candidate.resolve().is_relative_to(root) and candidate.is_file():
                    session.stage_asset(candidate)
                    break

    def _turbo_session(self, root, main):
        session = self._turbo_sessions.get(main)
        if session is None:
            session = TurboSession(root, main, normal_build_dir_for(self.compiler.root, main))
            self._turbo_sessions[main] = session
            with self.lock:
                self.seq += 1
        return session

    def _render_turbo_frame(self, main, session, page, dpi, started, build_id, include_text=True, clip_band_bp=None,
                            include_band_text=False, clip_band_raster=True):
        frame = session.render_page(page, dpi, include_text=include_text, clip_band_bp=clip_band_bp,
                                    include_band_text=include_band_text, clip_band_raster=clip_band_raster)
        page_count = session.frame_page_count(page)
        lines = normalize_text_lines(frame["lines"]) if "lines" in frame else None
        text_band = frame.get("text_band_bp")
        with self.lock:
            record = self.documents[main]
            # A click lookup needs complete page geometry. It extracts it on demand after a typing frame.
            record.turbo_previews[page] = (build_id, lines if text_band is None else None)
            counts = self._history_state(record)
        timing = {"render_ms": round(frame["render_ms"], 3)}
        if lines is not None:
            timing["text_ms"] = round(frame["text_ms"], 3)
        return {"ok": True, "turbo": True, "page": page, "build_id": build_id,
                "png_b64": base64.b64encode(frame["png"]).decode("ascii"),
                "dpi": dpi, "band_bp": frame["band_bp"], "band_px": frame.get("band_px"),
                "page_px": frame.get("page_px"), "page_height_bp": frame["page_height_bp"],
                "page_count": page_count, "turbo_revision": self._turbo_revision, **counts,
                **({"text_lines": lines} if lines is not None else {}),
                **({"text_band_bp": text_band} if text_band is not None else {}), **timing,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}

    def _action_turbo_insert(self, main, root, target, page, mode, sha, options, show):
        record = self.documents.setdefault(main, Document())
        if not self._can_turbo_action(record, mode, (target, main)):
            return None
        started = time.perf_counter()
        disk, live = {}, {}
        for path in dict.fromkeys((target, main)):
            disk[path], live[path] = self._edit_source(main, path)
        if sha is not None and hashlib.sha256(live[target]).hexdigest() != sha:
            raise ValueError("源码文件已在外部发生变动，请重新定位插入位置")
        changes = plan_insert_at_anchor(target, main, root, source_overrides=live, **options)
        payload = options["payload"] if options["insert_kind"] == "figure" else {}
        asset = payload.get("path") or payload.get("figure_path") or payload.get("file")
        frame = self._interactive_turbo_sources(main, root, page, started, disk, live, changes, show, asset=asset)
        return {**frame, "source_sha256": hashlib.sha256(changes[target]).hexdigest()} if frame else None

    def _interactive_turbo_sources(self, main, root, page, started, disk, live, changes, show, *, asset=None):
        record = self.documents[main]
        if show or record.show_remarks:
            return self._action_turbo_remarks(main, root, page, "normal", show, changes=changes, asset=asset)
        return self._commit_turbo_sources(main, root, page, started, disk, live, changes, asset=asset)

    def _action_turbo_remarks(self, main, root, page, mode, show, edit=None, *, changes=None, asset=None):
        record = self.documents.setdefault(main, Document())
        build_id = record.snapshots.get("normal")
        if mode != "normal" or not build_id or not is_turbo_available():
            return None
        started = time.perf_counter()
        with self._turbo_lock:
            paths = [main, *(path for path in sorted(record.dependencies.get("normal", {}))
                             if path != main and path.is_relative_to(root) and path.suffix.lower() == ".tex"
                             and path.is_file() and is_content_source(path))]
            clean, disk_sources, instrumented, remarks = {}, {}, {}, []
            changes = dict(changes or {})
            session = None
            before = {}
            try:
                session = self._turbo_session(root, main)
                session.sync_project_tex(self._turbo_writes.keys())
                for path in dict.fromkeys([*(paths if show else ()), *record.turbo_notes, *changes, *([edit[0]] if edit else [])]):
                    disk_sources[path], clean[path] = self._edit_source(main, path)
                if edit:
                    target, line, new_text = edit
                    changes[target] = edit_remark_bytes(clean[target], line, new_text)
                for content in changes.values():
                    content.decode("utf-8")
                before = dict(clean)
                clean.update(changes)
                if show:
                    for path, raw in reversed(tuple(clean.items())):
                        source, _ = decode_source(raw)
                        note_tex, meta = instrument_tex_with_remarks(
                            source, file_path=str(path), first_index=len(remarks) + 1,
                            load_color=path == main and bool(remarks),
                        )
                        if note_tex != source:
                            instrumented[path] = note_tex.encode("utf-8")
                        remarks.extend(meta)
                # Restore sources whose final remark was removed, or when hiding all remarks.
                self._stage_turbo_asset(session, root, main, asset)
                for path in record.turbo_notes.keys() | instrumented.keys() | changes.keys():
                    session.sync_full_tex(path.relative_to(root).as_posix(), instrumented.get(path, clean[path]))
                frame = self._render_turbo_frame(main, session, page, 144, started, build_id)
                self._turbo_revision += 1
                if changes:
                    for path, updated in changes.items():
                        self._queue_turbo_write(main, path, disk_sources[path], updated)
                    self._record_edit(main, {path: (before[path], updated) for path, updated in changes.items()}, page)
            except (OSError, TurboError, UnicodeDecodeError):
                for path, raw in before.items():
                    try:
                        session.sync_full_tex(path.relative_to(root).as_posix(), record.turbo_notes.get(path, raw))
                    except TurboError:
                        break
                return None
            located = locate_turbo_remarks(frame["text_lines"], remarks, page)
            with self.lock:
                if record.turbo_notes != instrumented:
                    record.rendered_remarks = []
                    record.turbo_previews = {page: record.turbo_previews[page]}
                record.turbo_notes = instrumented
                record.turbo_remarks = show
                record.show_remarks = show
                record.remarks_count = len(remarks) if show else self._count_remarks(main)
                record.rendered_remarks = [r for r in record.rendered_remarks if r["page"] != page] + located if show else []
                self.seq += 1
            return {**frame, **self._history_state(record), "turbo_revision": self._turbo_revision,
                    **structural_flags({path: (before[path], updated) for path, updated in changes.items()}, page),
                    "show_remarks": show, "rendered_remarks": record.rendered_remarks,
                    "remarks_count": record.remarks_count, "state_seq": self.seq,
                    "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}

    def _restore_history(self, main, root, action, page, dpi, doc_mode):
        started = time.perf_counter()
        with self._turbo_lock:
            with self.lock:
                record = self.documents.setdefault(main, Document())
                undoing = action == "undo"
                steps, opposite = (record.undo, record.redo) if undoing else (record.redo, record.undo)
                if not steps:
                    return {"ok": False, "reason": "empty_history", **self._history_state(record)}
                step = steps[-1]
                mode = doc_mode or (self.mode if main == self.active else "normal")
                show_remarks = record.show_remarks
                build_id = record.snapshots.get("normal")
            page = page or step.page
            changes = {}
            for path, (before, after) in step.changes.items():
                disk = path.read_bytes()
                pending = self._turbo_writes.get(path)
                current, restored = (after, before) if undoing else (before, after)
                if ((pending.content if pending else disk) != current
                        or (pending and (pending.main != main or pending.expected != disk))):
                    raise ValueError("Source changed since the edit. Undo or redo would overwrite newer changes.")
                changes[path] = (disk, current, restored)

            use_turbo = (mode == "normal" and not show_remarks and is_turbo_available()
                         and all(path.suffix.lower() == ".tex" for path in changes))
            stored = False
            if use_turbo:
                try:
                    session = self._turbo_session(root, main)
                    session.sync_project_tex(self._turbo_writes.keys())
                    for path, (_, _, restored) in changes.items():
                        restored.decode("utf-8")
                        session.sync_full_tex(path.relative_to(root).as_posix(), restored)
                    self._turbo_revision += 1
                    for path, (disk, _, restored) in changes.items():
                        self._queue_turbo_write(main, path, disk, restored)
                    stored = True
                except (TurboError, UnicodeDecodeError):
                    # Sync any buffers already changed by this attempt back to their live contents.
                    if main in self._turbo_sessions:
                        for path, (_, current, _) in changes.items():
                            try:
                                self._turbo_sessions[main].sync_full_tex(path.relative_to(root).as_posix(), current)
                            except TurboError:
                                break
            if not stored:
                self._flush_turbo_writes(main)
                completed = []
                try:
                    for path, (_, current, restored) in changes.items():
                        self._replace_edit_bytes(path, current, restored)
                        completed.append((path, restored, current))
                except (OSError, ValueError):
                    for path, restored, current in reversed(completed):
                        self._replace_edit_bytes(path, restored, current)
                    raise

            with self.lock:
                steps.pop()
                step.typed_at = None
                if record.undo:
                    record.undo[-1].typed_at = None
                opposite.append(step)
                if not stored:
                    record.turbo_previews.clear()
                self.seq += 1

            if stored:
                try:
                    frame = self._render_turbo_frame(main, session, page, dpi, started, build_id)
                    restored = next(iter(changes.values()))[2]
                    return {**frame, "source_sha256": hashlib.sha256(restored).hexdigest(),
                            **structural_flags({path: (current, target)
                                                for path, (_, current, target) in changes.items()}, page)}
                except TurboError:
                    self._flush_turbo_writes(main)
        if mode == "diff" and record.old_target:
            self.diff(record.old_target, str(main), engine=record.diff_engine, open_in_viewer=False,
                      origin="app", wait=False)
        else:
            self.build(main, wait=False, show_remarks=show_remarks, activate=False, origin="app")
        return self.state(tex_path=main, doc_mode=mode, override_path=True, include_text_layer=True)

    @staticmethod
    def _replace_edit_bytes(path, expected, updated):
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".latex-studio-edit-",
                                         suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
        try:
            temporary.write_bytes(updated)

            def replace():
                if path.read_bytes() != expected:
                    raise ValueError("Source changed on disk. Select the text again.")
                os.replace(temporary, path)

            retry_file_op(replace)
        finally:
            temporary.unlink(missing_ok=True)

    def _turbo_edit_frame(self, tex_path, page, byte_offset, delete_len, insert_text, dpi, include_text,
                          char_span=None, file=None, source_sha256=None, typing=False, clip_band_bp=None, flush_source=False,
                          include_band_text=False, clip_band_raster=True):
        if not is_turbo_available():
            return {"ok": False, "turbo_available": False, "turbo_active": False, "fallback": "pdflatex"}
        if (type(page) is not int or not 1 <= page < 2**31 or type(dpi) is not int or not 1 <= dpi <= 1200 or
                not isinstance(insert_text, str) or
                (char_span is None and (type(byte_offset) is not int or type(delete_len) is not int))):
            raise ValueError("Turbo needs a valid page, DPI, edit range and insert_text")
        if clip_band_bp is not None and not (
                isinstance(clip_band_bp, (list, tuple)) and len(clip_band_bp) == 2
                and all(type(value) in (int, float) and math.isfinite(value) for value in clip_band_bp)
                and 0 <= clip_band_bp[0] < clip_band_bp[1]):
            raise ValueError("Turbo clip_band_bp must be [y0, y1] page points with 0 <= y0 < y1")
        started = time.perf_counter()
        document = self.current_path(tex_path)
        root = (find_project_root(document) or document.parent).resolve()
        manifest = read_manifest(root)
        main = (root / manifest["main_tex"]).resolve() if manifest and file is None else document
        path = source_path(file, root) if file else document
        rel = path.relative_to(root).as_posix()
        accepted = False
        metadata = {}
        with self._turbo_lock:
            try:
                with self.lock:
                    record = self.documents.setdefault(main, Document())
                    build_id = record.snapshots.get("normal")
                session = self._turbo_session(root, main)
                current = path.read_bytes()
                previous = self._turbo_writes.get(path)
                if previous is not None and current != previous.expected:
                    previous.timer.cancel()
                    self._turbo_writes.pop(path)
                    session.sync_full_tex(rel, current)
                    self._turbo_write_errors[path] = (main, "Source changed on disk before the Turbo edit could be saved")
                    raise ValueError(self._turbo_write_errors[path][1])
                live = previous.content if previous else current
                if source_sha256 and hashlib.sha256(live).hexdigest() != source_sha256:
                    raise ValueError("Source changed before the Turbo edit. Select the text again.")
                if char_span is not None:
                    decoded = live.decode("utf-8")
                    if (len(char_span) != 2 or any(type(offset) is not int for offset in char_span)
                            or not 0 <= char_span[0] <= char_span[1] <= len(decoded)):
                        raise ValueError("Turbo character span is outside the source buffer")
                    byte_offset, byte_end = utf8_byte_span(decoded, *char_span)
                    delete_len = byte_end - byte_offset
                session.sync_project_tex(self._turbo_writes.keys())
                if previous is None:
                    current.decode("utf-8")
                session.sync_full_tex(rel, live)
                preamble = None
                if r"\sout{" in insert_text or r"\textcolor{" in insert_text or r"\color{" in insert_text:
                    main_disk = main.read_bytes() if main != path else current
                    main_write = self._turbo_writes.get(main)
                    if main_write and main_disk != main_write.expected:
                        raise ValueError("Main source changed before the Turbo formatting edit")
                    main_live = main_write.content if main_write else main_disk
                    _, needs_package = _ensure_preamble_packages(main_live.decode("utf-8"), insert_text)
                    if needs_package:
                        preamble = main_disk, main_live
                updated = session.apply_change(rel, byte_offset, delete_len, insert_text)
                paragraph_layout = (_paragraph_break_count(live.decode("utf-8")) !=
                                    _paragraph_break_count(updated.decode("utf-8")))
                if paragraph_layout:
                    dpi, include_text, clip_band_bp = 144, True, None
                changes = {path: (live, updated)}
                if preamble is not None:
                    main_disk, main_live = preamble
                    main_updated = updated if main == path else main_live
                    with_packages, _ = _ensure_preamble_packages(main_updated.decode("utf-8"), insert_text)
                    main_updated = with_packages.encode("utf-8")
                    session.sync_full_tex(main.relative_to(root).as_posix(), main_updated)
                    if main == path:
                        updated = main_updated
                    else:
                        changes[main] = (main_live, main_updated)
                if updated != live or preamble is not None:
                    self._turbo_revision += 1
                    changes[path] = (live, updated)
                    if main != path and preamble is not None:
                        self._queue_turbo_write(main, main, main_disk, main_updated)
                    self._record_edit(main, changes, page, typing=typing and not _PARAGRAPH_BREAK_RE.search(insert_text))
                    self._queue_turbo_write(main, path, current, updated)
                    if not any(write.main == main for write in self._turbo_writes.values()):
                        # An edit burst can end at the already compiled disk contents.
                        with self.lock:
                            record = self.documents.get(main)
                            if record and not self.stale(main, "normal"):
                                record.turbo_revision = self._turbo_revision
                                self.seq += 1
                accepted = True
                metadata = {"source_sha256": hashlib.sha256(updated).hexdigest(), "byte_len": len(updated),
                            "delta_bytes": len(updated) - len(live), "turbo_revision": self._turbo_revision,
                            **structural_flags({path: (live, updated)}, page)}
                if flush_source:
                    self._flush_turbo_writes(main)
                return {**self._render_turbo_frame(main, session, page, dpi, started, build_id, include_text,
                                                   clip_band_bp, include_band_text, clip_band_raster), **metadata}
            except TurboError as exc:
                return {"ok": False, "turbo_available": True, "turbo_active": self._turbo_active(main),
                        "fallback": "pdflatex", "edit_applied": accepted, "error": str(exc), **metadata,
                        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3)}

    def close(self):
        with self._rpc_lock:
            for slot in self._pending_rpc.values():
                slot["event"].set()
            self._pending_rpc.clear()
        with self._turbo_lock:
            for path, write in tuple(self._turbo_writes.items()):
                write.timer.cancel()
                self._write_turbo_source(path, write.timer)
            for session in set(self._turbo_sessions.values()):
                session.close()
            self._turbo_sessions.clear()
        self.compiler.close()
        self.renderer.close()

    def select(self, path, mode):
        with self.lock:
            self.documents.setdefault(path, Document())
            if self.active != path or self.mode != mode:
                self.active, self.mode = path, mode
                self.focus = None
                self.focus_anchor = None
                self.seq += 1

    def snapshot_for(self, path, mode):
        document = self.documents.get(path)
        snapshot = document.snapshots.get(mode) if document else None
        if snapshot:
            try:
                return self.renderer.get(snapshot)
            except ValueError:
                pass
        return None

    def stale(self, path, mode):
        record = self.documents.get(path)
        inputs = record.dependencies.get(mode, {}) if record else {}
        hashes = record.turbo_written_hashes if record and mode == "normal" else {}
        return bool(path and (not inputs or any(
            file_stamp(source) != stamp or (source in hashes and hashlib.sha256(read(source)).digest() != hashes[source])
            for source, stamp in inputs.items()
        )))

    def source_sig(self, path, mode):
        record = self.documents.get(path)
        deps = sorted((record.dependencies.get(mode) or {}).keys(), key=str) if record else []
        hashes = record.turbo_written_hashes if record and mode == "normal" else {}

        def stamp(source):
            stat = file_stamp(source)
            return (*stat, hashlib.sha256(read(source)).digest()) if stat and source in hashes else stat

        return (stamp(path), tuple((str(source), stamp(source)) for source in deps))

    def current_path(self, value=None):
        if value:
            return source_path(value, self.workspace)
        with self.lock:
            if self.active is None:
                raise ValueError("Open a .tex document first")
            return self.active

    def _count_remarks(self, path):
        try:
            raw = read(path)
            if not raw:
                return 0
            text, _ = decode_source(raw)
            return len(extract_human_remarks(text, str(path)))
        except OSError:
            return 0

    def public_doc(self, path, mode):
        record = self.documents[path]
        use_notes = bool(mode == "normal" and record.show_remarks and not record.turbo_remarks and self.snapshot_for(path, "notes"))
        effective_mode = "notes" if use_notes else mode
        snapshot = self.snapshot_for(path, effective_mode)
        if not record.turbo_remarks:
            record.remarks_count = self._count_remarks(path)
        rendered = list(record.rendered_remarks) if (mode == "normal" and record.show_remarks) else []
        if snapshot and effective_mode in ("normal", "notes") and effective_mode not in record.rendered_figures:
            try:
                proj_root = find_project_root(path) or path.parent
                scanned = scan_includegraphics(path, proj_root)
                record.rendered_figures[effective_mode] = locate_rendered_figures(snapshot.pdf, snapshot.index, scanned)
            except Exception:
                record.rendered_figures[effective_mode] = []
        rendered_figs = list(record.rendered_figures.get(effective_mode, ())) if effective_mode in ("normal", "notes") else []
        pending = self._turbo_writes.get(path)
        raw = read(path)
        source, _ = decode_source(pending.content if pending and pending.expected == raw else raw)
        preamble = "\n".join(map(_strip_tex_comment, source.splitlines()))
        document_class = re.search(r"\\documentclass\s*(?:\[([^\]]*)\]\s*)?\{\s*([^\s{}]+)\s*\}", preamble)
        return {
            "tex_path": str(path), "doc_mode": mode, "document_class": document_class[2] if document_class else "",
            "document_class_options": [option.strip() for option in document_class[1].split(",")]
            if document_class and document_class[1] else [],
            "normal_build_id": record.snapshots.get("normal") if self.snapshot_for(path, "normal") else None,
            "diff_build_id": record.snapshots.get("diff") if self.snapshot_for(path, "diff") else None,
            "build_id": snapshot.build_id if snapshot else None,
            "turbo_revision": record.turbo_revision if effective_mode == "normal" else 0,
            "turbo_preserve_preview": effective_mode == "normal" and record.turbo_preserve_preview,
            "page_count": len(snapshot.page_fps) if snapshot else 0,
            "page_limit": record.page_limit,
            "target_journal": record.target_journal,
            "show_remarks": bool(mode == "normal" and record.show_remarks),
            "turbo_remarks": mode == "normal" and record.turbo_remarks,
            "remarks_count": record.remarks_count,
            "rendered_remarks": rendered,
            "rendered_figures": rendered_figs,
            "page_sizes_bp": snapshot.page_sizes if snapshot else [], "page_fps": snapshot.page_fps if snapshot else [],
            **{key: record.info.get(effective_mode, record.info.get(mode, {})).get(key, default) for key, default in (
                ("timing_ms", 0), ("pass_count", 0), ("used_fmt", False), ("workshop_conflict_warning", None)
            )},
        }

    def scan(self, workspace):
        candidates = discover(workspace)
        with self.lock:
            if workspace != self.workspace or candidates != self.available:
                self.workspace, self.available = workspace, candidates
                self.seq += 1

    def project_journal(self, path, manifest, *, overwrite=False):
        if manifest is not None:
            with self.lock:
                record = self.documents.setdefault(path, Document())
                if overwrite or not record.target_journal:
                    record.target_journal = manifest.get("target_journal", "")

    def state(self, since_seq=None, include_text_layer=False, workspace_dir=None, tex_path=None, doc_mode=None,
              isolated=False, auto_compile=False, *, compact=False, override_path=False, since_checkpoints_seq=None,
              _meta=None, _fallback_available=None):
        scoped_files = None
        bound_workspace = None
        trigger_auto = None
        trigger_initial = None
        mounted = None
        cleaned_ws = _clean_path_arg(workspace_dir) if workspace_dir else ""
        if not cleaned_ws and not tex_path and not override_path:
            cleaned_ws = self.resolve_session_workspace(_meta) or ""
        if cleaned_ws:
            directory = Path(cleaned_ws).expanduser().resolve()
            bound_workspace = str(directory)
            if since_seq is None or include_text_layer:
                scoped_files = discover(directory)
            if isolated and not tex_path and not override_path:
                manifest = read_manifest(directory)
                if manifest and (directory / manifest["main_tex"]).is_file():
                    mounted = (directory / manifest["main_tex"]).resolve()
                    self.project_journal(mounted, manifest)
            if not isolated:
                self.scan(directory)
        elif not isolated and not self.available and since_seq is None:
            self.scan(self.workspace)
        with self.lock:
            if override_path:
                path = tex_path
                mode = doc_mode or "normal"
            elif tex_path:
                path = source_path(tex_path, Path(bound_workspace) if bound_workspace else self.workspace)
                self.documents.setdefault(path, Document())
                mode = doc_mode if doc_mode in ("normal", "diff") else (self.mode if path == self.active else "normal")
            elif isolated or bound_workspace:
                path, mode = mounted, "normal"
            else:
                path, mode = self.active, self.mode
            if path and not bound_workspace and isolated:
                bound_workspace = str(find_project_root(path) or path.parent)
            busy = self.compiler.busy(path) if isolated and path else (not isolated and self.compiler.busy())
            stale = self.stale(path, mode)
            record = self.documents.get(path) if path else None
            if auto_compile and path and mode == "normal" and stale and not busy and record and record.snapshots.get("normal"):
                sig = self.source_sig(path, "normal")
                if sig != record.last_attempted.get("normal"):
                    stamps = [sig[0], *(item[1] for item in sig[1])]
                    latest_mtime = max((s[0] for s in stamps if s), default=0)
                    if time.time_ns() - latest_mtime >= 350_000_000:
                        record.last_attempted["normal"] = sig
                        trigger_auto = path
                        busy = True
            elif (
                isolated and mounted and mode == "normal" and not busy
                and self.snapshot_for(mounted, "normal") is None
                and (auto_compile or self.allow_active_detect)
            ):
                record = self.documents.setdefault(mounted, Document())
                sig = self.source_sig(mounted, "normal")
                if sig != record.last_attempted.get("normal"):
                    record.last_attempted["normal"] = sig
                    trigger_initial = mounted
                    busy = True
            state = {"backend_api_version": 5,
                     "changed": since_seq != self.seq or include_text_layer or bool(trigger_auto) or bool(trigger_initial),
                     "state_seq": self.seq, "stale_source": stale, "build_in_progress": busy}
            if path:
                checkpoint_status = self.checkpoints.status(path)
                state.update(checkpoints_seq=checkpoint_status["checkpoints_seq"],
                             checkpoint_head_id=checkpoint_status["head_id"],
                             checkpoint_count=checkpoint_status["checkpoint_count"])
                if since_checkpoints_seq is not None and since_checkpoints_seq != state["checkpoints_seq"]:
                    state["changed"] = True
            if not state["changed"]:
                return state
            state.update(self._history_state(record))
            use_notes = bool(path and record and mode == "normal" and record.show_remarks and not record.turbo_remarks
                             and self.snapshot_for(path, "notes"))
            snapshot = self.snapshot_for(path, "notes" if use_notes else mode) if path else None
            document = self.public_doc(path, mode) if path else None
            diag = record.info.get("notes" if use_notes else mode, record.info.get(mode, {})).get("diagnostics") if record else None
            layout_alerts = record.layout_alerts if record and mode == "normal" else []
            show_remarks_flag = bool(document["show_remarks"]) if document else False
            remarks_count_val = int(document["remarks_count"]) if document else 0
            rendered_remarks_val = list(document["rendered_remarks"]) if document else []
            rendered_figures_val = list(document["rendered_figures"]) if document else []
            focus = (record.focus if record and record.focus else (self.focus if path and path == self.active else None))
            if scoped_files is not None:
                files = scoped_files
            elif bound_workspace:
                files = discover(Path(bound_workspace))
            elif isolated:
                files = list(_fallback_available) if _fallback_available else []
            else:
                files = self.available
            recent_files = [str(p) for p in self.documents if p.is_file()] if not isolated and not bound_workspace else []
        turbo_available = is_turbo_available()
        state.update(turbo_available=turbo_available,
                     turbo_active=turbo_available and mode == "normal" and not show_remarks_flag
                     and path is not None and self._turbo_active(path))
        if trigger_auto is not None:
            self.build(trigger_auto, activate=False, background=True, origin="auto", expected_sig=sig)
        elif trigger_initial is not None:
            self.build(trigger_initial, activate=False, background=True, origin="auto")
        if isolated:
            if bound_workspace:
                bound_resolved = Path(bound_workspace).resolve()
                projects = [p for p in self.projects.list_projects()
                            if Path(p["project_dir"]).resolve() == bound_resolved]
            else:
                projects = []
        else:
            projects = self.projects.list_projects()
        state.update(has_project_file=bool(bound_workspace and read_manifest(Path(bound_workspace))),
                     projects=projects[:10] if compact else projects)
        if compact:
            if document:
                document = {key: value for key, value in document.items()
                            if key not in ("page_fps", "page_sizes_bp", "rendered_remarks", "rendered_figures")}
            if diag:
                diag = {"error_count": diag["error_count"], "warnings_count": diag["warnings_count"],
                        "first_error": {**diag["first_error"], "message": diag["first_error"]["message"][:600]}
                        if diag["first_error"] else None}
            state.update(available_tex_files=[name[:700] for name in files[:25]],
                         recent_tex_files=[name[:700] for name in recent_files[:15]],
                         workspace_dir=bound_workspace,
                         active_doc=document, diagnostics=diag, focus_target=focus,
                         compiling=busy, busy=busy,
                         show_remarks=show_remarks_flag, remarks_count=remarks_count_val)
            if len(json.dumps(state, ensure_ascii=False).encode("utf-8")) >= 59_000:
                state.update(available_tex_files=[], recent_tex_files=[], diagnostics=None, projects=[])
                if document:
                    document["tex_path"] = document["tex_path"][:8000]
            return state
        entries = self.annotations.apply("list", path) if path else []
        state.update(available_tex_files=files, recent_tex_files=recent_files, workspace_dir=bound_workspace,
                     active_doc=document, diagnostics=diag, layout_alerts=layout_alerts,
                     compiling=busy, busy=busy,
                     show_remarks=show_remarks_flag, remarks_count=remarks_count_val,
                     rendered_remarks=rendered_remarks_val, rendered_figures=rendered_figures_val,
                     outline=snapshot.outline if snapshot else [], annotations=self.annotations.project(entries, snapshot),
                     focus_target=focus, text_layer=snapshot.text_layer() if snapshot and include_text_layer else None)
        return state

    def build(self, path, *, full_clean=False, wait=True, use_fmt=True, diff=None, activate=True,
              background=False, origin="auto", note=None, new_text=None, expected_sig=None, show_remarks=False):
        with self.build_submission:
            if expected_sig is not None:
                with self.lock:
                    if expected_sig != self.source_sig(path, "normal") or not self.stale(path, "normal"):
                        return None
            elif origin in ("agent", "app"):
                self._flush_turbo_writes(path)
            request = self._submit_build(
                path, full_clean, use_fmt, diff, activate, origin, note, new_text, show_remarks=show_remarks
            )
        if background:
            return request
        return (request.final if wait else request.first).result()

    def _submit_build(self, path, full_clean, use_fmt, diff, activate, origin, note, new_text, *, show_remarks=False):
        mode = "diff" if diff else ("notes" if show_remarks else "normal")
        if activate and mode != "notes":
            self.select(path, mode)
        elif activate and mode == "notes":
            self.select(path, "normal")
        old, engine = diff if diff else (None, None)
        revision = hashlib.sha256(json.dumps([old, new_text]).encode()).hexdigest() if diff else ""
        with self.lock:
            before = self.snapshot_for(path, mode)
            document = self.documents.setdefault(path, Document())
            document.last_attempted[mode] = self.source_sig(path, mode)
            dependencies = tuple(document.dependencies.get(mode, ()))
        key = (path, mode, full_clean, use_fmt, revision, engine, file_stamp(path),
               tuple((file, file_stamp(file)) for file in dependencies), origin, note)
        stats = {"insertions": 0, "deletions": 0}
        notes_meta_holder = {"remarks": []}

        def compile_job(request):
            with self._turbo_lock:
                for source, write in tuple(self._turbo_writes.items()):
                    if write.main == path and read(source) != write.expected:
                        write.timer.cancel()
                        self._turbo_writes.pop(source)
                        self._turbo_write_errors[source] = (path, "Source changed on disk before the Turbo edit could be saved")
                        with self.lock:
                            self.documents[path].turbo_previews.clear()
                pending_revisions = [write.first_revision for write in self._turbo_writes.values() if write.main == path]
                turbo_revision = min(pending_revisions, default=self._turbo_revision + 1) - 1
                if (session := self._turbo_sessions.get(path)) is not None:
                    try:
                        session.sync_project_tex(self._turbo_writes.keys(), discover=True)
                        with self.lock:
                            tracked = tuple(self.documents[path].turbo_written_hashes.items())
                        for source, digest in tracked:
                            if source not in self._turbo_writes and source.is_file():
                                raw = source.read_bytes()
                                if hashlib.sha256(raw).digest() != digest:
                                    session.sync_full_tex(source.relative_to(session.project_dir).as_posix(), raw)
                    except (OSError, TurboError):
                        pass  # A concurrent disk edit can be picked up on the next request.
            started_ns = time.time_ns()
            before_stamps = {file: file_stamp(file) for file in dependencies}
            with self.lock:
                record = self.documents[path]
                preserve_turbo = bool(before and mode == "normal" and not self.stale(path, mode))
                baseline_alerts = record.layout_alerts
                baseline_values = record.previous_layout_fingerprints
                baseline_sources = record.layout_sources

            def prepare_diff(directory):
                # SyncTeX input paths stay valid across different diff revisions.
                variant = hashlib.sha256((revision + engine).encode() + read(path)).hexdigest()
                directory = directory.parent / "sources" / directory.name / variant
                directory.mkdir(parents=True, exist_ok=True)
                source, changes = write_diff(directory, old, path, engine, request.cancel, new_text=new_text)
                stats.update(changes)
                return source

            def prepare_notes(directory):
                raw_bytes = read(path)
                text, enc = decode_source(raw_bytes)
                instrumented, remarks_meta = instrument_tex_with_remarks(
                    text, file_path=str(path), is_unicode_engine=False
                )
                notes_meta_holder["remarks"] = remarks_meta
                variant = hashlib.sha256(instrumented.encode("utf-8")).hexdigest()[:24]
                src_dir = (directory.parent / "sources" / directory.name / variant).resolve()
                src_dir.mkdir(parents=True, exist_ok=True)
                dest = (src_dir / path.name).resolve()
                dest.write_bytes(instrumented.encode(enc, errors="replace"))
                return dest

            def publish(info, pdf, synctex, source, inputs, source_hash):
                snapshot = self.renderer.snapshot(pdf, synctex, source, path.parent) if pdf else None
                with self.lock:
                    focus = self.focus if snapshot and self.active == path and self.mode == mode else None
                    anchor = self.focus_anchor if focus else None
                projected = None
                if anchor and (anchor[0] or anchor[1]):
                    try:
                        projected = snapshot.forward(None, *anchor)
                    except (OSError, ValueError):
                        pass
                if request.cancel.is_set():
                    raise Cancelled("Build superseded")
                prior_pages = before.page_fps if before else []
                pages = snapshot.page_fps if snapshot else prior_pages
                dirty = [i + 1 for i, fp in enumerate(pages) if i >= len(prior_pages) or fp != prior_pages[i]]
                guard = None
                if mode == "normal":
                    def build_matches(files):
                        return (files.get(path.name) == source_hash and
                                all(file_stamp(file) == stamp for file, stamp in inputs.items()) and
                                all(file_stamp(file) == stamp for file, stamp in before_stamps.items()) and
                                all(stamp is None or stamp[0] <= started_ns for stamp in inputs.values()))

                    stale_build = (any(file_stamp(file) != stamp for file, stamp in inputs.items()) or
                                   any(file_stamp(file) != stamp for file, stamp in before_stamps.items()) or
                                   any(stamp and stamp[0] > started_ns for stamp in inputs.values()))
                    self.checkpoints.record(path, dep_files=inputs.keys(), origin=origin, label=note,
                                            build_id=snapshot.build_id if snapshot and not stale_build else None,
                                            build_matches=build_matches)
                    if stale_build and before and path in self._turbo_sessions:
                        # Keep the prior SyncTeX/PDF pair until compilation sees stable disk inputs.
                        snapshot, pages, dirty = None, prior_pages, []
                    aux_text = "\n".join(read(aux).decode(errors="replace") for aux in sorted(synctex.parent.rglob("*.aux")))
                    bibliography_logs = aux_text, read(synctex.with_name("studio.blg")).decode(errors="replace")
                    if snapshot and not stale_build:
                        sources = {str(path.parent / rel): raw.decode("utf-8", errors="replace")
                                   for rel, raw in manuscript_sources(path, inputs).items() if rel.lower().endswith(".tex")}
                        with self.lock:
                            page_limit = self.documents[path].page_limit
                        # Rescan only pages changed relative to the prior published build.
                        guard = analyze_layout(snapshot, info["diagnostics"], dirty_pages=dirty if before else None,
                                               page_limit=page_limit, tex_sources=sources,
                                               old_tex=baseline_sources, origin=origin)
                        analyzed_pages = set(guard["scanned_pages"])
                        retained = [a for a in baseline_alerts if a["kind"] == "margin_protrusion"
                                    and a["page"] <= len(pages) and a["page"] not in analyzed_pages
                                    and a["page"] not in dirty]
                        guard["layout_alerts"] = retained + guard["layout_alerts"]
                        values, new_alerts, preexisting = alert_delta(guard["layout_alerts"], baseline_values)
                        # A truncated scan cannot establish that an older warning disappeared.
                        if guard["truncated"]:
                            values = {**baseline_values, **values}
                        if origin == "agent":
                            guard["agent_new_alerts"] = new_alerts
                            guard["preexisting_count"] = preexisting
                located_remarks = []
                if mode == "notes" and snapshot:
                    located_remarks = locate_rendered_remarks(
                        snapshot.pdf, notes_meta_holder["remarks"], synctex_index=snapshot.index
                    )
                located_figures = None
                if mode in ("normal", "notes") and snapshot:
                    try:
                        proj_root = find_project_root(path) or path.parent
                        scanned_figs = scan_includegraphics(path, proj_root)
                        located_figures = locate_rendered_figures(snapshot.pdf, snapshot.index, scanned_figs)
                    except Exception:
                        located_figures = []
                with self.lock:
                    record = self.documents.setdefault(path, Document())
                    record.info[mode] = info
                    if located_figures is not None:
                        record.rendered_figures[mode] = located_figures
                    if mode == "normal":
                        record.bibliography_logs = bibliography_logs
                        record.remarks_count = self._count_remarks(path)
                        if guard:
                            record.layout_alerts = guard["layout_alerts"]
                            record.layout_sources = sources
                            record.previous_layout_fingerprints = values
                        elif snapshot and snapshot.build_id != record.snapshots.get(mode):
                            record.layout_alerts = []
                    elif mode == "notes":
                        record.remarks_count = len(notes_meta_holder["remarks"])
                        if snapshot:
                            record.rendered_remarks = located_remarks
                            record.notes_source_hash = source_hash
                            record.show_remarks = True
                            record.turbo_remarks = False
                    if snapshot:
                        previous = record.snapshots.get(mode)
                        record.snapshots[mode] = snapshot.build_id
                        record.dependencies[mode] = inputs
                        record.hashes[mode] = source_hash
                        if mode == "normal" and not stale_build:
                            record.turbo_revision = turbo_revision
                            record.turbo_preserve_preview = preserve_turbo
                            if preserve_turbo:
                                record.turbo_previews = {page: (snapshot.build_id, lines)
                                                         for page, (base, lines) in record.turbo_previews.items()
                                                         if base == previous}
                            else:
                                record.turbo_previews.clear()
                            if all(file_stamp(file) == stamp for file, stamp in inputs.items()):
                                record.turbo_disk_ahead = False
                                record.turbo_written_hashes.clear()
                    record.last_attempted[mode] = self.source_sig(path, mode)
                    if mode == "normal" and stale_build and path in self._turbo_sessions:
                        record.last_attempted[mode] = None
                    if snapshot:
                        if self.active == path and self.mode == mode and self.focus and self.focus["build_id"] == previous:
                            target_page = projected["page"] if projected and self.focus is focus else self.focus["page"]
                            if target_page and target_page <= len(snapshot.page_fps):
                                rects = projected["rects_bp"] if projected and self.focus is focus else []
                                self.focus = {**self.focus, "page": target_page, "rects_bp": rects,
                                              "build_id": snapshot.build_id, "seq": self.seq + 1}
                            else:
                                self.focus = None
                                self.focus_anchor = None
                    self.seq += 1
                    current = snapshot or self.snapshot_for(path, mode)
                    sequence = self.seq
                    self._save_session()
                result = {**info, "build_id": current.build_id if current else None, "state_seq": sequence,
                          "tex_path": str(path), "pdf_snapshot_path": str(current.path) if current else None,
                          "page_count": len(pages), "dirty_pages": dirty if snapshot else [],
                          "added_pages_delta": len(pages) - len(prior_pages) if snapshot else 0,
                          "remarks_count": record.remarks_count}
                if mode == "notes":
                    result.update(show_remarks=True, rendered_remarks=located_remarks)
                if guard and origin == "agent":
                    result["layout_guard"] = {key: guard[key] for key in
                                              ("agent_new_alerts", "preexisting_count", "inspect_targets")}
                if diff:
                    result.update(diff_tex_path=str(source), diff_stats=dict(stats))
                if snapshot:
                    self.renderer.warm(snapshot)
                return result

            prep_fn = prepare_diff if diff else (prepare_notes if mode == "notes" else None)
            return self.compiler.compile(
                path, request, publish, full_clean=full_clean,
                use_fmt=(use_fmt and not diff),
                diff=bool(diff), prepare=prep_fn, build_variant=mode,
            )

        return self.compiler.submit(key, compile_job)

    def focus_at(self, path, page=None, line=None, search_text=None, note=None):
        with self.lock:
            mode = self.mode if self.active == path else "normal"
            snapshot = self.snapshot_for(path, mode)
        result = {"page": page, "rects_bp": [], "resolved_line_range": None, "matched_snippet": ""}
        if snapshot and (line or search_text):
            result = snapshot.forward(path if mode == "normal" else None, line, search_text)
            result["page"] = result["page"] or page
        if result["page"] and snapshot and result["page"] > len(snapshot.page_fps):
            raise ValueError("Page is outside the snapshot")
        with self.lock:
            if snapshot and result["page"] and self.active == path and self.mode == mode:
                latest = self.snapshot_for(path, mode)
                if latest and latest.build_id != snapshot.build_id:
                    snapshot = latest
                    if line or search_text:
                        fallback = result["page"]
                        result = snapshot.forward(path if mode == "normal" else None, line, search_text)
                        result["page"] = result["page"] or page or fallback
                self.seq += 1
                focus_obj = {"seq": self.seq, "build_id": snapshot.build_id, "page": result["page"],
                             "rects_bp": result["rects_bp"], "note": (note or "")[:1200]}
                self.focus = focus_obj
                self.focus_anchor = (line, search_text)
                record = self.documents.setdefault(path, Document())
                record.focus = focus_obj
                record.focus_anchor = (line, search_text)
        if note:
            self.checkpoints.enrich_head_label(path, note)
        return {"status": "ok" if snapshot and result["page"] else "unresolved",
                "build_id": snapshot.build_id if snapshot else None, **result}

    def ensure(self, path, compile_needed, note=None):
        with self.lock:
            snapshot = self.snapshot_for(path, "normal")
            record = self.documents[path]
            stale = self.stale(path, "normal")
            known_hash = record.hashes.get("normal")
        changed = not snapshot or stale or hashlib.sha256(read(path)).hexdigest() != known_hash
        if changed and compile_needed:
            return self.build(path, wait=False, origin="agent", note=note)
        return None

    @tool("open_latex_studio", "Open Agentic LaTeX Studio", "Open the PDF sidecar and optionally focus source or a page.", {
        "tex_path": STRING, "workspace_dir": STRING, "page": INDEX, "search_text": STRING,
        "line": INDEX, "highlight_note": STRING, "compile_if_needed": prop("boolean", default=True),
    }, meta=OPEN_META)
    def open(self, tex_path=None, workspace_dir=None, page=None, search_text=None, line=None,
             highlight_note=None, compile_if_needed=True, *, _meta=None):
        cleaned_ws = _clean_path_arg(workspace_dir) if workspace_dir else ""
        cleaned_tex = _clean_path_arg(tex_path) if tex_path else ""
        if not cleaned_ws:
            cleaned_ws = self.resolve_session_workspace(_meta) or ""
        base_ws = Path(cleaned_ws).expanduser().resolve() if cleaned_ws else self.workspace
        manifest = read_manifest(base_ws) if cleaned_ws else None
        path = None
        effective_ws = str(base_ws) if cleaned_ws else None
        fallback_available = None
        if cleaned_tex:
            path = source_path(cleaned_tex, base_ws)
            root = base_ws if manifest and path.is_relative_to(base_ws) else find_project_root(path)
            if root:
                manifest = self.projects.write_manifest(root, path)
                effective_ws = str(root)
            else:
                manifest = None
                if not cleaned_ws or not path.is_relative_to(base_ws):
                    effective_ws = str(path.parent)
        elif manifest and (base_ws / manifest["main_tex"]).is_file():
            path = (base_ws / manifest["main_tex"]).resolve()
        elif not cleaned_ws and not _is_excluded_workspace(self.workspace):
            self.scan(self.workspace)
            fallback_available = list(self.available)
        if path:
            self.project_journal(path, manifest)
            self.select(path, "normal")
            if path.is_file():
                self.checkpoints.record(path, origin="auto")
            self.ensure(path, compile_if_needed, highlight_note)
        if path and (page or line or search_text):
            self.focus_at(path, page, line, search_text, highlight_note)
        state = self.state(compact=True, workspace_dir=effective_ws, tex_path=path, override_path=True,
                           isolated=True, _meta=_meta, _fallback_available=fallback_available)
        return ("Opened Agentic LaTeX Studio" if path else "Agentic LaTeX Studio is ready to select a document"), state

    @tool("latex_compile", "Compile LaTeX", "Compile a document and publish its PDF and diagnostics.", {
        "tex_path": STRING, "full_clean": prop("boolean", default=False),
        "wait_all_passes": prop("boolean", default=True), "use_fmt": prop("boolean", default=True), "note": STRING,
    }, ("tex_path",))
    def compile(self, tex_path, full_clean=False, wait_all_passes=True, use_fmt=True, note=None):
        path = self.current_path(tex_path)
        result = self.build(path, full_clean=full_clean, wait=wait_all_passes, use_fmt=use_fmt,
                            origin="agent", note=note)
        result = result.copy()
        guard = self.take_layout_guard(path, result)
        return self.build_summary(result) + guard, result

    def take_layout_guard(self, path, result):
        if not result or not result.get("layout_guard"):
            return ""
        guard = result.pop("layout_guard")
        build_id = result["build_id"]
        targets = []
        warnings = [a for a in guard["agent_new_alerts"] if a["severity"] == "warning"]
        info = [a for a in guard["agent_new_alerts"] if a["severity"] == "info"]
        for candidate in [*warnings, *guard["inspect_targets"], *info]:
            target = {"page": candidate["page"], "crop_box_bp": candidate["crop_box_bp"],
                      "reason": candidate.get("message", candidate.get("reason"))}
            if not any(item["page"] == target["page"] and item["crop_box_bp"] == target["crop_box_bp"] for item in targets):
                targets.append(target)
            if len(targets) == 3:
                break
        if not (targets or guard["preexisting_count"]):
            return ""
        with self.lock:
            record = self.documents[path]
            if record.guard_reported_build_id == build_id or record.snapshots.get("normal") != build_id:
                return ""
            record.guard_reported_build_id = build_id
        result["layout_guard"] = {**guard, "agent_new_alerts": guard["agent_new_alerts"][:3],
                                  "inspect_targets": targets}
        report = f"\n[Layout Guard] 既有提示 {guard['preexisting_count']} 项。"
        if targets:
            report += (" 建议进行一次视觉抽检。只修复本次编辑引入的明确缺陷，最多自校一次，请勿改动无关段落。"
                       f" build_id={build_id} inspect_targets={json.dumps(targets, ensure_ascii=False)}")
        return report

    @staticmethod
    def build_summary(result):
        if result["status"] == "error":
            first = result["diagnostics"]["first_error"]
            return first["message"][:600] if first else "LaTeX compilation failed"
        return f"Compiled {result['page_count']} page(s) in {result['pass_count']} pass(es)"

    @tool("latex_jump_and_highlight", "Jump and highlight", "Focus PDF content using source text or a line number.", {
        "tex_path": STRING, "search_text": STRING, "line": INDEX, "page": INDEX, "note": STRING,
        "compile_if_stale": prop("boolean", default=True),
    }, ("tex_path",))
    def jump(self, tex_path, search_text=None, line=None, page=None, note=None, compile_if_stale=True):
        path = self.current_path(tex_path)
        self.select(path, "normal")
        build = self.ensure(path, compile_if_stale, note)
        result = self.focus_at(path, page, line, search_text, note)
        build = build.copy() if build else None
        guard = self.take_layout_guard(path, build)
        if guard:
            result["layout_guard"] = build["layout_guard"]
        return ("Focused the PDF" if result["status"] == "ok" else "No matching PDF location") + guard, result

    @tool("latex_get_audit_packet", "Read manuscript audit packet",
          "Read the report-only evidence packet. Use a named section and chunk when prompted.", {
              "packet_id": STRING, "section": prop("string", default="all"), "chunk": INDEX,
          }, ("packet_id",), read_only=True)
    def get_audit_packet(self, packet_id, section="all", chunk=1):
        payload = self.superpowers.get(packet_id, section, chunk)
        return payload.pop("text"), payload

    @tool("latex_studio_app_prepare_superpower", "准备科研增强数据包", "生成只读核查所需的预检数据包。", {
        "tex_path": STRING, "mode": choice(*TITLES), "claim_text": STRING, "tex_snippet": STRING,
        "page": INDEX, "line_start": INDEX, "audit_scope": choice("placeholders", "full", default="placeholders"),
        "page_limit": prop("integer", minimum=0), "target_journal": STRING,
    }, ("mode",), app=True)
    def prepare_superpower(self, mode, tex_path=None, claim_text="", tex_snippet="", page=None,
                           line_start=None, audit_scope="placeholders", page_limit=None, target_journal=None):
        path = self.current_path(tex_path)
        with self.lock:
            record = self.documents.setdefault(path, Document())
            snapshot = self.snapshot_for(path, "normal")
            dependencies = tuple(record.dependencies.get("normal", ()))
            diagnostics = record.info.get("normal", {}).get("diagnostics")
            aux, blg = record.bibliography_logs
            stale = bool(snapshot and self.stale(path, "normal"))
            saved_limit = record.page_limit
            saved_journal = record.target_journal
        chosen_limit = (page_limit or None) if page_limit is not None else saved_limit
        chosen_journal = target_journal.strip()[:200] if target_journal is not None else saved_journal
        payload = self.superpowers.prepare(path, mode, snapshot=snapshot, dependencies=dependencies,
                                           diagnostics=diagnostics, aux=aux, blg=blg, page_limit=chosen_limit,
                                           claim_text=claim_text, tex_snippet=tex_snippet, page=page,
                                           line_start=line_start, audit_scope=audit_scope, stale_build=stale,
                                           target_journal=chosen_journal)
        if page_limit is not None or target_journal is not None:
            with self.lock:
                if page_limit is not None:
                    record.page_limit = chosen_limit
                if target_journal is not None:
                    root = find_project_root(path)
                    if root and (manifest := read_manifest(root)):
                        self.projects.write_manifest(root, root / manifest["main_tex"], target_journal=chosen_journal)
                    record.target_journal = chosen_journal
                self.seq += 1
                self._save_session()
        return payload["title"], payload

    @tool("latex_inspect_region", "Inspect PDF region", "Save a rendered page or crop to a PNG file.", {
        "tex_path": STRING, "build_id": STRING, "page": INDEX, "crop_box_bp": RECT,
        "width_px": prop("integer", minimum=1, maximum=6000, default=1400),
    }, ("page",))
    def inspect(self, page, tex_path=None, build_id=None, crop_box_bp=None, width_px=1400):
        if build_id:
            snapshot = self.renderer.get(build_id)
        else:
            path = self.current_path(tex_path)
            with self.lock:
                snapshot = self.snapshot_for(path, self.mode if self.active == path else "normal")
            if not snapshot:
                raise ValueError("Compile the document before inspecting it")
        raster = self.renderer.render(snapshot, page, width_px, crop_box_bp, png=True)
        target = self.directory / "inspect" / f"inspect_{snapshot.build_id}_p{page}.png"
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".png", delete=False) as stream:
            tmp = Path(stream.name)
            stream.write(raster["png"])
        try:
            retry_file_op(lambda: tmp.replace(target))
        finally:
            retry_file_op(lambda: tmp.unlink(missing_ok=True))
        return f"Saved PDF region to {target}", {
            **{key: raster[key] for key in ("page", "width_px", "height_px", "build_id")}, "png_path": str(target)
        }

    @tool("latex_diff", "Diff LaTeX revisions", "Compile a visual comparison with an older file or Git revision.", {
        "old_target": STRING, "new_tex_path": STRING, "engine": choice("auto", "python", "latexdiff", default="python"),
        "open_in_viewer": prop("boolean", default=True),
    }, ("old_target", "new_tex_path"))
    def diff(self, old_target, new_tex_path, engine="python", open_in_viewer=True, *, full_clean=False,
             origin="agent", wait=True):
        path = self.current_path(new_tex_path)
        self._flush_turbo_writes(path)
        new_text = None
        if old_target.startswith("checkpoint:"):
            old_id, separator, new_id = old_target.removeprefix("checkpoint:").partition("..")
            old = self.checkpoints.read_flattened_tex(path, old_id)
            new_text = self.checkpoints.read_flattened_tex(path, new_id if separator else None)
        else:
            old_file = self.workspace / old_target
            target = str(old_file) if old_file.is_file() else old_target
            old = read_revision(target, path.parent)
        result = self.build(path, full_clean=full_clean, wait=wait, use_fmt=False, diff=(old, engine), activate=open_in_viewer,
                            origin=origin, new_text=new_text)
        with self.lock:
            document = self.documents[path]
            document.old_target, document.diff_engine = old_target, engine
        keys = ("status", "build_id", "diff_tex_path", "pdf_snapshot_path", "page_count", "diff_stats", "diagnostics")
        return self.build_summary(result), {key: result[key] for key in keys}

    @tool("latex_studio_app_get_state", "Get viewer state", "Read document, diagnostics, annotations and focus state.", {
        "since_seq": INTEGER, "since_checkpoints_seq": INTEGER, "include_text_layer": prop("boolean", default=False), "workspace_dir": STRING,
        "tex_path": STRING, "doc_mode": choice("normal", "diff"), "isolated": prop("boolean", default=False),
        "auto_compile": prop("boolean", default=False),
    }, app=True)
    def get_state(self, **args):
        return "Viewer state", self.state(**args)

    @tool("latex_studio_app_project", "Manage LaTeX projects", "Open, create or list LaTeX projects.", {
        "action": choice("list", "pick_folder", "open_project", "create_project"),
        "project_dir": STRING, "main_tex": STRING, "parent_dir": STRING, "project_name": STRING,
        "template": choice("article", "twocolumn", "report", default="article"),
        "paper_title": STRING, "target_journal": STRING, "use_existing_dir": prop("boolean", default=False),
        "workspace_dir": STRING,
    }, ("action",), app=True)
    def app_project(self, action, project_dir=None, main_tex=None, parent_dir=None, project_name="",
                    template="article", paper_title="", target_journal=None, use_existing_dir=False,
                    workspace_dir=None, *, _meta=None):
        if action == "list":
            default_parent = Path("D:/Projects")
            return "LaTeX projects", {
                "projects": self.projects.list_projects(),
                "agy_projects": self.projects.list_agy_projects(),
                "default_parent": str(default_parent if default_parent.is_dir() else Path.home()),
            }
        if action == "pick_folder":
            initial = _clean_path_arg(project_dir) or _clean_path_arg(parent_dir) or _clean_path_arg(workspace_dir)
            if not initial and _meta is not None:
                initial = self.resolve_session_workspace(_meta) or ""
            return "Project folder", self.projects.pick_folder(initial or None)
        if action == "create_project":
            cleaned_parent = _clean_path_arg(parent_dir) or _clean_path_arg(workspace_dir)
            if not cleaned_parent and _meta is not None:
                cleaned_parent = self.resolve_session_workspace(_meta) or ""
            if not cleaned_parent:
                raise ValueError("请选择项目的存放目录")
            project, chosen = self.projects.create_project(
                cleaned_parent, project_name, template=template, paper_title=paper_title,
                target_journal=target_journal or "", use_existing_dir=use_existing_dir)
            manifest = read_manifest(project)
        elif action == "open_project":
            cleaned_dir = _clean_path_arg(project_dir)
            cleaned_main = _clean_path_arg(main_tex)
            cleaned_ws = _clean_path_arg(workspace_dir) or (self.resolve_session_workspace(_meta) or "" if _meta is not None else "")
            base_ws = Path(cleaned_ws).expanduser().resolve() if cleaned_ws else None
            if not cleaned_dir:
                raise ValueError("请选择项目文件夹")
            raw_project = Path(cleaned_dir).expanduser()
            if base_ws is not None and not raw_project.is_absolute() and not raw_project.anchor:
                project = (base_ws / raw_project).resolve()
            else:
                project = raw_project.resolve()
            if project.is_file() and project.suffix.lower() == ".tex":
                tex_file = project
                existing_root = find_project_root(tex_file.parent)
                if existing_root and tex_file.is_relative_to(existing_root):
                    project = existing_root
                elif base_ws is not None and base_ws.is_dir() and tex_file.is_relative_to(base_ws):
                    project = base_ws
                else:
                    project = tex_file.parent
                if not cleaned_main:
                    cleaned_main = str(tex_file)
            if not project.is_dir():
                raise ValueError("所选项目文件夹不存在")
            manifest = read_manifest(project)
            if cleaned_main:
                chosen = source_path(cleaned_main, project)
                if not chosen.is_relative_to(project):
                    raise ValueError("主文档必须是项目内的 .tex 文件")
                expanded_main = Path(cleaned_main).expanduser()
                raw_main = expanded_main if expanded_main.is_absolute() else (project / expanded_main)
                manifest = self.projects.write_manifest(project, raw_main, target_journal=target_journal)
            elif manifest and (project / manifest["main_tex"]).is_file():
                chosen = (project / manifest["main_tex"]).resolve()
                self.projects.register(project)
            else:
                candidates = discover(project)
                if not candidates:
                    raise ValueError("该目录下未找到包含 \\documentclass 的 .tex 主文件，可使用「新建项目」初始化")
                if len(candidates) > 1:
                    return "Choose main document", {"status": "choose_main", "workspace_dir": str(project),
                                                    "candidates": candidates}
                chosen = Path(candidates[0])
                manifest = self.projects.write_manifest(project, chosen, target_journal=target_journal)
        else:
            raise ValueError(f"Unknown project action: {action}")
        self.project_journal(chosen, manifest, overwrite=True)
        self.select(chosen, "normal")
        if chosen.is_file():
            self.checkpoints.record(chosen, origin="auto")
        compile_error = None
        try:
            self.build(chosen, origin="app", wait=False)
        except (ValueError, OSError, Cancelled, subprocess.TimeoutExpired) as exc:
            compile_error = str(exc) or type(exc).__name__
        state = self.state(
            compact=False, include_text_layer=True, workspace_dir=str(project), tex_path=str(chosen), isolated=True
        )
        project_info = {
            **(manifest or {}),
            "project_dir": str(project),
            "main_tex_abs": str(chosen),
        }
        payload = {
            "status": "opened",
            "workspace_dir": str(project),
            "tex_path": str(chosen),
            "project": project_info,
            "projects": state["projects"],
            "state": state,
        }
        if compile_error:
            payload["compile_error"] = compile_error
        return "Opened project", payload

    @tool("latex_studio_app_render_page", "Render PDF page", "Render a page or viewport tile as WebP.", {
        "build_id": STRING, "page": INDEX, "width_px": prop("integer", minimum=1, maximum=6000, default=1200),
        "clip_bp": RECT, "view_epoch": INTEGER, "tex_path": STRING,
    }, ("build_id", "page"), app=True)
    def render(self, build_id, page, width_px=1200, clip_bp=None, view_epoch=None, tex_path=None):
        return "Rendered PDF page", self.renderer.render(self.resolve_snapshot(build_id, tex_path), page, width_px, clip_bp, view_epoch)

    @tool("latex_studio_app_synctex_lookup", "Look up SyncTeX", "Map source to PDF or PDF coordinates back to source.", {
        "build_id": STRING, "direction": choice("inverse", "forward"), "page": INDEX,
        "x_bp": NUMBER, "y_bp": NUMBER, "rect_bp": RECT, "selected_text": STRING,
        "context_before": STRING, "context_after": STRING,
        "semantic_field": prop("boolean", default=False),
        "crop_preview": prop("boolean", default=False), "tex_file": STRING, "tex_path": STRING,
        "line": INDEX, "search_text": STRING,
    }, ("build_id", "direction"), app=True)
    def synctex(self, build_id, direction, page=None, x_bp=None, y_bp=None, rect_bp=None, selected_text="",
                context_before="", context_after="",
                crop_preview=False, tex_file=None, tex_path=None, line=None, search_text=None, semantic_field=False):
        snapshot = self.resolve_snapshot(build_id, tex_path or tex_file)
        main = self.current_path(tex_path) if tex_path else snapshot.tex_path
        pending, live_lines = self._lookup_preview(main, snapshot, page)
        if direction == "forward":
            match = snapshot.forward(tex_file, line, search_text, source_overrides=pending)
            return "Source lookup", {key: match[key] for key in ("page", "rects_bp", "resolved_line_range")}
        if not page or page > len(snapshot.page_fps):
            raise ValueError("A valid PDF page is required")
        if rect_bp:
            x, y, w, h = rect_bp
            if x_bp is None:
                x_bp = x + w / 2
            if y_bp is None:
                y_bp = y + h / 2
        if x_bp is None or y_bp is None:
            raise ValueError("PDF coordinates or a selection rectangle are required")
        result = snapshot.inverse(
            page, x_bp, y_bp, rect_bp, selected_text,
            context_before=context_before or "", context_after=context_after or "",
            source_overrides=pending, live_word=turbo_word_at(live_lines, x_bp, y_bp) if live_lines is not None else None,
            semantic=semantic_field, live_lines=live_lines,
        )
        result["build_id"] = snapshot.build_id
        if crop_preview:
            clip = rect_bp or [x_bp - 50, y_bp - 30, 100, 60]
            result["crop_box_bp"] = clip
            try:
                raster = self.renderer.render(snapshot, page, 500, clip)
                result["crop_data_uri"] = raster["data_uri"]
            except Exception:
                pass
        return "PDF source lookup", result

    @tool("latex_studio_app_compile", "Select or compile a document", "Compile a document or switch between normal and diff builds.", {
        "tex_path": STRING, "full_clean": prop("boolean", default=False),
        "doc_mode": choice("normal", "diff"), "old_target": STRING, "workspace_dir": STRING,
        "recompile": prop("boolean", default=False),
    }, app=True)
    def app_compile(self, tex_path=None, full_clean=False, doc_mode=None, old_target=None, workspace_dir=None,
                    recompile=False):
        workspace = Path(workspace_dir).expanduser().resolve() if workspace_dir else None
        path = source_path(tex_path, workspace) if tex_path and workspace else self.current_path(tex_path)
        self._flush_turbo_writes(path)
        if tex_path and doc_mode != "diff" and not old_target:
            root = workspace if workspace and path.is_relative_to(workspace) and read_manifest(workspace) else find_project_root(path)
            if root and (manifest := read_manifest(root)):
                if (root / manifest["main_tex"]).resolve() != path:
                    manifest = self.projects.write_manifest(root, path)
                self.project_journal(path, manifest)
        with self.lock:
            current_mode = self.mode if not tex_path and self.active == path else "normal"
        if doc_mode and not full_clean and not old_target and not recompile:
            with self.lock:
                record = self.documents.get(path)
                if (self.snapshot_for(path, doc_mode) and not self.stale(path, doc_mode)
                        and not (doc_mode == "normal" and record.turbo_disk_ahead)):
                    self.select(path, doc_mode)
                    return "Switched PDF", self.public_doc(path, doc_mode)
        if old_target or (doc_mode or current_mode) == "diff":
            with self.lock:
                record = self.documents.get(path)
                target = old_target or (record.old_target if record else None)
                engine = record.diff_engine if record and not old_target else "python"
            if not target:
                raise ValueError("An old revision is required for a diff")
            return self.diff(target, str(path), engine=engine, full_clean=full_clean, origin="app")
        with self.lock:
            rec = self.documents.get(path)
            want_remarks = bool(rec and rec.show_remarks)
            if rec:
                rec.turbo_previews.clear()
        outcome = self.build(path, full_clean=full_clean, wait=False, origin="app", show_remarks=want_remarks)
        return self.build_summary(outcome), outcome

    @tool("latex_studio_app_direct_edit", "直接修改源码片段", "校验源码指纹后原地替换选定 LaTeX 片段并重编。", {
        "tex_path": STRING, "target_file": STRING, "source_sha256": STRING,
        "edit_span": prop("array", minItems=2, maxItems=2, items=prop("integer", minimum=0)),
        "original_snippet": STRING, "replacement": STRING,
        "show_remarks": prop("boolean"), "page": INDEX, "doc_mode": choice("normal", "diff"),
        "force_pdflatex": prop("boolean", default=False),
    }, ("tex_path", "target_file", "source_sha256", "edit_span", "original_snippet", "replacement"), app=True)
    def direct_edit(self, tex_path, target_file, source_sha256, edit_span, original_snippet, replacement,
                    show_remarks=None, page=None, doc_mode=None, force_pdflatex=False):
        started = time.perf_counter()
        main_path = self.current_path(tex_path)
        root = (find_project_root(main_path) or main_path.parent).resolve()
        with self.build_submission, self._turbo_lock:
            file_path = Path(target_file).resolve()
            if (not file_path.is_relative_to(main_path.parent.resolve()) or not file_path.is_file()
                    or file_path.suffix.lower() not in (".tex", ".ltx", ".bib") or not is_content_source(file_path)):
                raise ValueError("只能直接修改主文档目录内的 LaTeX 源码文件")
            disk, raw = self._edit_source(main_path, file_path)
            if hashlib.sha256(raw).hexdigest() != source_sha256:
                raise ValueError("源码文件已在外部发生变动，请重新选中后再修改")
            decoded, encoding = decode_source(raw)
            if (len(edit_span) != 2 or any(type(offset) is not int for offset in edit_span)
                    or not 0 <= edit_span[0] <= edit_span[1] <= len(decoded)
                    or decoded[slice(*edit_span)] != original_snippet):
                raise ValueError("未能在源码中唯一定位该片段，请重新选择")
            start, end = edit_span
            normalized = replacement.replace("\r\n", "\n").replace("\r", "\n")
            if "\r\n" in decoded:
                normalized = normalized.replace("\n", "\r\n")
            if replacement == original_snippet or normalized == original_snippet:
                with self.lock:
                    self.documents.setdefault(main_path, Document())
                    noop_doc = self.public_doc(main_path, "normal")
                    noop_doc["source_sha256"] = source_sha256
                    noop_doc["edit_span"] = [start, end]
                    noop_doc["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
                    return "源码片段未变更", noop_doc
            new_decoded = decoded[:start] + normalized + decoded[end:]
            preamble_delta = 0
            main_preamble_update = None
            if file_path == main_path:
                before_len = len(new_decoded)
                new_decoded, _ = _ensure_preamble_packages(new_decoded, normalized)
                preamble_delta = len(new_decoded) - before_len
            elif r"\sout{" in normalized or r"\textcolor{" in normalized or r"\color{" in normalized:
                try:
                    main_disk, main_raw = self._edit_source(main_path, main_path)
                    main_decoded, main_enc = decode_source(main_raw)
                    updated_main_decoded, preamble_changed = _ensure_preamble_packages(main_decoded, normalized)
                    if preamble_changed:
                        main_preamble_update = (main_raw, updated_main_decoded.encode(main_enc))
                except (OSError, UnicodeEncodeError):
                    main_preamble_update = None
            try:
                updated = new_decoded.encode(encoding)
            except UnicodeEncodeError as exc:
                raise ValueError("替换文本包含源码编码无法保存的字符") from exc
            with self.lock:
                record = self.documents.setdefault(main_path, Document())
                dependencies = tuple(record.dependencies.get("normal", ()))
                want_rem = record.show_remarks if show_remarks is None else bool(show_remarks)
                mode = doc_mode or (self.mode if self.active == main_path else "normal")
            new_start = start + preamble_delta
            metadata = {"source_sha256": hashlib.sha256(updated).hexdigest(),
                        "edit_span": [new_start, new_start + len(normalized)],
                        **structural_flags({file_path: (raw, updated)}, page or 1)}
            if not force_pdflatex and self._can_turbo_action(record, mode, (file_path, main_path)):
                disk_sources, live, changes = {file_path: disk}, {file_path: raw}, {file_path: updated}
                if main_preamble_update:
                    disk_sources[main_path] = main_disk
                    live[main_path], changes[main_path] = main_preamble_update
                frame = self._interactive_turbo_sources(main_path, root, page or 1, started, disk_sources,
                                                        live, changes, want_rem)
                if frame is not None:
                    return "已保存修改并更新 PDF", {**frame, **metadata}
            self._flush_turbo_writes(main_path)
            checkpoint_files = (*dependencies, file_path, *((main_path,) if main_preamble_update else ()))
            self.checkpoints.record(main_path, checkpoint_files, origin="auto")
            edit_files = (file_path, main_path) if main_preamble_update else (file_path,)
            with self._capture_disk_edit(main_path, edit_files, page):
                self._replace_edit_bytes(file_path, raw, updated)
                if main_preamble_update is not None:
                    expected_main_raw, main_updated_bytes = main_preamble_update
                    if main_path.read_bytes() == expected_main_raw:
                        self._replace_edit_bytes(main_path, expected_main_raw, main_updated_bytes)
            self.checkpoints.record(main_path, checkpoint_files, origin="manual", label="直接修改源码")
            with self.lock:
                rec = self.documents.setdefault(main_path, Document())
                if show_remarks is not None:
                    rec.show_remarks = bool(show_remarks)
                want_rem = bool(rec.show_remarks)
        if want_rem:
            self.build(main_path, origin="app", note="直接改稿", wait=False, show_remarks=True)
        else:
            self.build(main_path, origin="app", note="直接改稿", wait=False)
        doc_payload = self.public_doc(main_path, "normal")
        doc_payload.update(metadata)
        doc_payload["state"] = self.state(tex_path=main_path, override_path=True, include_text_layer=True)
        doc_payload["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 3)
        return "已保存修改并更新 PDF", doc_payload

    @tool("latex_studio_app_checkpoints", "Manage local versions", "List, create, preview or restore checkpoints.", {
        "action": choice("list", "create", "preview_restore", "restore"), "tex_path": STRING,
        "checkpoint_id": STRING, "label": STRING,
    }, ("action",), app=True)
    def app_checkpoints(self, action, tex_path=None, checkpoint_id=None, label=None):
        path = (source_path(tex_path, self.workspace, allow_missing=action != "create")
                if tex_path else self.current_path())
        if action in ("preview_restore", "restore") and not checkpoint_id:
            raise ValueError("A checkpoint ID is required")
        if action == "preview_restore":
            return "Restore preview", self.checkpoints.preview_restore(path, checkpoint_id)
        if action == "create":
            with self.lock:
                document = self.documents.get(path)
                dependencies = tuple(document.dependencies.get("normal", ())) if document else ()
            if self.checkpoints.record(path, dependencies, origin="manual", label=label or "手动存档") is None:
                raise ValueError("无法读取稳定的 LaTeX 源文件")
            with self.lock:
                self.seq += 1
        elif action == "restore":
            with self.build_submission:
                self._flush_turbo_writes(path)
                self.compiler.wait_idle()
                self.checkpoints.restore(path, checkpoint_id)
                with self.lock:
                    document = self.documents.setdefault(path, Document())
                    document.last_attempted["normal"] = None
                    self.seq += 1
                self.build(path, origin="app", wait=False, background=True)
                return "Local versions", self.checkpoints.list_entries(path)
        return "Local versions", self.checkpoints.list_entries(path)

    @tool("latex_studio_app_annotations", "Manage annotations", "List or change persistent source-linked annotations.", {
        "action": choice("list", "add", "update", "delete"), "tex_path": STRING,
        "annotation": prop("object"), "annotation_id": STRING,
    }, ("action",), app=True)
    def annotation(self, action, tex_path=None, annotation=None, annotation_id=None):
        path = self.current_path(tex_path)
        with self.lock:
            entries = self.annotations.apply(action, path, annotation, annotation_id)
            if action != "list":
                self.seq += 1
            mode = self.mode if path == self.active else "normal"
            record = self.documents.get(path)
            notes = self.snapshot_for(path, "notes") if (
                mode == "normal" and record and record.show_remarks and not record.turbo_remarks) else None
            snapshot = notes or self.snapshot_for(path, mode)
        return "Annotations", {"annotations": self.annotations.project(entries, snapshot)}

    @tool("latex_get_proofread_chunks", "Read uncached manuscript prose chunks",
          "Return numbered uncached prose chunks (< 42 KB) directly in text for the flash_lite proofreader subagent.", {
              "tex_path": STRING,
              "force": prop("boolean", default=False),
          }, ("tex_path",), read_only=True)
    def get_proofread_chunks(self, tex_path, force=False):
        path = self.current_path(tex_path)
        data = self.proofreader.get_uncached_chunks(path, force=force)
        payload = {
            "tex_path": data["tex_path"],
            "uncached_count": data["uncached_count"],
            "cached_chunks": data["cached_chunks"],
            "uncached_chunks": data["uncached_chunks"],
        }
        return format_chunks_for_model(data), payload

    @tool("latex_publish_proofread", "Publish proofread findings",
          "Validate and cache flash_lite subagent proofread issues (auto-marking checked chunks) so Agentic LaTeX Studio Diagnostics live-refreshes.", {
              "tex_path": STRING,
              "issues": prop("array", items={
                  "type": "object",
                  "properties": {
                      "chunk_id": STRING,
                      "chunk_index": prop("integer", minimum=0),
                      "chunk_hash": STRING,
                      "file": STRING,
                      "line": prop("integer", minimum=1),
                      "category": choice("typo", "duplication", "grammar", "latex_punct"),
                      "original": STRING,
                      "replacement": STRING,
                      "message": STRING,
                  },
                  "required": ["category", "original", "replacement", "message"],
                  "additionalProperties": False,
              }),
              "mark_all_checked": prop("boolean", default=True),
              "checked_hashes": prop("array", items=STRING),
          }, ("tex_path", "issues"))
    def publish_proofread(self, tex_path, issues, mark_all_checked=True, checked_hashes=None):
        path = self.current_path(tex_path)
        result = self.proofreader.publish_subagent_issues(
            path, checked_hashes, issues, mark_all_checked=mark_all_checked
        )
        with self.lock:
            self.seq += 1
        return (
            f"Published {result['published_count']} proofread issue(s); "
            f"marked {result['checked_count']} chunk(s) checked "
            f"({result['cached_chunks']} cached, {result['uncached_count']} uncached remaining).",
            result,
        )

    @tool("latex_studio_app_proofread", "拼写与语法轻检", "读取缓存与本地规则检查、准备后台静默轻检任务、或从后台对话日志解析结构化结果。", {
        "tex_path": STRING,
        "action": choice("status", "prepare", "collect"),
        "force": prop("boolean", default=False),
        "conversation_id": STRING,
        "job_id": STRING,
    }, app=True)
    def app_proofread(self, tex_path=None, action="status", force=False, conversation_id=None, job_id=None):
        path = self.current_path(tex_path)
        if action == "prepare":
            result = self.proofreader.prepare_background_job(path, force=force)
            return "已准备后台拼写轻检任务", result
        if action == "collect":
            if not conversation_id:
                raise ValueError("collect 操作必须提供 conversation_id")
            result = self.proofreader.collect_background_result(path, conversation_id, job_id=job_id)
            if result.get("done"):
                with self.lock:
                    self.seq += 1
            return ("后台轻检已完成" if result.get("done") else "后台轻检进行中"), result
        result = self.proofreader.read_status(path, force=force)
        return "拼写与语法检查状态", result

    @tool("latex_studio_app_fix_diagnostics", "批量诊断修复", "原子应用本地秒修并生成需 Agent 修复的诊断上下文提示。", {
        "tex_path": STRING,
        "auto_fix_ids": prop("array", items=STRING),
        "replacements": prop("array", items={
            "type": "object",
            "properties": {
                "target_file": STRING,
                "source_sha256": STRING,
                "edit_span": prop("array", minItems=2, maxItems=2, items=prop("integer", minimum=0)),
                "original_snippet": STRING,
                "replacement": STRING,
            },
            "required": ["target_file", "source_sha256", "edit_span", "original_snippet", "replacement"],
            "additionalProperties": False,
        }),
        "agent_items": prop("array", items={
            "type": "object",
            "properties": {
                "kind": STRING,
                "file": STRING,
                "line": prop("integer", minimum=1),
                "message": STRING,
            },
            "additionalProperties": False,
        }),
    }, app=True)
    def fix_diagnostics(self, tex_path=None, auto_fix_ids=None, replacements=None, agent_items=None):
        main_path = self.current_path(tex_path)
        main_dir = main_path.parent.resolve()
        applied_count = 0
        build_outcome = None

        with self.build_submission:
            self._flush_turbo_writes(main_path)
            file_states = {}  # Path -> (raw_bytes, decoded, encoding)
            grouped_edits = {}  # Path -> list of (s, e, original, repl)

            for item in (replacements or ()):
                f_path = Path(item["target_file"]).resolve()
                if (
                    not f_path.is_relative_to(main_dir)
                    or not f_path.is_file()
                    or f_path.suffix.lower() not in (".tex", ".ltx", ".bib")
                    or not is_content_source(f_path)
                ):
                    raise ValueError("只能修改主文档目录内的 LaTeX 源码文件")
                if f_path not in file_states:
                    raw = f_path.read_bytes()
                    decoded, encoding = decode_source(raw)
                    file_states[f_path] = (raw, decoded, encoding)
                raw, decoded, _ = file_states[f_path]
                if hashlib.sha256(raw).hexdigest() != item["source_sha256"]:
                    raise ValueError("源码文件已在外部发生变动，请重新扫描后再修复")
                s, e = item["edit_span"]
                if not 0 <= s <= e <= len(decoded) or decoded[s:e] != item["original_snippet"]:
                    raise ValueError("未能在源码中唯一定位待修复片段，请重新扫描")
                grouped_edits.setdefault(f_path, []).append((s, e, item["original_snippet"], item["replacement"]))

            pending_writes = {}  # Path -> (expected_raw, updated_bytes)
            for f_path, edits in grouped_edits.items():
                raw, decoded, encoding = file_states[f_path]
                edits_asc = sorted(edits, key=lambda x: (x[0], x[1]))
                for idx in range(len(edits_asc) - 1):
                    if edits_asc[idx][1] > edits_asc[idx + 1][0]:
                        raise ValueError("批量修复包含重叠的源码区间")
                new_decoded = decoded
                file_applied = 0
                for s, e, orig, repl in reversed(edits_asc):
                    norm_repl = repl.replace("\r\n", "\n").replace("\r", "\n")
                    if "\r\n" in decoded:
                        norm_repl = norm_repl.replace("\n", "\r\n")
                    if norm_repl != orig:
                        new_decoded = new_decoded[:s] + norm_repl + new_decoded[e:]
                        file_applied += 1
                if file_applied > 0:
                    try:
                        updated_bytes = new_decoded.encode(encoding)
                    except UnicodeEncodeError as exc:
                        raise ValueError("修复文本包含源码编码无法保存的字符") from exc
                    pending_writes[f_path] = (raw, new_decoded, encoding, updated_bytes)
                    applied_count += file_applied

            if auto_fix_ids:
                if main_path in pending_writes:
                    raw_m, dec_m, enc_m, _ = pending_writes[main_path]
                else:
                    raw_m = main_path.read_bytes()
                    dec_m, enc_m = decode_source(raw_m)
                new_dec_m, auto_cnt = _apply_auto_fix_ids(dec_m, auto_fix_ids)
                if auto_cnt > 0:
                    try:
                        upd_m = new_dec_m.encode(enc_m)
                    except UnicodeEncodeError as exc:
                        raise ValueError("自动修复包含源码编码无法保存的字符") from exc
                    pending_writes[main_path] = (raw_m, new_dec_m, enc_m, upd_m)
                    applied_count += auto_cnt

            if pending_writes and applied_count > 0:
                with self.lock:
                    record = self.documents.get(main_path)
                    dependencies = tuple(record.dependencies.get("normal", ())) if record else ()
                checkpoint_files = (*dependencies, *pending_writes.keys())
                self.checkpoints.record(main_path, checkpoint_files, origin="auto")
                for f_path, (expected_raw, _, _, updated_bytes) in pending_writes.items():
                    with tempfile.NamedTemporaryFile(
                        dir=f_path.parent, prefix=f".latex-studio-fix-{os.getpid()}-",
                        suffix=".tmp", delete=False,
                    ) as stream:
                        tmp = Path(stream.name)
                    try:
                        tmp.write_bytes(updated_bytes)
                        if f_path.read_bytes() != expected_raw:
                            raise ValueError("源码文件已在外部发生变动，请重试")
                        retry_file_op(lambda p=tmp, t=f_path: os.replace(p, t))
                    finally:
                        tmp.unlink(missing_ok=True)
                self.checkpoints.record(
                    main_path, checkpoint_files, origin="app", label=f"诊断自动修复 ({applied_count} 项)"
                )
                build_outcome = self.build(main_path, wait=False, origin="app")

        agent_prompt = ""
        compile_fix_prompt = ""
        if agent_items:
            compile_errors, other_diagnostics = [], []
            for item in agent_items[:12]:
                kind = str(item.get("kind") or "诊断项").strip()
                msg = str(item.get("message") or "").strip()
                raw_file = item.get("file") or str(main_path)
                line_no = item.get("line")
                is_error = kind == "error"
                blocks = compile_errors if is_error else other_diagnostics
                loc = (str(raw_file) if is_error else Path(raw_file).name) + (f":{line_no}" if line_no else "")
                header = f"{len(blocks) + 1}. [{kind}] {loc} — {msg}"
                ctx_block = ""
                try:
                    fp = Path(raw_file).resolve()
                    if not is_error and fp.is_file() and fp.is_relative_to(main_dir) and line_no:
                        text_ctx, _ = decode_source(fp.read_bytes())
                        src_lines = text_ctx.splitlines()
                        lo = max(1, int(line_no) - 8)
                        hi = min(len(src_lines), int(line_no) + 8)
                        excerpt = "\n".join(f"{ln}: {src_lines[ln - 1]}" for ln in range(lo, hi + 1))
                        ctx_block = f"\n```tex\n{excerpt}\n```"
                except (OSError, ValueError):
                    ctx_block = ""
                blocks.append(header + ctx_block)
            if other_diagnostics:
                agent_prompt = (
                    f"请帮我修复 LaTeX 稿件 `{main_path}` 中的以下 {len(other_diagnostics)} 项诊断问题，"
                    "修改对应源码后调用 `latex_compile` 验证编译无报错：\n\n"
                    + "\n\n".join(other_diagnostics)
                )
            if compile_errors:
                compile_fix_prompt = (
                    "Agentic LaTeX Studio「AI 修复」。请立即调用 "
                    '`invoke_subagent(TypeName="latex-fixer", Role="LaTeX Diagnostic Fixer", Model="flash", Prompt=...)`，'
                    "将以下编译错误和主文件路径完整转交给子代理，由其最小化修复并调用 `latex_compile` 验证零错误。"
                    f"\n\n主文件：`{main_path}`\n\n" + "\n\n".join(compile_errors)
                )

        return "诊断修复已处理", {
            "applied_count": applied_count,
            "agent_prompt": agent_prompt,
            "compile_fix_prompt": compile_fix_prompt,
            "build": build_outcome,
        }

    @tool("latex_studio_app_export", "导出稿件", "导出成品 PDF、Diff 对比 PDF、arXiv/期刊提交包或 Overleaf 源码包。", {
        "action": choice("export", "pick_save_path", "reveal"),
        "tex_path": STRING,
        "mode": choice("pdf", "diff_pdf", "arxiv_zip", "source_zip"),
        "output_path": STRING,
        "strip_notes": prop("boolean", default=False),
        "strip_lineno": prop("boolean", default=False),
        "strip_comments": prop("boolean", default=True),
        "flatten_inputs": prop("boolean", default=False),
        "include_annotations": prop("boolean", default=False),
        "include_remarks": prop("boolean", default=True),
        "target_path": STRING,
    }, app=True)
    def app_export(
        self,
        action="export",
        tex_path=None,
        mode="pdf",
        output_path=None,
        strip_notes=False,
        strip_lineno=False,
        strip_comments=True,
        flatten_inputs=False,
        target_path=None,
        include_annotations=False,
        include_remarks=True,
    ):
        if action == "reveal":
            return "已定位导出文件", reveal_in_explorer(target_path or output_path or "")

        path = self.current_path(tex_path)
        project_root = (find_project_root(path) or path.parent).resolve()
        manifest = read_manifest(project_root)
        project_name = (manifest.get("project_name") if manifest else None) or project_root.name

        if action == "pick_save_path":
            default_p = default_export_path(project_root, project_name, mode)
            init_dir = default_p.parent if default_p.parent.is_dir() else project_root
            return "选择导出位置", pick_save_path(init_dir, default_p.name, default_p.suffix)

        self._flush_turbo_writes(path)
        annotation_options = {}
        if include_annotations and mode in ("pdf", "diff_pdf"):
            annotation_options = {
                "include_annotations": True,
                "annotations": self.annotations.apply("list", path),
                "remarks": collect_pdf_remarks(path, project_root) if include_remarks else (),
            }
        if mode == "pdf":
            normal_bytes = None
            snapshot = None
            if not strip_notes and not strip_lineno:
                snapshot = self.snapshot_for(path, "normal")
                record = self.documents.get(path)
                if snapshot is None or (record and (record.turbo_disk_ahead
                        or (record.dependencies.get("normal") and self.stale(path, "normal")))):
                    self.build(path, wait=True, origin="app", activate=False)
                    snapshot = self.snapshot_for(path, "normal")
                normal_bytes = snapshot.pdf if snapshot else None
            result = export_pdf(
                path, project_root, project_name,
                output_path=output_path,
                strip_notes=strip_notes,
                strip_lineno=strip_lineno,
                normal_pdf_bytes=normal_bytes,
                snapshot=snapshot,
                **annotation_options,
            )
            return "PDF 导出完成", result

        if mode == "diff_pdf":
            snapshot = self.snapshot_for(path, "diff")
            record = self.documents.get(path)
            if snapshot and record and record.old_target and self.stale(path, "diff"):
                self.diff(record.old_target, str(path), engine=record.diff_engine, open_in_viewer=False, origin="app")
                snapshot = self.snapshot_for(path, "diff")
            result = export_diff_pdf(
                project_root, project_name,
                output_path=output_path,
                diff_pdf_bytes=snapshot.pdf if snapshot else None,
                snapshot=snapshot,
                **annotation_options,
            )
            return "Diff PDF 导出完成", result

        if mode == "arxiv_zip":
            if (record := self.documents.get(path)) and record.turbo_disk_ahead:
                self.build(path, wait=True, origin="app", activate=False)
            with self.lock:
                record = self.documents.get(path)
                deps = tuple(record.dependencies.get("normal", ())) if record else ()
            build_dir = normal_build_dir_for(self.compiler.root, path)
            result = export_arxiv_zip(
                path, project_root, project_name,
                output_path=output_path,
                build_dir=build_dir,
                record_dependencies=deps,
                strip_notes=strip_notes,
                strip_comments=strip_comments,
                strip_lineno=strip_lineno,
                flatten_inputs=flatten_inputs,
            )
            return "arXiv / 期刊包导出完成", result

        result = export_source_zip(
            path, project_root, project_name,
            output_path=output_path,
        )
        return "源码包导出完成", result

    @tool("latex_studio_app_action", "画布交互与备注操作", "切换文中备注显示、更新或删除备注、调整或替换图像、解析右键插入锚点与段落原地编辑、导入图像及无源码插入。", {
        "action": choice(
            "toggle_remarks", "update_remark", "delete_remark", "turbo_remarks_page",
            "resolve_insert_anchor", "resolve_paragraph_edit",
            "import_figure", "import_pdf_annotations", "insert_at_anchor",
            "update_figure", "list_figures",
            "turbo_status", "turbo_health", "turbo_prepare", "turbo_edit_frame", "turbo_render_page", "flush_source",
            "undo", "redo",
        ),
        "tex_path": STRING,
        "show_remarks": prop("boolean"),
        "file": STRING,
        "line": prop("integer", minimum=1),
        "new_text": STRING,
        "new_width_ratio": NUMBER,
        "new_path": STRING,
        "pdf_path": STRING,
        "build_id": STRING,
        "page": INDEX,
        "x_bp": NUMBER,
        "y_bp": NUMBER,
        "selected_text": STRING,
        "clicked_word": STRING,
        "context_before": STRING,
        "context_after": STRING,
        "inline_char_offset": prop("integer", minimum=0),
        "block_after_line": prop("integer", minimum=1),
        "insert_kind": choice("cite", "ref", "inline_math", "display_math", "figure", "remark"),
        "payload": prop("object"),
        "byte_offset": prop("integer", minimum=0),
        "delete_len": prop("integer", minimum=0),
        "char_span": prop("array", minItems=2, maxItems=2, items=prop("integer", minimum=0)),
        "source_sha256": STRING,
        "insert_text": STRING,
        "dpi": prop("integer", minimum=1, maximum=1200),
        "include_text": prop("boolean"),
        "include_band_text": prop("boolean", default=False),
        "clip_band_bp": prop("array", minItems=2, maxItems=2, items=prop("number", minimum=0)),
        "clip_band_raster": prop("boolean", default=True),
        "typing": prop("boolean"),
        "flush_source": prop("boolean"),
        "recheck": prop("boolean", default=False),
        "source_window": prop("boolean", default=False),
        "doc_mode": choice("normal", "diff"),
    }, ("action",), app=True)
    def app_action(
        self,
        action,
        tex_path=None,
        show_remarks=None,
        file=None,
        line=None,
        new_text=None,
        new_width_ratio=None,
        new_path=None,
        build_id=None,
        page=None,
        x_bp=None,
        y_bp=None,
        selected_text="",
        clicked_word="",
        context_before="",
        context_after="",
        inline_char_offset=None,
        block_after_line=None,
        insert_kind=None,
        payload=None,
        byte_offset=None,
        delete_len=None,
        insert_text=None,
        dpi=144,
        include_text=True,
        clip_band_bp=None,
        char_span=None,
        source_sha256=None,
        typing=False,
        flush_source=False,
        recheck=False,
        source_window=False,
        doc_mode=None,
        pdf_path=None,
        include_band_text=False,
        clip_band_raster=True,
    ):
        if action == "turbo_health":
            path = self.current_path(tex_path) if tex_path else self.active
            session = self._turbo_sessions.get(path)
            if session and session.active:
                available, status, detail = True, "ready", ""
            else:
                available, checking = poll_turbo_availability(recheck)
                if checking:
                    status, detail = "checking", ""
                elif not available:
                    status, detail = "offline", "runtime_unavailable"
                elif session:
                    status, detail = "offline", "session_disconnected"
                else:
                    status, detail = "ready", ""
            return "Instant Engine health", {
                "turbo_available": bool(available), "turbo_status": status, "detail": detail,
            }
        if action == "flush_source":
            path = self.current_path(tex_path) if tex_path else self.active
            if path:
                with self._turbo_lock:
                    self._flush_turbo_writes(path)
                    for main, error in self._turbo_write_errors.values():
                        if main == path:
                            raise ValueError(error)
            return "Auto-saved", {"ok": True}
        if action == "turbo_status":
            path = self.current_path(tex_path) if tex_path else self.active
            available = is_turbo_available()
            status = {"turbo_available": available, "turbo_active": available and self._turbo_active(path)}
            if error := self._turbo_write_errors.get(path):
                status["source_write_error"] = error[1]
            return "Instant Engine status", status
        if action == "turbo_prepare":
            available = is_turbo_available()
            active = False
            if available:
                main = self.current_path(tex_path)
                root = (find_project_root(main) or main.parent).resolve()
                with self._turbo_lock:
                    try:
                        session = self._turbo_session(root, main)
                        session.frame_page_count(1)
                        active = session.active
                    except TurboError:
                        pass  # The edit request can still start or reconnect the engine.
            return "Instant Engine preparation", {"turbo_available": available, "turbo_active": active}
        if action == "turbo_edit_frame":
            frame = self._turbo_edit_frame(tex_path, page, byte_offset, delete_len, insert_text, dpi, include_text,
                                           char_span, file, source_sha256, typing, clip_band_bp, flush_source,
                                           include_band_text, clip_band_raster)
            return ("Instant Engine frame" if frame["ok"] else "Instant Engine frame unavailable"), frame
        if action == "turbo_render_page":
            document = self.current_path(tex_path)
            root = (find_project_root(document) or document.parent).resolve()
            manifest = read_manifest(root)
            main = (root / manifest["main_tex"]).resolve() if manifest else document
            frame = self._action_turbo_render_page(main, root, page, dpi, include_text, clip_band_bp,
                                                   include_band_text, clip_band_raster)
            return ("Instant Engine page" if frame["ok"] else "Instant Engine page unavailable"), frame
        path = self.current_path(tex_path)
        project_root = (find_project_root(path) or path.parent).resolve()
        mode = doc_mode or (self.mode if path == self.active else "normal")

        if action in ("undo", "redo"):
            return action.capitalize(), self._restore_history(path, project_root, action, page, dpi, doc_mode)

        if action == "turbo_remarks_page":
            with self.build_submission, self._turbo_lock:
                record = self.documents.get(path)
                frame = None
                if record and record.turbo_remarks:
                    frame = self._action_turbo_remarks(path, project_root, page or 1, mode, True)
                    if frame is None:
                        self.build(path, wait=False, use_fmt=True, show_remarks=True, activate=False, origin="app")
            return "In-flow remarks preview", frame or {"ok": False}

        if action == "toggle_remarks":
            want = bool(show_remarks)
            with self.build_submission:
                if (frame := self._action_turbo_remarks(path, project_root, page or 1, mode, want)) is not None:
                    return "In-flow remarks preview", frame
                self._flush_turbo_writes(path)
            with self.lock:
                record = self.documents.setdefault(path, Document())
                has_notes_snap = bool(self.snapshot_for(path, "notes"))
                cached_hash = record.notes_source_hash
                record.turbo_previews.clear()
            if not want:
                with self.lock:
                    record.show_remarks = False
                    self.seq += 1
                if not self.snapshot_for(path, "normal") or self.stale(path, "normal") or record.turbo_disk_ahead:
                    self.build(path, wait=False, activate=False, origin="app")
                return "已隐藏文中备注", self.state(tex_path=path, override_path=True, include_text_layer=True)
            cur_hash = hashlib.sha256(read(path)).hexdigest()
            if has_notes_snap and cached_hash == cur_hash and not self.stale(path, "notes"):
                with self.lock:
                    record.show_remarks = True
                    self.seq += 1
                return "已显示文中备注", self.state(tex_path=path, override_path=True, include_text_layer=True)
            self.build(path, wait=False, use_fmt=True, show_remarks=True, activate=False, origin="app")
            return "已编译并显示文中备注", self.state(tex_path=path, override_path=True, include_text_layer=True)

        if action in ("update_remark", "delete_remark"):
            if line is None:
                raise ValueError("修改备注必须提供 line")
            target = Path(file).resolve() if file else path
            if not target.is_relative_to(project_root) or not target.is_file():
                raise ValueError("只能修改项目内的 LaTeX 源码备注")
            deleting = action == "delete_remark"
            label = "删除文中备注" if deleting else "更新文中备注"
            result = "备注已删除" if deleting else "备注已更新"
            replacement = "" if deleting else new_text or ""
            with self.build_submission, self._turbo_lock:
                record = self.documents.setdefault(path, Document())
                want_rem = record.show_remarks if show_remarks is None else bool(show_remarks)
                if target.suffix.lower() == ".tex" and (frame := self._action_turbo_remarks(
                    path, project_root, page or 1, mode, want_rem, edit=(target, int(line), replacement)
                )) is not None:
                    return result, frame
                self._flush_turbo_writes(path)
                self.checkpoints.record(path, (target,), origin="auto")
                with self._capture_disk_edit(path, (target,), page):
                    update_remark_in_tex(target, int(line), replacement)
                self.checkpoints.record(path, (target,), origin="app", label=label)
            with self.lock:
                record.show_remarks = want_rem
            self.build(path, wait=False, use_fmt=True, show_remarks=want_rem, activate=False, origin="app")
            return result, self.state(tex_path=path, override_path=True, include_text_layer=True)

        if action == "resolve_insert_anchor":
            if page is None or x_bp is None or y_bp is None:
                raise ValueError("解析插入锚点必须提供 page、x_bp 和 y_bp")
            if build_id:
                snapshot = self.resolve_snapshot(build_id, path)
            else:
                with self.lock:
                    record = self.documents.get(path)
                    use_notes = bool(record and record.show_remarks and not record.turbo_remarks and self.snapshot_for(path, "notes"))
                    snapshot = self.snapshot_for(path, "notes" if use_notes else "normal")
                if snapshot is None:
                    raise ValueError("当前文档尚无可用 PDF 快照")
            with self._turbo_lock:
                pending, live_lines = self._lookup_preview(path, snapshot, page)
                anchor = resolve_insert_anchor_info(
                    snapshot, int(page), float(x_bp), float(y_bp), selected_text or clicked_word, project_root, path,
                    caret_file=file, caret_offset=inline_char_offset, source_sha256=source_sha256,
                    source_overrides=pending,
                    live_word=turbo_word_at(live_lines, x_bp, y_bp) if live_lines is not None else None,
                    context_before=context_before, context_after=context_after,
                )
            return "已解析插入锚点", anchor

        if action == "resolve_paragraph_edit":
            if page is None or x_bp is None or y_bp is None:
                raise ValueError("解析段落编辑必须提供 page、x_bp 和 y_bp")
            if build_id:
                snapshot = self.resolve_snapshot(build_id, path)
            else:
                with self.lock:
                    record = self.documents.get(path)
                    use_notes = bool(record and record.show_remarks and not record.turbo_remarks and self.snapshot_for(path, "notes"))
                    snapshot = self.snapshot_for(path, "notes" if use_notes else "normal")
                if snapshot is None:
                    raise ValueError("当前文档尚无可用 PDF 快照")
            pending, live_lines = self._lookup_preview(path, snapshot, page)
            if source_window:
                with self.lock:
                    record = self.documents.get(path)
                    variant = next((kind for kind, key in record.snapshots.items()
                                    if key == snapshot.build_id), None) if record else None
                    figures = record.rendered_figures.get(variant, ()) if record else ()
                for figure in figures:
                    x0, y0, x1, y1 = figure["box_bp"]
                    if figure["page"] != page or not (x0 <= x_bp <= x1 and y0 <= y_bp <= y1):
                        continue
                    target = Path(figure["file"]).resolve()
                    if not target.is_relative_to(path.parent) or not is_content_source(target):
                        continue
                    raw = pending[target] if target in pending else target.read_bytes()
                    source, _ = decode_source(raw)
                    if span := figure_source_span(source, figure["line"], figure["path"]):
                        return "已解析图像源码", {
                            "direct_editable": True, "file": str(target), "line": figure["line"],
                            "edit_span": list(span), "tex_snippet": source[slice(*span)],
                            "source_sha256": hashlib.sha256(raw).hexdigest(),
                            **({"line_ending": "\r\n"} if "\r\n" in source else {}),
                        }
            para_anchor = resolve_paragraph_edit_anchor(
                snapshot, int(page), float(x_bp), float(y_bp),
                clicked_word or selected_text or "", project_root, path,
                source_overrides=pending, live_lines=live_lines, source_window=source_window,
            )
            return "已解析段落编辑锚点", para_anchor

        if action == "import_figure":
            return "导入图像", import_figure_dialog(project_root, path)

        if action == "import_pdf_annotations":
            picked = pdf_path if pdf_path is not None else pick_open_file(
                project_root, "导入 PDF 批注", [("PDF 文件", "*.pdf")],
            )
            if picked and not (review_pdf := Path(picked).expanduser().resolve()).is_file():
                raise ValueError("所选 PDF 文件不存在")
            with self.build_submission, self._turbo_lock:
                with self.lock:
                    record = self.documents.get(path)
                    use_notes = mode == "normal" and record and record.show_remarks and not record.turbo_remarks
                    snapshot = self.snapshot_for(path, "notes" if use_notes else mode) or self.snapshot_for(path, "normal")
                    if not picked:
                        entries = self.annotations.apply("list", path)
                        return "已取消", {"cancelled": True, "imported_count": 0, "skipped_count": 0,
                                          "annotations": self.annotations.project(entries, snapshot)}
                if snapshot is None:
                    raise ValueError("请先编译文档以生成 SyncTeX 定位信息")
                    pending = {file: write.content for file, write in self._turbo_writes.items()
                               if write.main == path and read(file) == write.expected}
                result = self.annotations.import_pdf(path, review_pdf, snapshot, source_overrides=pending)
                if result["imported_count"]:
                    with self.lock:
                        self.seq += 1
            return "已导入 PDF 批注", result

        if action == "list_figures":
            return "项目图像列表", {"available_figures": list_project_figures(project_root, path)}

        if action == "update_figure":
            if line is None:
                raise ValueError("调整图像必须提供 line")
            target = Path(file).resolve() if file else path
            if (not target.is_relative_to(project_root) or not target.is_file()
                    or target.suffix.lower() not in (".tex", ".ltx") or not is_content_source(target)):
                raise ValueError("只能修改项目内的 LaTeX 源码图像")
            with self.build_submission, self._turbo_lock:
                started = time.perf_counter()
                record = self.documents.setdefault(path, Document())
                want_rem = record.show_remarks if show_remarks is None else bool(show_remarks)
                disk, live = self._edit_source(path, target)
                updated = edit_figure_bytes(live, line, new_width_ratio=new_width_ratio, new_path=new_path)
                if self._can_turbo_action(record, mode, (target, path)):
                    frame = self._interactive_turbo_sources(path, project_root, page or 1, started, {target: disk},
                                                            {target: live}, {target: updated}, want_rem,
                                                            asset=new_path.strip() if new_path else None)
                    if frame is not None:
                        with self.lock:
                            for figures in record.rendered_figures.values():
                                for figure in figures:
                                    if Path(figure["file"]) != target or figure["line"] != line:
                                        continue
                                    if new_path and new_path.strip():
                                        figure["path"] = new_path.strip()
                                    if new_width_ratio is not None:
                                        ratio = round(max(0.15, min(1.0, new_width_ratio)), 2)
                                        x0, y0, x1, y1 = figure["box_bp"]
                                        scale = ratio / figure["current_ratio"]
                                        extra = (x1 - x0) * (scale - 1) / 2
                                        figure.update(current_ratio=ratio, width_value=ratio,
                                                      box_bp=[x0 - extra, y0, x1 + extra, y0 + (y1 - y0) * scale])
                            frame["rendered_figures"] = list(record.rendered_figures.get("normal", []))
                        return "图像已更新", frame
                self._flush_turbo_writes(path)
                self.checkpoints.record(path, (target,), origin="auto")
                with self._capture_disk_edit(path, (target,), page):
                    self._replace_edit_bytes(target, live, updated)
                self.checkpoints.record(path, (target,), origin="app", label="调整图像尺寸或路径")
            with self.lock:
                record = self.documents.setdefault(path, Document())
                if show_remarks is not None:
                    record.show_remarks = bool(show_remarks)
                want_rem = record.show_remarks
            self.build(path, wait=False, use_fmt=True, show_remarks=want_rem, activate=False, origin="app")
            return "图像已更新", self.state(tex_path=path, override_path=True, include_text_layer=True)

        if action == "insert_at_anchor":
            if not insert_kind or line is None or payload is None:
                raise ValueError("插入内容必须提供 insert_kind、line 和 payload")
            target = Path(file).resolve() if file else path
            if not target.is_relative_to(project_root) or not target.is_file():
                raise ValueError("只能向项目内的 LaTeX 源码文件插入内容")
            labels = {
                "cite": "引文", "ref": "交叉引用", "inline_math": "行内公式",
                "display_math": "独立公式", "figure": "独立图像", "remark": "备注",
            }
            options = dict(line=int(line), insert_kind=insert_kind, payload=payload,
                           inline_char_offset=inline_char_offset, block_after_line=block_after_line)
            with self.build_submission, self._turbo_lock:
                record = self.documents.setdefault(path, Document())
                want_rem = (record.show_remarks or insert_kind == "remark") if show_remarks is None else show_remarks
                frame = self._action_turbo_insert(path, project_root, target, page or 1, mode, source_sha256, options, want_rem)
                if frame is not None:
                    return f"已插入{labels.get(insert_kind, '内容')}", frame
                self._flush_turbo_writes(path)
                if source_sha256 is not None and hashlib.sha256(read(target)).hexdigest() != source_sha256:
                    raise ValueError("源码文件已在外部发生变动，请重新定位插入位置")
                self.checkpoints.record(path, (target, path), origin="auto")
                with self._capture_disk_edit(path, (target, path), page):
                    insert_at_anchor_in_tex(target, path, project_root, **options)
                self.checkpoints.record(path, (target, path), origin="app", label=f"插入{labels.get(insert_kind, '内容')}")
            with self.lock:
                record = self.documents.setdefault(path, Document())
                if show_remarks is True or (insert_kind == "remark" and show_remarks is not False):
                    record.show_remarks = True
                elif show_remarks is False:
                    record.show_remarks = False
                want_rem = record.show_remarks
            self.build(path, wait=False, use_fmt=True, show_remarks=want_rem, activate=False, origin="app")
            return f"已插入{labels.get(insert_kind, '内容')}", self.state(tex_path=path, override_path=True, include_text_layer=True)

        raise ValueError(f"未知操作：{action}")


def validate(value, schema, field="arguments"):
    kind = schema["type"]
    expected = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
    valid = (type(value) in (int, float) and abs(value) <= 1e12 and math.isfinite(value)
             if kind == "number" else type(value) is expected[kind])
    if not valid:
        raise ValueError(f"{field} must be {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{field} is outside its allowed values")
    if ("minimum" in schema and value < schema["minimum"]) or ("maximum" in schema and value > schema["maximum"]):
        raise ValueError(f"{field} is out of range")
    if kind == "array":
        min_items = schema.get("minItems", 0)
        max_items = schema.get("maxItems", 10_000)
        if not min_items <= len(value) <= max_items:
            raise ValueError(f"{field} must have between {min_items} and {max_items} items")
        for index, entry in enumerate(value):
            validate(entry, schema["items"], f"{field}[{index}]")
        if schema is RECT and (value[2] <= 0 or value[3] <= 0):
            raise ValueError(f"{field} must have positive width and height")
    if kind == "object" and "properties" in schema:
        properties = schema["properties"]
        for name in schema.get("required", ()):
            if name not in value:
                raise ValueError(f"Missing required argument: {name}")
        for name, entry in value.items():
            if name not in properties:
                raise ValueError(f"Unknown argument: {name}")
            validate(entry, properties[name], name)


class RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def dispatch(studio, method, params):
    if method == "initialize":
        studio.set_client_info(params.get("capabilities"), params.get("_meta"))
        return {"protocolVersion": params.get("protocolVersion", "2025-03-26"),
                "capabilities": {"tools": {"listChanged": False},
                                 "resources": {"subscribe": False, "listChanged": False}},
                "serverInfo": {"name": "latex-studio", "title": "Agentic LaTeX Studio", "version": "1.0.0"}}
    if method == "ping":
        return {}
    if method == "resources/list":
        return {"resources": [RESOURCE]}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise RPCError(-32002, "Resource not found")
        return {"contents": [{**{key: value for key, value in RESOURCE.items() if key != "name"},
                              "text": app_html().read_text(encoding="utf-8-sig")}]}
    if method == "tools/list":
        return {"tools": [definition for definition, _ in TOOLS.values()]}
    if method == "tools/call":
        try:
            name = params.get("name")
            if not isinstance(name, str) or name not in TOOLS:
                raise ValueError("Unknown tool")
            definition, function = TOOLS[name]
            args = params.get("arguments", {})
            validate(args, definition["inputSchema"])
            meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else None
            if name in ("open_latex_studio", "latex_studio_app_get_state", "latex_studio_app_project") and meta is not None:
                summary, payload = function(studio, **args, _meta=meta)
            else:
                summary, payload = function(studio, **args)
            return {"content": [{"type": "text", "text": summary}], "structuredContent": payload}
        except Exception as exc:
            return {"content": [{"type": "text", "text": str(exc) or type(exc).__name__}], "isError": True}
    raise RPCError(-32601, "Method not found")


def error_response(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def handle(studio, request):
    if _is_rpc_response(request):
        studio.resolve_client_response(request)
        return None
    if not isinstance(request, dict):
        return error_response(None, -32600, "Invalid request")
    request_id = request.get("id")
    method = request.get("method")
    if type(request_id) not in (str, int, type(None)):
        return error_response(None, -32600, "Invalid request ID")
    if request.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return error_response(request_id, -32600, "Invalid request")
    if "id" not in request:
        if method == "notifications/roots/list_changed":
            studio.invalidate_roots()
        return None
    if method == "notifications/initialized":
        return None
    try:
        params = request.get("params", {})
        if not isinstance(params, dict):
            raise RPCError(-32602, "Expected named parameters")
        result = dispatch(studio, method, params)
    except RPCError as exc:
        return error_response(request_id, exc.code, str(exc))
    except Exception:
        traceback.print_exc()
        return error_response(request_id, -32603, "Internal error")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main():
    output = sys.stdout.buffer
    write_lock = Lock()

    def write(response):
        if response is not None:
            response_text = json.dumps(response, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            encoded = response_text.encode("utf-8", errors="backslashreplace")
            with write_lock:
                output.write(encoded + b"\n")
                output.flush()

    with redirect_stdout(sys.stderr):
        allow_active = os.environ.get("LATEX_STUDIO_DISABLE_ACTIVE_DETECT", "").strip() != "1"
        studio = Studio(data_dir(), rpc_sender=write, allow_active_detect=allow_active)

        def invalid_number(value):
            raise ValueError(f"Invalid JSON number: {value}")

        def finite_float(value):
            parsed = float(value)
            return parsed if math.isfinite(parsed) else invalid_number(value)

        def process_message(request):
            if isinstance(request, list) and request:
                responses = [response for item in request if (response := handle(studio, item)) is not None]
                write(responses or None)
            else:
                write(handle(studio, request))

        try:
            with ThreadPoolExecutor(max_workers=6) as executor:
                for row in sys.stdin.buffer:
                    if not row.strip():
                        continue
                    try:
                        parsed = json.loads(row.decode("utf-8"), parse_constant=invalid_number, parse_float=finite_float)
                    except (ValueError, UnicodeError):
                        executor.submit(write, error_response(None, -32700, "Parse error"))
                        continue
                    if _is_rpc_response(parsed):
                        studio.resolve_client_response(parsed)
                        continue
                    if (isinstance(parsed, dict) and parsed.get("jsonrpc") == "2.0"
                            and parsed.get("method") == "notifications/roots/list_changed"
                            and "id" not in parsed):
                        studio.invalidate_roots()
                        continue
                    executor.submit(process_message, parsed)
        finally:
            studio.close()


if __name__ == "__main__":
    main()
