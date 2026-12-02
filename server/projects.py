"""Project manifests and the shared most-recently-used project registry."""

from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path, PureWindowsPath
import subprocess
import sys
import tempfile
from threading import RLock

from server.win_proc import retry_file_op


MANIFEST_NAME = ".latex-studio.json"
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
import sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk()
root.withdraw()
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
