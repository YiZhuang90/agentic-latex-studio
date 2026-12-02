"""Single-flight compilation and rollback for mutable TeX build files."""
from concurrent.futures import Future
from functools import cache
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import Condition, Event, Thread
import time

from .log_parser import parse_log, recorder_files
from .win_proc import Cancelled, retry_file_op, run_tool


def read(path):
    try:
        return retry_file_op(path.read_bytes)
    except FileNotFoundError:
        return b""


def aux_hash(data):
    lines = [line for line in data.splitlines()
             if not re.search(rb"\\@LN|\\def\\@LN|lineno", line)]
    return hashlib.sha256(b"\n".join(lines)).digest()


def backup_aux(directory):
    return {str(path.relative_to(directory)): retry_file_op(path.read_bytes)
            for path in directory.rglob("*") if path.suffix in (".aux", ".out", ".bbl") and path.is_file()}


def restore_aux(directory, backup):
    for path in directory.rglob("*"):
        if path.suffix in (".aux", ".out", ".bbl") and path.is_file() and str(path.relative_to(directory)) not in backup:
            retry_file_op(path.unlink)
    for name, data in backup.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        retry_file_op(lambda: path.write_bytes(data))


def aux_state(directory):
    return {name: aux_hash(raw) for name, raw in backup_aux(directory).items() if name.endswith((".aux", ".out"))}


def bibliography_key(directory, cwd):
    parts = []
    bib_files = []
    for name, data in sorted(backup_aux(directory).items()):
        if not name.endswith(".aux"):
            continue
        for kind, value in re.findall(rb"\\(citation|bibdata|bibstyle)\{([^{}\r\n]*)\}", data):
            parts.append((name, kind, value))
            if kind in (b"bibdata", b"bibstyle"):
                suffix = ".bib" if kind == b"bibdata" else ".bst"
                for token in value.decode("utf-8", errors="replace").split(","):
                    source = cwd / token.strip()
                    if source.suffix.lower() != suffix:
                        source = Path(str(source) + suffix)
                    bib_files.append(source.resolve())
                    parts.append((str(source), hashlib.sha256(read(source)).hexdigest()))
    if not any(len(part) == 3 and part[1] == b"bibdata" for part in parts):
        return None, bib_files
    return hashlib.sha256(repr(parts).encode()).hexdigest(), bib_files


def file_stamp(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


@cache
def probe(executable):
    result = run_tool([executable, "--help"], timeout=10)
    text = (result.stdout + result.stderr).decode(errors="replace")
    options = ("disable-installer", "max-print-line", "undump", "fmt", "recorder", "draftmode",
               "synctex", "halt-on-error", "file-line-error", "c-style-errors", "initialize", "ini",
               "shell-restricted", "restrict-write18")
    return {name: match[0] for name in options
            if (match := re.search(r"(?<![\w-])--?" + name + r"(?![\w-])", text, re.I))}


@cache
def kpsewhich(name):
    executable = shutil.which("kpsewhich")
    if not executable:
        return None
    try:
        result = run_tool([executable, "--disable-installer", name], timeout=8)
        if result.returncode and re.search(rb"unrecognized|unknown|invalid option", result.stderr, re.I):
            # MiKTeX's findtexmf searches installed packages unless --must-exist is set.
            lookup = shutil.which("findtexmf") or executable
            result = run_tool([lookup, name], timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return result.stdout.decode(errors="replace").strip() or None
    return None


class Request:
    def __init__(self, key, compile_job):
        self.key = key
        self.compile_job = compile_job
        self.cancel = Event()
        self.first = Future()
        self.final = Future()

    def reject(self, exc):
        for future in (self.first, self.final):
            if not future.done():
                future.set_exception(exc)


class Compiler:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "builds"
        self.condition = Condition()
        self.running = self.pending = None
        self.closed = False
        self.thread = Thread(target=self.run, name="latex-build-queue", daemon=True)
        self.thread.start()

    def submit(self, key, compile_job):
        with self.condition:
            for existing in (self.pending, self.running):
                if existing and existing.key == key and not existing.cancel.is_set() and not existing.final.done():
                    return existing
            if self.pending:
                self.pending.reject(Cancelled("Build superseded"))
            if self.running:
                self.running.cancel.set()
            self.pending = Request(key, compile_job)
            self.condition.notify()
            return self.pending

    def busy(self, path=None):
        with self.condition:
            return any(request and (path is None or request.key[0] == path)
                       for request in (self.running, self.pending))

    def run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or self.pending)
                if self.closed:
                    return
                request = self.running = self.pending
                self.pending = None
            try:
                result = request.compile_job(request)
            except Exception as exc:
                request.reject(exc)
            else:
                if not request.first.done():
                    request.first.set_result(result)
                request.final.set_result(result)
            finally:
                with self.condition:
                    self.running = None
                    self.condition.notify_all()

    def wait_idle(self):
        with self.condition:
            self.condition.wait_for(lambda: not (self.running or self.pending))

    def close(self):
        with self.condition:
            self.closed = True
            if self.running:
                self.running.cancel.set()
            if self.pending:
                self.pending.reject(Cancelled("Server shutting down"))
            self.condition.notify()
        self.thread.join()

    def compile(self, tex_path, request, publish, *, full_clean=False, use_fmt=True, diff=False,
                prepare=None, build_variant=None):
        started = time.perf_counter()
        executable = shutil.which("pdflatex")
        if not executable:
            raise ValueError("pdflatex was not found on PATH")
        flags = probe(executable)
        variant = build_variant or ("diff" if diff else "normal")
        directory = self.root / variant / hashlib.sha256(
            os.path.normcase(str(tex_path)).encode()).hexdigest()[:24]
        if full_clean and directory.exists():
            retry_file_op(lambda: shutil.rmtree(directory))
        directory.mkdir(parents=True, exist_ok=True)
        source = prepare(directory) if prepare else tex_path
        cwd = tex_path.parent
        base = directory / "studio"
        files = {ext: base.with_suffix(ext) for ext in (".pdf", ".log", ".blg", ".fls", ".synctex.gz", ".bbl")}
        signature = directory / "bib.sha256"
        previous_signature = read(signature)
        backup = backup_aux(directory)
        previous = aux_state(directory)
        input_stamp = file_stamp(tex_path)
        source_hash = hashlib.sha256(read(tex_path)).hexdigest()
        width = 4096 if "max-print-line" in flags else 79
        security = flags.get("shell-restricted") or flags.get("restrict-write18") or "-no-shell-escape"
        argv = [executable, "-interaction=nonstopmode", "-jobname=studio", f"-output-directory={directory}", security]
        for name in ("disable-installer", "recorder", "halt-on-error", "file-line-error"):
            if name in flags:
                argv.append(flags[name])
        if "file-line-error" not in flags and "c-style-errors" in flags:
            argv.append(flags["c-style-errors"])
        for name, value in (("synctex", 1), ("max-print-line", width)):
            if name in flags:
                argv.append(f"{flags[name]}={value}")
        fmt = self.format_file(executable, flags, directory, source, cwd, request.cancel) if use_fmt and not diff else None
        pass_count = 0
        used_fmt = False
        bib_log = ""
        conflict = any(tex_path.with_suffix(ext).exists() for ext in (".aux", ".fls", ".synctex.gz"))
        workshop = "Build artifacts exist beside the source. Agentic LaTeX Studio uses an isolated build directory." if conflict else None

        def diagnostics(fallback=""):
            return parse_log(
                read(files[".log"]).decode(errors="replace") or fallback, bib_log,
                read(files[".fls"]).decode(errors="replace"), cwd, str(source), width,
            )

        def output(status, diag, pdf=False):
            dependencies = {Path(path): file_stamp(Path(path)) for path in recorder_files(
                read(files[".fls"]).decode(errors="replace"), cwd)
                if Path(path).suffix.lower() in (".tex", ".bib", ".bst", ".sty", ".cls")
                or (Path(path).is_relative_to(cwd) and Path(path).suffix.lower() in
                    (".pdf", ".png", ".jpg", ".jpeg", ".eps", ".mps", ".jbig2"))}
            _, bib_files = bibliography_key(directory, cwd)
            dependencies.update((path, file_stamp(path)) for path in bib_files)
            dependencies[tex_path] = input_stamp
            info = {"status": status, "timing_ms": round((time.perf_counter() - started) * 1000, 2),
                    "pass_count": pass_count, "used_fmt": used_fmt,
                    "workshop_conflict_warning": workshop, "diagnostics": diag}
            if request.cancel.is_set():
                raise Cancelled("Build superseded")
            return publish(info, files[".pdf"] if pdf else None, files[".synctex.gz"],
                           source, dependencies, source_hash)

        def latex(draft=False):
            nonlocal pass_count, fmt, used_fmt
            pass_count += 1
            retry_file_op(lambda: files[".log"].unlink(missing_ok=True))
            before = backup_aux(directory) if fmt else None
            options = [flags["draftmode"]] if draft else []
            if fmt:
                selector = flags.get("undump") or flags["fmt"]
                result = run_tool([*argv, *options, f"{selector}={fmt}", str(source)],
                                  cwd=cwd, cancel=request.cancel)
                if result.returncode == 0:
                    used_fmt = True
                    return result
                restore_aux(directory, before)
                fmt = None
                used_fmt = False
                if pass_count == 4:
                    return result
                pass_count += 1
            return run_tool([*argv, *options, str(source)], cwd=cwd, cancel=request.cancel)

        def discard_pdf():
            for extension in (".pdf", ".synctex.gz"):
                retry_file_op(lambda: files[extension].unlink(missing_ok=True))

        def failed(result):
            diag = diagnostics((result.stdout + result.stderr).decode(errors="replace"))
            if not diag["error_count"]:
                message = (result.stderr or result.stdout).decode(errors="replace").strip()[-1200:]
                error = {"file": str(source), "line": None, "message": message or "TeX did not produce a PDF"}
                diag.update(errors=[error], first_error=error, error_count=1)
            restore_aux(directory, backup)
            return output("error", diag)

        try:
            discard_pdf()
            result = latex()
            if result.returncode or not files[".pdf"].exists():
                return failed(result)
            current = aux_state(directory)
            digest, _ = bibliography_key(directory, cwd)
            run_bib = digest is not None and (
                digest.encode() != previous_signature or not files[".bbl"].is_file())
            if digest and not run_bib:
                bib_log = read(files[".blg"]).decode(errors="replace")
            rerun = run_bib or current != previous
            if not rerun:
                return output("ok", diagnostics(), pdf=True)
            first = output("ok", diagnostics(), pdf=True)
            request.first.set_result(first)
            if run_bib:
                bib = shutil.which("bibtex")
                if bib is None:
                    raise ValueError("BibTeX was requested by the document but was not found on PATH")
                env = dict(os.environ, openout_any="r",
                           BIBINPUTS=str(cwd) + os.pathsep + os.environ.get("BIBINPUTS", ""),
                           BSTINPUTS=str(cwd) + os.pathsep + os.environ.get("BSTINPUTS", ""))
                bib_flags = ["--disable-installer"] if "disable-installer" in flags else []
                result = run_tool([bib, *bib_flags, str(base)], cwd=cwd, cancel=request.cancel, env=env)
                bib_log = read(files[".blg"]).decode(errors="replace") or result.stdout.decode(errors="replace")
                if result.returncode > 1 or (result.returncode and not files[".bbl"].is_file()):
                    return failed(result)
                if "draftmode" in flags:
                    result = latex(draft=True)
                    if result.returncode:
                        return failed(result)
            while pass_count < 4:
                discard_pdf()
                result = latex()
                if result.returncode or not files[".pdf"].exists():
                    return failed(result)
                new = aux_state(directory)
                if new == current:
                    break
                current = new
            final = output("ok", diagnostics(), pdf=True)
            if run_bib:
                retry_file_op(lambda: signature.write_text(digest, encoding="ascii"))
            return final
        except BaseException as exc:
            restore_aux(directory, backup)
            if isinstance(exc, (Cancelled, subprocess.TimeoutExpired)):
                raise
            if request.first.done() and isinstance(exc, (OSError, ValueError)):
                error = {"file": str(source), "line": None, "message": str(exc)}
                diag = diagnostics()
                diag["errors"].append(error)
                diag.update(error_count=len(diag["errors"]), first_error=diag["errors"][0])
                return output("error", diag)
            raise

    def format_file(self, executable, flags, directory, tex_path, cwd=None, cancel=None):
        selector = flags.get("undump") or flags.get("fmt")
        ini = flags.get("initialize") or flags.get("ini")
        if not selector or not ini:
            return None
        source = Path(tex_path).resolve()
        work_cwd = Path(cwd).resolve() if cwd else source.parent
        data = read(source)
        match = re.search(rb"(?m)^(?![ \t]*%)([^\r\n]*?)(\\begin\s*\{document\})", data)
        if not match:
            return None
        preamble = data[:match.start(2)]
        uncommented_head = b"\n".join(
            ln for ln in preamble.splitlines() if ln.strip() and not ln.lstrip().startswith(b"%")
        ).lstrip()
        if not re.match(rb"\\(?:documentclass|RequirePackage|PassOptionsToPackage)\b", uncommented_head):
            return None

        use_mylatex = bool(
            re.match(rb"\s*(?:\\endofdump\b|\\csname\s+endofdump\\endcsname)", data[match.end(2):])
            and kpsewhich("mylatexformat.ltx")
        )
        # Include local preamble dependencies in the format cache key.
        hashed = hashlib.sha256(b"fmt_v2\x00" + preamble)
        try:
            for path in sorted(work_cwd.iterdir()):
                if path.is_file() and path.resolve() != source and path.suffix in (".tex", ".sty", ".cls", ".cfg", ".def"):
                    hashed.update(path.name.encode("utf-8", errors="replace"))
                    hashed.update(read(path))
        except OSError:
            pass
        key = hashed.hexdigest()
        fmt = (directory / "studio-preamble.fmt").resolve()
        stamp = directory / "fmt.sha256"
        if fmt.is_file() and read(stamp).decode(errors="replace") == key:
            return fmt
        retry_file_op(lambda: fmt.unlink(missing_ok=True))
        options = [flags["disable-installer"]] if "disable-installer" in flags else []
        try:
            if use_mylatex:
                package = kpsewhich("mylatexformat.ltx")
                argv = [
                    executable, ini, *options, "-interaction=nonstopmode", "-no-shell-escape",
                    "-jobname=studio-preamble", f"-output-directory={directory}", "&pdflatex", package, str(source),
                ]
            else:
                ini_hook = (
                    b"\n\\makeatletter\n"
                    b"\\let\\studio@orig@dc\\documentclass\n"
                    b"\\let\\studio@orig@rp\\RequirePackage\n"
                    b"\\let\\studio@orig@pop\\PassOptionsToPackage\n"
                    b"\\def\\studio@doc{document}\n"
                    b"\\long\\def\\studio@skip#1\\begin#2{%\n"
                    b"  \\def\\studio@tmp{#2}%\n"
                    b"  \\ifx\\studio@tmp\\studio@doc\n"
                    b"    \\expandafter\\studio@finish\n"
                    b"  \\else\n"
                    b"    \\expandafter\\studio@skip\n"
                    b"  \\fi\n"
                    b"}\n"
                    b"\\def\\studio@finish{%\n"
                    b"  \\let\\documentclass\\studio@orig@dc\n"
                    b"  \\let\\RequirePackage\\studio@orig@rp\n"
                    b"  \\let\\PassOptionsToPackage\\studio@orig@pop\n"
                    b"  \\begin{document}%\n"
                    b"}\n"
                    b"\\everyjob\\expandafter{\\the\\everyjob"
                    b"\\let\\documentclass\\studio@skip"
                    b"\\let\\RequirePackage\\studio@skip"
                    b"\\let\\PassOptionsToPackage\\studio@skip}\n"
                    b"\\makeatother\n"
                    b"\\dump\n"
                )
                ini_path = (directory / "studio-preamble.ini").resolve()
                retry_file_op(lambda: ini_path.write_bytes(preamble + ini_hook))
                argv = [
                    executable, ini, *options, "-interaction=nonstopmode", "-no-shell-escape",
                    "-jobname=studio-preamble", f"-output-directory={directory}", "&pdflatex", str(ini_path),
                ]
            result = run_tool(argv, cwd=work_cwd, cancel=cancel, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if result.returncode or not fmt.is_file():
            retry_file_op(lambda: fmt.unlink(missing_ok=True))
            return None
        retry_file_op(lambda: stamp.write_text(key, encoding="ascii"))
        return fmt
