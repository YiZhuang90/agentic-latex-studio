"""Project manifests and the shared most-recently-used project registry."""

from contextlib import closing, contextmanager
from datetime import datetime
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import subprocess
import sys
import tempfile
from threading import RLock
import urllib.parse

from server.win_proc import retry_file_op


MANIFEST_NAME = ".latex-studio.json"
_STUDIO_ROOT = Path(__file__).resolve().parent.parent
_SERVER_DIR = Path(__file__).resolve().parent
_SKIP_SCAN_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", "env",
    "build", "dist", "target", "out", ".pytest_cache", "site-packages",
    "vendor", "third_party", ".next", ".nuxt", "coverage",
}
_EXCLUDED_DIR_PARTS = {
    ".gemini", "appdata", "temp", "tmp", "scratch", "scratchpad",
    "worktrees", ".worktrees", "agy-worktrees", "_runs",
    "node_modules", ".git", "__pycache__", ".venv", "venv",
    ".pytest_cache", "$recycle.bin", "system volume information",
}
_PRIORITY_TEX_SUBDIRS = {
    "paper", "papers", "manuscript", "manuscripts", "docs", "doc",
    "latex", "tex", "article", "report", "thesis", "draft",
    "sections", "chapters", "src",
}
_SOURCE_PRIORITY = {"agy": 3, "studio": 2, "local": 1}
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def resolve_conversation_workspace(conversation_id, *, agy_dir=None) -> Path | None:
    """Resolve the unambiguous workspace directory for an exact Antigravity conversation UUID (read-only)."""
    if not isinstance(conversation_id, str):
        return None
    conv_id = conversation_id.strip()
    if not _UUID_RE.match(conv_id):
        return None

    if agy_dir is not None:
        agy_base = Path(agy_dir).expanduser()
        sandboxes = _sandbox_roots(agy_base)
    else:
        env_agy = os.environ.get("ANTIGRAVITY_DATA_DIR", "").strip()
        agy_base = Path(env_agy).expanduser() if env_agy else (Path.home() / ".gemini" / "antigravity")
        sandboxes = _sandbox_roots(agy_base) if env_agy else ()

    def _valid_dirs_from_uris(uri_list):
        valid = []
        seen = set()
        for item in uri_list:
            if not isinstance(item, str) or _quick_uri_excluded(item, sandboxes):
                continue
            resolved = uri_or_path_to_dir(item)
            if resolved is None or _is_excluded_project_dir(resolved, sandboxes):
                continue
            key = os.path.normcase(_normalize_dir_str(resolved))
            if key not in seen:
                seen.add(key)
                valid.append(resolved)
        return valid

    db_path = agy_base / "conversation_summaries.db"
    db_checked = False
    try:
        if db_path.is_file():
            db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(db_uri, uri=True, timeout=0.05)) as conn:
                cols = {
                    row[1] for row in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                    if len(row) > 1 and isinstance(row[1], str)
                }
                if "conversation_id" in cols and "workspace_uris" in cols:
                    db_checked = True
                    row = conn.execute(
                        "SELECT workspace_uris FROM conversation_summaries WHERE conversation_id = ? LIMIT 1",
                        (conv_id,),
                    ).fetchone()
                    if row and isinstance(row[0], str) and row[0].strip():
                        try:
                            parsed = json.loads(row[0])
                        except ValueError:
                            parsed = None
                        uris = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, str) else [])
                        valid = _valid_dirs_from_uris(uris)
                        if len(valid) == 1:
                            return valid[0]
                        return None
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        db_checked = False

    if not db_checked:
        pb_path = agy_base / "agyhub_summaries_proto.pb"
        try:
            if pb_path.is_file():
                raw_bytes = pb_path.read_bytes()
                needle = conv_id.encode("ascii")
                idx = raw_bytes.find(needle)
                if idx >= 0:
                    window = raw_bytes[max(0, idx - 256):min(len(raw_bytes), idx + 768)]
                    matches = [m.decode("utf-8", errors="ignore") for m in re.findall(rb"file:///[^\x00-\x1f\x7f-\xff\"'\s<>]+", window)]
                    valid = _valid_dirs_from_uris(matches)
                    if len(valid) == 1:
                        return valid[0]
        except OSError:
            pass
    return None


def _get_foreground_window_title() -> str:
    if os.name != "nt":
        return ""
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0 or length > 2048:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value.strip()
    except Exception:
        return ""


def detect_active_agy_workspace(*, agy_dir=None, appdata_dir=None, check_foreground=True) -> Path | None:
    """Detect the user's currently active Antigravity workspace directory (read-only, fast, fault-tolerant)."""
    if agy_dir is not None:
        agy_base = Path(agy_dir).expanduser()
        sandboxes = _sandbox_roots(agy_base)
    else:
        env_agy = os.environ.get("ANTIGRAVITY_DATA_DIR", "").strip()
        agy_base = Path(env_agy).expanduser() if env_agy else (Path.home() / ".gemini" / "antigravity")
        sandboxes = _sandbox_roots(agy_base) if env_agy else ()

    # 1. Fast Win32 foreground window title hint (< 2 ms)
    if check_foreground and os.name == "nt":
        title = _get_foreground_window_title()
        if title and "antigravity" in title.lower():
            segments = [
                seg.strip()
                for seg in re.split(r"\s+[-–—|]\s+", title)
                if seg.strip() and "antigravity" not in seg.lower()
            ]
            if segments:
                try:
                    known = ProjectRegistry(data_dir()).list_agy_projects(
                        agy_dir=agy_dir, appdata_dir=appdata_dir, local_roots=[], limit=50
                    )
                    agy_known = [item for item in known if item.get("source") == "agy"]
                    seg_folded = {seg.casefold() for seg in segments}
                    matches = [
                        item for item in agy_known
                        if item["project_name"].casefold() in seg_folded
                        or Path(item["project_dir"]).name.casefold() in seg_folded
                    ]
                    if len(matches) == 1:
                        candidate = Path(matches[0]["project_dir"]).resolve()
                        if candidate.is_dir() and not _is_excluded_project_dir(candidate, sandboxes):
                            return candidate
                except Exception:
                    pass

    def _valid_dirs_from_uris(uri_list):
        valid = []
        seen = set()
        for item in uri_list:
            if not isinstance(item, str) or _quick_uri_excluded(item, sandboxes):
                continue
            resolved = uri_or_path_to_dir(item)
            if resolved is None or _is_excluded_project_dir(resolved, sandboxes):
                continue
            key = os.path.normcase(_normalize_dir_str(resolved))
            if key not in seen:
                seen.add(key)
                valid.append(resolved)
        return valid

    # 2. Most-recently-active top-level conversation in conversation_summaries.db (excluding subagents & CLI)
    db_path = agy_base / "conversation_summaries.db"
    db_checked = False
    try:
        if db_path.is_file():
            db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
            with closing(sqlite3.connect(db_uri, uri=True, timeout=0.05)) as conn:
                cols = {
                    row[1] for row in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                    if len(row) > 1 and isinstance(row[1], str)
                }
                if "workspace_uris" in cols:
                    db_checked = True
                    clauses = ["workspace_uris IS NOT NULL", "workspace_uris != ''", "workspace_uris != '[]'"]
                    if "parent_conversation_id" in cols:
                        clauses.append("(parent_conversation_id IS NULL OR parent_conversation_id = '')")
                    if "nesting_depth" in cols:
                        clauses.append("nesting_depth = 0")
                    if "source" in cols:
                        clauses.append("source != 'CORTEX_TRAJECTORY_SOURCE_CLI'")
                    order_clause = "ORDER BY last_modified_time DESC" if "last_modified_time" in cols else ""
                    query = (
                        f"SELECT workspace_uris FROM conversation_summaries "
                        f"WHERE {' AND '.join(clauses)} {order_clause} LIMIT 15"
                    )
                    for (raw_uris,) in conn.execute(query).fetchall():
                        if not isinstance(raw_uris, str):
                            continue
                        try:
                            parsed = json.loads(raw_uris)
                        except ValueError:
                            continue
                        uris = parsed if isinstance(parsed, list) else ([parsed] if isinstance(parsed, str) else [])
                        valid = _valid_dirs_from_uris(uris)
                        if len(valid) == 1:
                            return valid[0]
                        if len(valid) > 1:
                            return None
    except (sqlite3.Error, OSError, ValueError, RuntimeError):
        db_checked = False

    # 3. Fallback to agyhub_summaries_proto.pb if SQLite DB is missing/unreadable
    if not db_checked:
        pb_path = agy_base / "agyhub_summaries_proto.pb"
        try:
            if pb_path.is_file():
                raw_bytes = pb_path.read_bytes()
                matches = [
                    m.decode("utf-8", errors="ignore")
                    for m in re.findall(rb"file:///[^\x00-\x1f\x7f-\xff\"'\s<>]+", raw_bytes)
                ]
                valid = _valid_dirs_from_uris(matches)
                if valid:
                    return valid[-1]
        except OSError:
            pass
    return None
_LOCK = RLock()
_EXISTS = "目标项目已存在 main.tex 或项目配置，请直接用「打开项目」加载"
_CLASSES = {
    "article": ("article", "11pt,a4paper", "section"),
    "twocolumn": ("article", "10pt,twocolumn,a4paper", "section"),
    "report": ("report", "11pt,a4paper", "chapter"),
}
_STARTER = r"""
\usepackage{amsmath,amssymb,graphicx,booktabs}
\usepackage{natbib}
\usepackage{hyperref}

\title{TITLE}
\author{A. Author}
\date{\today}

\begin{document}
\maketitle

\begin{abstract}
Summarize the research question, method, and main findings.
\end{abstract}

HEADING{Introduction}
Introduce the problem and related work \citep{sample2026}.

\begin{equation}
  E = mc^2.
\end{equation}

HEADING{Results}
Present the main results.

\bibliographystyle{plainnat}
\bibliography{refs}
\end{document}
"""
_TEX_ESCAPES = str.maketrans({
    **{char: "\\" + char for char in "#$%&_{}"},
    "\\": r"\textbackslash{}", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
})


def _read_json(path):
    try:
        return json.loads(retry_file_op(lambda: path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return None


def _relative_tex(project_dir, value):
    if (not value or "\\" in value or ":" in value or PureWindowsPath(value).anchor
            or any(part in ("", ".", "..") or part.endswith((".", " ")) for part in value.split("/"))
            or Path(value).suffix.lower() != ".tex"):
        raise ValueError("主文档必须是项目内的 .tex 文件")
    resolved = (project_dir / value).resolve()
    if resolved == project_dir or not resolved.is_relative_to(project_dir) or resolved.suffix.lower() != ".tex":
        raise ValueError("主文档必须是项目内的 .tex 文件")
    return resolved


def read_manifest(project_dir: Path) -> dict | None:
    try:
        project_dir = project_dir.resolve()
        path = project_dir / MANIFEST_NAME
        if path.resolve() != path:
            return None
        manifest = _read_json(path)
        if (not isinstance(manifest, dict) or type(manifest.get("version")) is not int
                or manifest["version"] != 1
                or not all(isinstance(manifest.get(field), str) for field in ("project_name", "main_tex"))
                or not all(isinstance(manifest.get(field, ""), str)
                           for field in ("target_journal", "created_at", "updated_at"))):
            return None
        _relative_tex(project_dir, manifest["main_tex"])
        return manifest
    except (ValueError, OSError, RuntimeError):
        return None


def find_project_root(path: Path) -> Path | None:
    path = path if path.is_dir() else path.parent
    for directory in (path, *list(path.parents)[:2]):
        if read_manifest(directory):
            return directory.resolve()
    return None


def _write_json(path, value):
    temporary = path.with_name(path.name + ".tmp")
    retry_file_op(lambda: temporary.unlink(missing_ok=True))
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        retry_file_op(lambda: os.replace(temporary, path))
    finally:
        temporary.unlink(missing_ok=True)


def write_manifest(project_dir: Path, main_tex_path: Path, *, project_name: str | None = None,
                   target_journal: str | None = None) -> dict:
    return ProjectRegistry(data_dir()).write_manifest(
        project_dir, main_tex_path, project_name=project_name, target_journal=target_journal)


def data_dir():
    configured = os.environ.get("LATEX_STUDIO_DATA_DIR", "")
    if not configured or "$" + "{" in configured:
        return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "latex-studio"
    return Path(configured).expanduser().resolve()


def _normalize_dir_str(path: Path) -> str:
    norm = os.path.normpath(str(path))
    if os.name == "nt" and len(norm) >= 2 and norm[1] == ":" and norm[0].islower():
        norm = norm[0].upper() + norm[1:]
    return norm


def uri_or_path_to_dir(value) -> Path | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    while len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1].strip()
    if not text or "\x00" in text:
        return None
    if text.lower().startswith("file://"):
        try:
            parsed = urllib.parse.urlparse(text)
        except ValueError:
            return None
        if parsed.scheme.lower() != "file":
            return None
        path_part = urllib.parse.unquote(parsed.path or "")
        netloc = urllib.parse.unquote(parsed.netloc or "")
        if netloc and netloc.lower() != "localhost":
            if re.match(r"^[A-Za-z]:$", netloc):
                candidate = f"{netloc}{path_part}"
            elif os.name == "nt":
                candidate = f"//{netloc}{path_part}"
            else:
                return None
        else:
            if re.match(r"^/[A-Za-z]:(?:[\\/]|$)", path_part):
                path_part = path_part[1:]
            candidate = path_part
        if not candidate or "\x00" in candidate:
            return None
        path = Path(candidate)
    else:
        if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+://", text):
            return None
        path = Path(text).expanduser()
    try:
        resolved = path.resolve()
        return resolved if resolved.is_dir() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _sandbox_roots(*anchors) -> tuple[Path, ...]:
    roots = []
    try:
        temp_root = Path(tempfile.gettempdir()).resolve()
    except (OSError, RuntimeError):
        return ()
    for anchor in anchors:
        if anchor is None:
            continue
        try:
            resolved = Path(anchor).expanduser().resolve()
            if resolved != temp_root and resolved.is_relative_to(temp_root):
                rel = resolved.relative_to(temp_root)
                if rel.parts:
                    sb = temp_root / rel.parts[0]
                    if sb not in roots:
                        roots.append(sb)
        except (OSError, ValueError, RuntimeError):
            continue
    return tuple(roots)


def _is_excluded_project_dir(resolved: Path, sandbox_roots: tuple[Path, ...] = ()) -> bool:
    try:
        if resolved.parent == resolved:
            return True
        if resolved == _STUDIO_ROOT or resolved == _SERVER_DIR:
            return True
        try:
            if resolved == Path.home().resolve():
                return True
        except (OSError, RuntimeError):
            pass
        parts = None
        for sb in sandbox_roots:
            if resolved == sb:
                return True
            if resolved.is_relative_to(sb):
                parts = [part.lower() for part in resolved.relative_to(sb).parts]
                break
        if parts is None:
            parts = [part.lower() for part in resolved.parts]
        if any(part in _EXCLUDED_DIR_PARTS for part in parts):
            return True
        if ".gemini" in parts:
            return True
        git_marker = resolved / ".git"
        if git_marker.is_file():
            head = git_marker.read_bytes()[:512].decode("utf-8", errors="ignore").lower()
            if "gitdir:" in head and any(
                token in head for token in ("/.gemini/", "\\.gemini\\", "/appdata/", "\\appdata\\", "/temp/", "\\temp\\", "/tmp/", "swarm")
            ):
                return True
    except OSError:
        return True
    return False


def _parse_timestamp(value) -> float:
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts <= 0:
            return 0.0
        return ts / 1000.0 if ts > 1e11 else ts
    if not isinstance(value, str):
        return 0.0
    text = value.strip()
    if not text or text.startswith("0001-"):
        return 0.0
    try:
        dt = datetime.fromisoformat(text)
        if dt.year < 1971:
            return 0.0
        return max(0.0, dt.timestamp())
    except (ValueError, OSError, OverflowError):
        return 0.0


def _quick_uri_excluded(raw_text: str, sandbox_roots: tuple[Path, ...]) -> bool:
    lower = urllib.parse.unquote(raw_text).lower().replace("\\", "/")
    if sandbox_roots and any(sb.name.lower() in lower for sb in sandbox_roots):
        return False
    return any(
        marker in lower
        for marker in (
            "/appdata/", "/.gemini/", "/scratchpad/", "/scratch/",
            "/_runs/", "/worktrees/", "/.worktrees/", "/node_modules/",
        )
    )


def _inspect_project_dir(directory: Path) -> dict:
    project_dir_str = _normalize_dir_str(directory)
    has_manifest = False
    project_name = directory.name or project_dir_str
    main_tex = ""
    main_rel = ""
    target_journal = ""
    manifest_ts = 0.0
    manifest = read_manifest(directory) if os.path.isfile(os.path.join(project_dir_str, MANIFEST_NAME)) else None
    if manifest:
        try:
            resolved_main = _relative_tex(directory, manifest["main_tex"])
            if resolved_main.is_file():
                has_manifest = True
                project_name = manifest["project_name"].strip() or project_name
                main_tex = _normalize_dir_str(resolved_main)
                main_rel = manifest["main_tex"]
                target_journal = manifest.get("target_journal", "")
                manifest_ts = _parse_timestamp(manifest.get("updated_at") or manifest.get("created_at") or "")
        except (OSError, ValueError, RuntimeError):
            pass

    tex_count = 0
    subdirs = []
    try:
        with os.scandir(directory) as it:
            for entry in it:
                name = entry.name
                if not name or name.startswith("."):
                    continue
                lower = name.lower()
                try:
                    if entry.is_file() and lower.endswith(".tex"):
                        tex_count += 1
                    elif entry.is_dir(follow_symlinks=False) and lower not in _SKIP_SCAN_DIRS:
                        subdirs.append((0 if lower in _PRIORITY_TEX_SUBDIRS else 1, lower, entry.path))
                except OSError:
                    continue
    except OSError:
        pass

    subdirs.sort(key=lambda item: (item[0], item[1]))
    for _, _, sub_path in subdirs[:32]:
        try:
            with os.scandir(sub_path) as sub_it:
                for sub_entry in sub_it:
                    sub_name = sub_entry.name
                    if not sub_name or sub_name.startswith("."):
                        continue
                    try:
                        if sub_entry.is_file() and sub_name.lower().endswith(".tex"):
                            tex_count += 1
                    except OSError:
                        continue
        except OSError:
            continue

    if has_manifest and tex_count == 0:
        tex_count = 1

    return {
        "project_dir": project_dir_str,
        "project_name": project_name,
        "has_manifest": has_manifest,
        "main_tex": main_tex,
        "main_rel": main_rel,
        "target_journal": target_journal,
        "tex_count": tex_count,
        "manifest_ts": manifest_ts,
    }


class ProjectRegistry:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "projects.json"

    @contextmanager
    def _locked(self):
        # Separate Studio processes share PLUGIN_DATA. Lock a stable file while
        # replacing projects.json so readers always see a complete registry.
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.with_suffix(".lock").open("a+b") as lock_file:
                if os.name == "nt":
                    import msvcrt

                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                    try:
                        yield
                    finally:
                        lock_file.seek(0)
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
                    yield

    def _directories(self):
        entries = _read_json(self.path)
        if not isinstance(entries, list):
            return []
        return [Path(entry) for entry in entries if isinstance(entry, str) and Path(entry).is_absolute()]

    def list_projects(self):
        projects = []
        for directory in self._directories():
            manifest = read_manifest(directory)
            if not manifest:
                continue
            try:
                main = _relative_tex(directory.resolve(), manifest["main_tex"])
                if main.is_file():
                    projects.append({
                        "project_dir": str(directory), "project_name": manifest["project_name"],
                        "main_tex": str(main), "main_rel": manifest["main_tex"],
                        "target_journal": manifest.get("target_journal", ""),
                        "updated_at": manifest.get("updated_at", ""),
                    })
            except (OSError, ValueError, RuntimeError):
                continue
        return projects

    def list_agy_projects(self, *, agy_dir=None, appdata_dir=None, local_roots=None, limit=30):
        try:
            max_items = max(0, int(limit))
        except (TypeError, ValueError):
            max_items = 30
        if max_items == 0:
            return []

        if agy_dir is not None:
            agy_base = Path(agy_dir).expanduser()
        else:
            env_agy = os.environ.get("ANTIGRAVITY_DATA_DIR", "").strip()
            agy_base = Path(env_agy).expanduser() if env_agy else (Path.home() / ".gemini" / "antigravity")

        if appdata_dir is not None:
            appdata_base = Path(appdata_dir).expanduser()
        else:
            roaming = os.environ.get("APPDATA", "").strip()
            appdata_base = (Path(roaming) / "Antigravity") if roaming else (Path.home() / "AppData" / "Roaming" / "Antigravity")

        if local_roots is None:
            scan_roots = (Path("D:/Projects"), Path.home() / "Projects")
        else:
            scan_roots = tuple(Path(r).expanduser() for r in local_roots if r)

        explicit_anchors = [self.path]
        if agy_dir is not None:
            explicit_anchors.append(agy_base)
        if appdata_dir is not None:
            explicit_anchors.append(appdata_base)
        if local_roots is not None:
            explicit_anchors.extend(scan_roots)
        sandboxes = _sandbox_roots(*explicit_anchors)

        candidates = {}
        seen_raw_uris = {}

        def add_candidate(raw_uri_or_path, source, ts=0.0, is_cli=False):
            if isinstance(raw_uri_or_path, str):
                if _quick_uri_excluded(raw_uri_or_path, sandboxes):
                    return
                if raw_uri_or_path in seen_raw_uris:
                    resolved = seen_raw_uris[raw_uri_or_path]
                else:
                    resolved = uri_or_path_to_dir(raw_uri_or_path)
                    seen_raw_uris[raw_uri_or_path] = resolved
            elif isinstance(raw_uri_or_path, Path):
                resolved = raw_uri_or_path
            else:
                return
            if resolved is None:
                return
            try:
                if _is_excluded_project_dir(resolved, sandboxes):
                    return
            except OSError:
                return
            norm_str = _normalize_dir_str(resolved)
            dedup_key = os.path.normcase(norm_str)
            existing = candidates.get(dedup_key)
            if existing is None:
                candidates[dedup_key] = {
                    "path": resolved,
                    "source": source,
                    "ts": ts,
                    "cli_only": bool(is_cli) if source == "agy" else False,
                }
            else:
                if _SOURCE_PRIORITY.get(source, 0) > _SOURCE_PRIORITY.get(existing["source"], 0):
                    existing["source"] = source
                    if source == "agy":
                        existing["cli_only"] = bool(is_cli)
                elif source == "agy" and existing["source"] == "agy" and not is_cli:
                    existing["cli_only"] = False
                if ts > existing["ts"]:
                    existing["ts"] = ts

        # 1. Antigravity conversation_summaries.db (strictly read-only SQLite)
        found_agy_db = False
        db_path = agy_base / "conversation_summaries.db"
        try:
            if db_path.is_file():
                db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
                with closing(sqlite3.connect(db_uri, uri=True, timeout=0.05)) as conn:
                    cols = {
                        row[1] for row in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()
                        if len(row) > 1 and isinstance(row[1], str)
                    }
                    if "workspace_uris" in cols:
                        found_agy_db = True
                        ts_expr = "MAX(last_modified_time)" if "last_modified_time" in cols else "''"
                        src_expr = "source" if "source" in cols else "''"
                        group_cols = "workspace_uris" + (", source" if "source" in cols else "")
                        query = (
                            f"SELECT workspace_uris, {ts_expr}, {src_expr} "
                            f"FROM conversation_summaries "
                            f"WHERE workspace_uris IS NOT NULL AND workspace_uris != '' AND workspace_uris != '[]' "
                            f"GROUP BY {group_cols}"
                        )
                        for raw_uris, raw_ts, raw_src in conn.execute(query).fetchall():
                            row_ts = _parse_timestamp(raw_ts)
                            is_cli = (raw_src == "CORTEX_TRAJECTORY_SOURCE_CLI")
                            try:
                                parsed_uris = json.loads(raw_uris) if isinstance(raw_uris, str) else None
                            except ValueError:
                                parsed_uris = None
                            if isinstance(parsed_uris, list):
                                for item in parsed_uris:
                                    if isinstance(item, str):
                                        add_candidate(item, "agy", ts=row_ts, is_cli=is_cli)
                            elif isinstance(parsed_uris, str):
                                add_candidate(parsed_uris, "agy", ts=row_ts, is_cli=is_cli)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            pass

        # 1b. Fallback protobuf summaries if SQLite DB was absent or unreadable
        if not found_agy_db:
            for pb_name in ("agyhub_summaries_proto.pb", "jetbox_summaries_proto.pb"):
                pb_path = agy_base / pb_name
                try:
                    if pb_path.is_file():
                        raw_bytes = pb_path.read_bytes()
                        for match in re.findall(rb"file:///[^\x00-\x1f\x7f-\xff\"'\s<>]+", raw_bytes):
                            add_candidate(match.decode("utf-8", errors="ignore"), "agy")
                except OSError:
                    continue

        # 1c. Antigravity IDE globalStorage (storage.json & state.vscdb)
        global_storage = appdata_base / "User" / "globalStorage"
        storage_json = global_storage / "storage.json"
        try:
            if storage_json.is_file():
                data = _read_json(storage_json)
                if isinstance(data, dict):
                    backup = data.get("backupWorkspaces")
                    if isinstance(backup, dict) and isinstance(backup.get("folders"), list):
                        for entry in backup["folders"]:
                            if isinstance(entry, dict) and isinstance(entry.get("folderUri"), str):
                                add_candidate(entry["folderUri"], "agy", is_cli=False)
                    profiles = data.get("profileAssociations")
                    if isinstance(profiles, dict) and isinstance(profiles.get("workspaces"), dict):
                        for folder_uri in profiles["workspaces"]:
                            if isinstance(folder_uri, str):
                                add_candidate(folder_uri, "agy", is_cli=False)
                    win_state = data.get("windowsState")
                    if isinstance(win_state, dict):
                        last_win = win_state.get("lastActiveWindow")
                        if isinstance(last_win, dict):
                            for key in ("folder", "folderUri"):
                                if isinstance(last_win.get(key), str):
                                    add_candidate(last_win[key], "agy", is_cli=False)
                        if isinstance(win_state.get("openedWindows"), list):
                            for win in win_state["openedWindows"]:
                                if isinstance(win, dict):
                                    for key in ("folder", "folderUri"):
                                        if isinstance(win.get(key), str):
                                            add_candidate(win[key], "agy", is_cli=False)
        except OSError:
            pass

        vscdb_path = global_storage / "state.vscdb"
        try:
            if vscdb_path.is_file():
                vsc_uri = f"{vscdb_path.resolve().as_uri()}?mode=ro"
                with closing(sqlite3.connect(vsc_uri, uri=True, timeout=0.05)) as conn:
                    row = conn.execute(
                        "SELECT value FROM ItemTable WHERE key = 'history.recentlyOpenedPathsList'"
                    ).fetchone()
                    if row and isinstance(row[0], str):
                        recent_data = json.loads(row[0])
                        if isinstance(recent_data, dict) and isinstance(recent_data.get("entries"), list):
                            for entry in recent_data["entries"]:
                                if isinstance(entry, dict) and isinstance(entry.get("folderUri"), str):
                                    add_candidate(entry["folderUri"], "agy", is_cli=False)
        except (sqlite3.Error, OSError, ValueError, RuntimeError):
            pass

        # 2. Registered Agentic LaTeX Studio projects (projects.json)
        for studio_dir in self._directories():
            try:
                resolved_studio = studio_dir.resolve()
                if resolved_studio.is_dir():
                    add_candidate(resolved_studio, "studio")
            except (OSError, RuntimeError):
                continue

        # 3. Local top-level project folders (e.g. D:\Projects)
        for root in scan_roots:
            try:
                if not root.is_dir():
                    continue
                with os.scandir(root) as it:
                    for entry in it:
                        if entry.name.startswith(".") or entry.name.lower() in _SKIP_SCAN_DIRS:
                            continue
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                quick_key = os.path.normcase(_normalize_dir_str(Path(entry.path)))
                                if quick_key in candidates:
                                    continue
                                add_candidate(Path(entry.path).resolve(), "local")
                        except (OSError, RuntimeError):
                            continue
            except OSError:
                continue

        agy_paths = [item["path"] for item in candidates.values() if item["source"] == "agy"]
        ranked = []
        for cand in candidates.values():
            path = cand["path"]
            source = cand["source"]
            info = _inspect_project_dir(path)
            has_manifest = info["has_manifest"]
            tex_count = info["tex_count"]

            if source in ("local", "studio") and not has_manifest and tex_count == 0:
                continue
            if source == "agy" and cand["cli_only"] and not has_manifest and tex_count == 0:
                if any(path != other and path.is_relative_to(other) for other in agy_paths):
                    continue

            effective_ts = max(cand["ts"], info["manifest_ts"])
            if source == "agy" and has_manifest:
                tier = 0
            elif has_manifest:
                tier = 1
            elif source == "agy" and tex_count > 0:
                tier = 2
            elif tex_count > 0:
                tier = 3
            else:
                tier = 4

            sort_key = (
                tier,
                -effective_ts if effective_ts > 0 else 0.0,
                info["project_name"].casefold(),
                info["project_dir"].casefold(),
            )
            ranked.append((sort_key, {
                "project_dir": info["project_dir"],
                "project_name": info["project_name"],
                "source": source,
                "has_manifest": has_manifest,
                "main_tex": info["main_tex"],
                "main_rel": info["main_rel"],
                "target_journal": info["target_journal"],
                "tex_count": tex_count,
            }))

        ranked.sort(key=lambda pair: pair[0])
        return [item for _, item in ranked[:max_items]]

    def _register(self, directory):
        entries = [str(directory), *(str(entry) for entry in self._directories() if entry != directory)]
        _write_json(self.path, entries[:25])

    def register(self, directory):
        with self._locked():
            self._register(directory.resolve())

    def write_manifest(self, project_dir, main_tex_path, *, project_name=None, target_journal=None):
        project_dir = project_dir.resolve()
        main_tex_path = Path(main_tex_path)
        if not main_tex_path.is_absolute():
            if main_tex_path.anchor:
                raise ValueError("主文档必须是项目内的 .tex 文件")
            main_tex_path = project_dir / main_tex_path
        resolved = main_tex_path.resolve()
        if resolved == project_dir or not resolved.is_relative_to(project_dir) or not resolved.is_file():
            raise ValueError("主文档必须是项目内的 .tex 文件")
        relative = resolved.relative_to(project_dir).as_posix()
        _relative_tex(project_dir, relative)
        with self._locked():
            previous = read_manifest(project_dir) or {}
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            manifest = {
                "version": 1,
                "project_name": previous.get("project_name", project_dir.name) if project_name is None else project_name,
                "main_tex": relative,
                "target_journal": previous.get("target_journal", "") if target_journal is None else target_journal,
                "created_at": previous.get("created_at") or now,
                "updated_at": now,
            }
            _write_json(project_dir / MANIFEST_NAME, manifest)
            self._register(project_dir)
        return manifest

    def pick_folder(self, initial_dir=None):
        script = """
import ctypes, sys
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
chosen = filedialog.askdirectory(initialdir=sys.argv[1] if len(sys.argv) > 1 and sys.argv[1] else None,
                                 title="选择 LaTeX 项目文件夹")
sys.stdout.buffer.write((chosen or "").encode("utf-8"))
"""
        start_dir = ""
        if isinstance(initial_dir, str) and initial_dir.strip():
            raw = initial_dir.strip()
            while len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
                raw = raw[1:-1].strip()
            if raw:
                try:
                    candidate = Path(raw).expanduser()
                    if candidate.is_file():
                        candidate = candidate.parent
                    if candidate.is_dir():
                        start_dir = str(candidate)
                except OSError:
                    start_dir = ""
        try:
            result = subprocess.run(
                [sys.executable, "-c", script, start_dir],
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

    def create_project(self, parent_dir, project_name="", *, template="article", paper_title="",
                       target_journal="", use_existing_dir=False):
        if template not in _CLASSES:
            raise ValueError("未知的 LaTeX 模板")
        parent = Path(parent_dir).expanduser().resolve()
        project_name = project_name.strip()
        if use_existing_dir:
            directory = parent
            project_name = project_name or directory.name
        else:
            if (not project_name or project_name.endswith(".") or os.path.isreserved(project_name)
                    or any(c in '/\\:*?"<>|' or ord(c) < 32 for c in project_name)):
                raise ValueError("项目文件夹名称无效")
            directory = (parent / project_name).resolve()
            if directory.parent != parent or directory != parent / project_name:
                raise ValueError("项目文件夹必须位于存放目录内")
        directory.mkdir(parents=True, exist_ok=True)
        main = directory / "main.tex"
        manifest = directory / MANIFEST_NAME
        if os.path.lexists(main) or os.path.lexists(manifest):
            raise ValueError(_EXISTS)
        document_class, options, heading = _CLASSES[template]
        title = (" ".join(paper_title.split()) or "Manuscript").translate(_TEX_ESCAPES)
        source = rf"\documentclass[{options}]{{{document_class}}}" + _STARTER.replace(
            "HEADING", "\\" + heading).replace("TITLE", title)
        figures = directory / "figures"
        if figures.resolve() != figures:
            raise ValueError("figures 必须位于项目文件夹内")
        figures.mkdir(exist_ok=True)
        for filename, contents in (
            ("refs.bib", "@article{sample2026, author={Author, A.}, title={Sample Reference}, "
             "journal={Journal of Science}, year={2026}, volume={1}, pages={1--10}}\n"),
            (".gitignore", "*.aux\n*.bbl\n*.blg\n*.log\n*.out\n*.synctex.gz\n"),
        ):
            try:
                with (directory / filename).open("x", encoding="utf-8") as stream:
                    stream.write(contents)
            except FileExistsError:
                continue
        try:
            with main.open("x", encoding="utf-8") as stream:
                stream.write(source)
        except FileExistsError:
            raise ValueError(_EXISTS) from None
        self.write_manifest(directory, main, project_name=project_name, target_journal=target_journal)
        return directory, main
