"""Persistent WSL2 TeXpresso preview sessions. Project files are read-only here."""

import base64
from collections import deque
from functools import cache
import hashlib
import json
import os
from pathlib import Path
import posixpath
from queue import Empty, Queue
import re
import subprocess
import tarfile
import tempfile
from threading import Lock, RLock, Thread
import time
from uuid import uuid4

from server.compiler import file_stamp
from server.synctex_engine import pdf_line_metric


_WSL = ("wsl", "-d", "Ubuntu", "--exec")
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_INSTALL = '$HOME/.local/share/agentic-latex-studio'
_RAM_ROOT = "/tmp/als_turbo"
_MAX_INT = 2**31 - 1
_TIMEOUT = 25
_STRING_ESCAPES = {'"': r'\"', "\\": r"\\", "\n": r"\n", "\r": r"\r", "\t": r"\t"}
_SEXPR_SPECIAL = re.compile(r'["\\\x00-\x1f]')
_STAGE = '''set -eu
mkdir -p /tmp/als_turbo
mkdir -m 700 -- "$1"
tar --no-same-owner -xf - -C "$1"
'''
# The Linux side reads the generated files and streams them on the existing pipe.
# This avoids a new wsl.exe process or a round trip through the WSL UNC mount per frame.
_RELAY = '''import os, signal, subprocess, sys
from pathlib import Path

root, main = Path(sys.argv[1]), Path(sys.argv[2])
install = Path.home() / ".local/share/agentic-latex-studio"
env = dict(os.environ, SDL_VIDEODRIVER="dummy", PATH=f"{install / 'bin'}:{os.environ['PATH']}")
process = subprocess.Popen([install / "texpresso/build/texpresso", "-tectonic", "-stream",
                            "-headless", "-I", root, root / main],
                           cwd=root, env=env, stdout=subprocess.PIPE, start_new_session=True)
out = sys.stdout.buffer
try:
    for line in process.stdout:
        if line.startswith((b"DONE-DUMP ", b"DONE-TEXT ")):
            name = ".frame.png" if line.startswith(b"DONE-DUMP ") else ".text.json"
            data = (root / name).read_bytes()
            out.write(line + f"DATA {len(data)}\\n".encode())
            out.write(data)
        else:
            out.write(line)
        out.flush()
finally:
    with process.stdout:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        process.wait()
'''


class TurboError(RuntimeError):
    """A Turbo preview could not be produced."""


class _Disconnected(TurboError):
    pass


@cache
def is_turbo_available() -> bool:
    """Probe the Ubuntu WSL2 distro and its installed preview executables once."""
    try:
        result = subprocess.run(
            ("wsl", "--list", "--verbose"), capture_output=True, timeout=3,
            creationflags=_NO_WINDOW, check=True,
        )
        listing = result.stdout.decode("utf-16-le" if b"\0" in result.stdout else "utf-8",
                                       errors="replace").lstrip("\ufeff")
        if not re.search(r"^\s*\*?\s*Ubuntu[ \t]+.*[ \t]+2[ \t]*\r?$", listing, re.MULTILINE):
            return False
        return subprocess.run(
            (*_WSL, "sh", "-c", f'test -x "{_INSTALL}/texpresso/build/texpresso" && '
             f'test -x "{_INSTALL}/texpresso/build/texpresso-xetex" && '
             f'test -x "{_INSTALL}/bin/tectonic"'),
            capture_output=True, timeout=4, creationflags=_NO_WINDOW,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _command(verb, *args):
    def quote(value):
        def escape(match):
            char = match[0]
            return _STRING_ESCAPES.get(char, f"\\{ord(char):03o}")

        return '"' + _SEXPR_SPECIAL.sub(escape, value) + '"'

    atoms = [verb, *(quote(arg) if isinstance(arg, str) else str(arg) for arg in args)]
    return ("(" + " ".join(atoms) + ")\n").encode("utf-8")


def _open_file(path, content):
    return _command("open-base64", path, base64.b64encode(content).decode("ascii"))


def _page_index(page):
    if type(page) is not int or not 1 <= page <= _MAX_INT:
        raise ValueError("Turbo page must be a positive 1-based integer")
    return page - 1


def normalize_text_lines(lines):
    return [pdf_line_metric({
        "text": line["text"], "bbox": (line["x0"], line["y0"], line["x1"], line["y1"]),
        "baseline_y": line["baseline_y"],
        "char_boxes": [(char["c"], char["x0"], char["x1"]) for char in line["chars"]],
    }) for line in lines]


def _primer_pair(directory, stem):
    if not directory.is_dir():
        return None
    bases = ["studio", stem]
    revisions = []
    for aux in directory.glob("*.aux"):
        if aux.stem.startswith(f"{stem}_"):
            try:
                revisions.append((aux.stat().st_mtime_ns, aux.stem))
            except FileNotFoundError:
                pass
    bases.extend(name for _, name in sorted(revisions, reverse=True))
    partial = None
    for name in bases:
        aux, bbl = (directory / f"{name}{ext}" for ext in (".aux", ".bbl"))
        if aux.is_file() and bbl.is_file():
            return aux, bbl
        if partial is None and (aux.is_file() or bbl.is_file()):
            partial = aux, bbl
    return partial


def _primers(directories, stem):
    partial = None
    for directory in directories:
        pair = _primer_pair(directory, stem)
        if pair and all(path.is_file() for path in pair):
            break
        partial = partial or pair
    else:
        pair = partial
    if not pair:
        return {}
    files = {}
    for path in pair:
        try:
            files[f"{stem}{path.suffix}"] = path.read_bytes()
        except FileNotFoundError:
            pass
    aux_root = pair[0].parent.resolve()
    todo = deque([files.get(f"{stem}.aux", b"")])
    while todo:
        for name in re.findall(rb"\\@input\{([^{}]+\.aux)\}", todo.popleft()):
            rel = name.decode("utf-8", errors="replace")
            path = (aux_root / rel).resolve()
            if rel not in files and path.is_relative_to(aux_root):
                try:
                    files[rel] = path.read_bytes()
                except FileNotFoundError:
                    continue
                todo.append(files[rel])
    return files


def _relay_output(stream, replies, progress, log, log_lock):
    try:
        for line in stream:
            if line.startswith(b"PAGES-READY "):
                progress.append(int(line.split()[1]))
            elif line.startswith((b"DONE-", b"ERROR-")):
                data = None
                if line.startswith((b"DONE-DUMP ", b"DONE-TEXT ")):
                    header = stream.readline().split()
                    if len(header) != 2 or header[0] != b"DATA":
                        raise ValueError("Missing Turbo payload header")
                    size = int(header[1])
                    data = stream.read(size)
                    if len(data) != size:
                        raise EOFError("Incomplete Turbo payload")
                replies.put((line, data))
            elif line.startswith((b"(append log ", b"(truncate log ")):
                op, _, raw_offset, *rest = line.rstrip(b"\n").split(b" ", 3)
                with log_lock:
                    if op == b"(truncate":
                        del log[int(raw_offset[:-1]):]
                    else:
                        offset = int(raw_offset)
                        value = re.sub(rb"\\(.)", lambda m: {b"n": b"\n", b"r": b"\r", b"t": b"\t"}
                                       .get(m[1], m[1]), rest[0][1:-2])
                        if len(log) < offset:
                            log.extend(b" " * (offset - len(log)))
                        log[offset:offset + len(value)] = value
    except (OSError, ValueError, EOFError):
        pass
    finally:
        replies.put(None)


class TurboSession:
    """A private WSL staging tree and a replayable TeXpresso editor session."""

    def __init__(self, project_dir, main_tex, build_dir=None):
        if not is_turbo_available():
            raise TurboError("TeXpresso Turbo is unavailable in Ubuntu WSL2")
        self.project_dir = Path(project_dir).resolve()
        source = (self.project_dir / main_tex).resolve()
        if not source.is_relative_to(self.project_dir) or not source.is_file() or source.suffix.lower() != ".tex":
            raise ValueError("Turbo needs a main .tex file inside the project")
        self._main = source.relative_to(self.project_dir).as_posix()
        directories = [self.project_dir / "build", source.parent / "build", source.parent]
        if build_dir is not None:
            directories.insert(0, Path(build_dir))
        self._primers = _primers(directories, source.stem)
        digest = hashlib.sha256(f"{source}\0{uuid4()}".encode()).hexdigest()[:24]
        self._remote = f"{_RAM_ROOT}/{digest}"
        self._lock = RLock()
        self._log_lock = Lock()
        self._log = bytearray()
        self._buffers = {}
        self._tex_stamps = {}
        self._pending = []
        self._process = None
        self._reader = None
        self._stderr_reader = None
        self._page_counts = deque(maxlen=1)
        self._closed = False
        try:
            self._stage()
            self._start()
        except (OSError, subprocess.SubprocessError) as exc:
            self.close()
            raise TurboError(f"Could not start TeXpresso Turbo: {exc}") from exc
        except BaseException:
            self.close()
            raise

    @property
    def active(self) -> bool:
        process = self._process
        return process is not None and process.poll() is None

    @property
    def tex_log(self) -> str:
        with self._log_lock:
            return self._log.decode("utf-8", errors="replace")

    def _project_files(self):
        for folder, dirs, names in os.walk(self.project_dir):
            folder = Path(folder)
            dirs[:] = [name for name in dirs if name not in {".git", ".svn", ".hg", ".latex-studio"}
                       and not (folder / name).is_symlink() and not (folder / name).is_junction()]
            for name in names:
                path = folder / name
                if not path.is_symlink() and path.is_file():
                    yield path

    def _stage(self):
        aliases = {}
        with tempfile.TemporaryFile() as archive:
            with tarfile.open(fileobj=archive, mode="w") as tar:
                for path in self._project_files():
                    rel = path.relative_to(self.project_dir).as_posix()
                    if rel in (".frame.png", ".text.json") or path.suffix.lower() == ".eps":
                        continue
                    if path.suffix.lower() == ".tex":
                        self._tex_stamps[path] = file_stamp(path)
                    tar.add(path, arcname=rel, recursive=False)
                    if rel.lower().endswith("-eps-converted-to.pdf"):
                        aliases[rel[:-len("-eps-converted-to.pdf")] + ".pdf"] = path
                for rel, path in aliases.items():
                    tar.add(path, arcname=rel, recursive=False)
            archive.seek(0)
            subprocess.run((*_WSL, "sh", "-c", _STAGE, "stage", self._remote), stdin=archive,
                           capture_output=True, timeout=60, creationflags=_NO_WINDOW, check=True)

    def _start(self):
        if self._closed:
            raise TurboError("Turbo session is closed")
        self._replies = Queue()
        self._errors = deque(maxlen=16)
        self._page_counts = deque(self._page_counts, maxlen=1)
        with self._log_lock:
            self._log = bytearray()
        process = subprocess.Popen(
            (*_WSL, "python3", "-u", "-c", _RELAY, self._remote, self._main),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW,
        )
        self._process = process
        self._reader = Thread(target=_relay_output, args=(process.stdout, self._replies, self._page_counts,
                                                         self._log, self._log_lock), daemon=True)
        self._stderr_reader = Thread(target=self._read_errors, args=(process.stderr, self._errors), daemon=True)
        self._reader.start()
        self._stderr_reader.start()
        self._pending.clear()
        self._send(b"".join(_open_file(name, data) for name, data in self._primers.items()) +
                   b"".join(_open_file(name, data) for name, data in self._buffers.items()) +
                   _command("resume"))

    @staticmethod
    def _read_errors(stream, errors):
        try:
            for line in stream:
                errors.append(line[-1000:])
        except OSError:
            pass

    def _send(self, data):
        try:
            self._process.stdin.write(data)
            self._process.stdin.flush()
        except OSError as exc:
            raise _Disconnected("TeXpresso stopped while writing commands") from exc

    def _request(self, command, kind):
        for attempt in range(2):
            try:
                if not self.active:
                    self._stop()
                    self._start()
                self._send(b"".join(self._pending) + command)
                self._pending.clear()
                reply = self._replies.get(timeout=_TIMEOUT)
                if reply is None:
                    raise _Disconnected("TeXpresso exited while generating a preview")
                line, data = reply
                if line.startswith(b"ERROR-" + kind + b" "):
                    raise TurboError(line.decode("utf-8", errors="replace").strip())
                if not line.startswith(b"DONE-" + kind + b" "):
                    raise _Disconnected("Unexpected TeXpresso response")
                return line.split(), data
            except (Empty, OSError, _Disconnected) as exc:
                self._stop()
                if attempt:
                    details = b"".join(self._errors)[-2000:].decode("utf-8", errors="replace").strip()
                    raise TurboError(f"TeXpresso did not complete the preview. {details}".rstrip()) from exc

    def _source(self, rel_path):
        path = (self.project_dir / rel_path).resolve()
        if not path.is_relative_to(self.project_dir) or path.suffix.lower() != ".tex" or not path.is_file():
            raise ValueError("Turbo can edit existing .tex files inside the project")
        rel = path.relative_to(self.project_dir).as_posix()
        return path, posixpath.relpath(rel, posixpath.dirname(self._main) or ".")

    def _sync_full(self, name, data):
        if self._buffers.get(name) != data:
            self._pending.append(_open_file(name, data))
            self._buffers[name] = data

    def apply_change(self, rel_path: str, byte_offset: int, delete_len: int, insert_text: str):
        """Queue a byte edit with the next engine request and return the new source bytes."""
        with self._lock:
            if self._closed:
                raise TurboError("Turbo session is closed")
            path, name = self._source(rel_path)
            old = self._buffers[name] if name in self._buffers else path.read_bytes()
            if (type(byte_offset) is not int or type(delete_len) is not int or
                    not 0 <= byte_offset <= byte_offset + delete_len <= min(len(old), _MAX_INT)):
                raise ValueError("Turbo edit range is outside the source buffer")
            end = byte_offset + delete_len
            if any(pos < len(old) and old[pos] & 0xC0 == 0x80 for pos in (byte_offset, end)):
                raise ValueError("Turbo edit splits a UTF-8 character")
            inserted = insert_text.encode("utf-8")
            if old[byte_offset:end] == inserted:
                return old
            if name not in self._buffers:
                self._sync_full(name, old)
            updated = old[:byte_offset] + inserted + old[end:]
            self._pending.append(_command("change", name, byte_offset, delete_len, insert_text))
            self._buffers[name] = updated
            return updated

    def sync_full_tex(self, rel_path: str, content: str | bytes):
        with self._lock:
            if self._closed:
                raise TurboError("Turbo session is closed")
            _, name = self._source(rel_path)
            self._sync_full(name, content.encode("utf-8") if isinstance(content, str) else content)

    def sync_project_tex(self, pending, *, discover=False):
        """Keep the VFS current without replacing unsaved live edits."""
        with self._lock:
            changed = {path: stamp for path in self._tex_stamps.keys() - pending
                       if (stamp := file_stamp(path)) != self._tex_stamps[path]}
            if discover or changed:
                changed.update((path, file_stamp(path)) for path in self._project_files()
                               if path.suffix.lower() == ".tex" and path not in self._tex_stamps and path not in pending)
            for path, stamp in changed.items():
                rel = path.relative_to(self.project_dir).as_posix()
                name = posixpath.relpath(rel, posixpath.dirname(self._main) or ".")
                # Hide the old staged contents if an input was removed on disk.
                try:
                    current = path.read_bytes() if stamp is not None else b""
                except FileNotFoundError:
                    current, stamp = b"", None
                self._sync_full(name, current)
                self._tex_stamps[path] = stamp

    def source_written(self, path):
        with self._lock:
            self._tex_stamps[path] = file_stamp(path)

    def render_page_png(self, page_1idx: int, dpi: int = 144) -> tuple[bytes, float]:
        page = _page_index(page_1idx)
        if type(dpi) is not int or not 1 <= dpi <= 1200:
            raise ValueError("Turbo DPI must be an integer between 1 and 1200")
        started = time.perf_counter()
        with self._lock:
            reply, data = self._request(_command("dump-page", page, dpi, f"{self._remote}/.frame.png"), b"DUMP")
            if int(reply[1]) != page or int(reply[2]) != len(data) or not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise TurboError("TeXpresso returned an invalid PNG frame")
        return data, (time.perf_counter() - started) * 1000

    def extract_page_text(self, page_1idx: int) -> dict:
        page = _page_index(page_1idx)
        with self._lock:
            reply, data = self._request(_command("dump-text", page, f"{self._remote}/.text.json"), b"TEXT")
            if int(reply[1]) != page:
                raise TurboError("TeXpresso returned text for a different page")
            return json.loads(data)

    def page_count(self) -> int:
        with self._lock:
            reply, _ = self._request(_command("page-count"), b"PAGES")
            return int(reply[1])

    def frame_page_count(self, page: int) -> int:
        """Use the last completed pagination while the new pass runs behind a frame."""
        try:
            count = self._page_counts[-1]
        except IndexError:
            count = self.page_count()
        return max(page, count)

    def _stop(self):
        process, self._process = self._process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for reader in (self._reader, self._stderr_reader):
            reader.join(timeout=2)
        process.stdout.close()
        process.stderr.close()

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop()
            try:
                subprocess.run((*_WSL, "rm", "-rf", "--", self._remote), capture_output=True,
                               timeout=5, creationflags=_NO_WINDOW)
            except (OSError, subprocess.SubprocessError):
                pass
