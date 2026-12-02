"""Byte-exact local version history for a LaTeX document."""
from contextlib import contextmanager
from datetime import datetime
from difflib import SequenceMatcher
import errno
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
from threading import RLock
import time

from .win_proc import retry_file_op

SUFFIXES = {".tex", ".bib", ".sty", ".cls"}
MAX_BYTES = 2 * 1024 * 1024
RESERVED = re.compile(r"^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$", re.I)
INCLUDE = re.compile(r"%[^\r\n]*|\\(?:input|include)\s*\{([^{}\r\n]+)\}|\\.")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def doc_key(tex_path):
    return digest(os.path.normcase(str(Path(tex_path).resolve())).encode("utf-8"))[:24]


def validate_rel_path(rel, root):
    root = Path(root).resolve()
    windows = PureWindowsPath(rel)
    if (not windows.parts or windows.anchor or ":" in str(rel) or
            any(part == ".." or RESERVED.fullmatch(part.split(".")[0].rstrip(" "))
                or part.endswith((" ", ".")) for part in windows.parts)):
        raise ValueError(f"Invalid checkpoint path: {rel}")
    candidate = root
    for part in windows.parts:
        candidate /= part
        if not candidate.resolve().is_relative_to(root):
            raise ValueError(f"Checkpoint path escapes the document directory: {rel}")
    return candidate


def stable_read_bytes(path):
    for attempt in range(4):
        before = path.stat()
        data = path.read_bytes()
        after = path.stat()
        if (before.st_mtime_ns, before.st_size) == (after.st_mtime_ns, after.st_size) and len(data) == after.st_size:
            return data
        if attempt < 3:
            time.sleep(0.025)
    raise OSError(f"Source changed while reading: {path}")


def decode(data):
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def include_rel(value):
    rel = value.strip().replace("\\", "/")
    return rel + ".tex" if rel and not Path(rel).suffix else rel


def collect_sources(main_path, dep_files=(), prev_tracked=()):
    main_path = Path(main_path).resolve()
    root = main_path.parent
    sources, deleted, skipped = {}, set(), set()
    seen = set()

    def collect(rel, scan_depth=0):
        try:
            path = validate_rel_path(rel, root)
        except (ValueError, RuntimeError):
            if rel == main_path.name:
                raise
            return
        rel = path.relative_to(root).as_posix()
        if rel in seen or path.suffix.lower() not in SUFFIXES:
            return
        seen.add(rel)
        try:
            if path.stat().st_size > MAX_BYTES:
                skipped.add(rel)
                return
            data = stable_read_bytes(path)
        except FileNotFoundError:
            if rel in prev_tracked:
                deleted.add(rel)
            return
        if len(data) > MAX_BYTES:
            skipped.add(rel)
            return
        sources[rel] = data
        if scan_depth and path.suffix.lower() == ".tex":
            for match in INCLUDE.finditer(decode(data)):
                if match[1] is not None:
                    collect(include_rel(match[1]), scan_depth - 1)

    dep_files = tuple(dep_files)
    initial_scan = not dep_files and not prev_tracked
    collect(main_path.name, 6 if initial_scan else 0)
    if initial_scan:
        for path in root.iterdir():
            if path.is_file() and path.suffix.lower() == ".bib":
                collect(path.name)
    for rel in prev_tracked:
        collect(rel)
    for file in dep_files:
        path = Path(file)
        if path.is_absolute():
            if not path.is_relative_to(root):
                continue
            path = path.relative_to(root)
        collect(path.as_posix())
    return sources, sorted(deleted), sorted(skipped)


def hashes(sources):
    return {rel: digest(data) for rel, data in sources.items()}


def tree_hash(files):
    return digest(json.dumps(sorted(files.items())).encode("utf-8"))


THREAD_LOCK = RLock()


@contextmanager
def file_lock(path):
    if os.name == "nt":
        import msvcrt

        def acquire(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)

        def release(stream):
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        def acquire(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        def release(stream):
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    with path.open("a+b") as stream:
        deadline = time.monotonic() + 5
        delay = 0.025
        while True:
            stream.seek(0)
            try:
                acquire(stream)
                break
            except OSError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 0.25)
        try:
            yield
        finally:
            stream.seek(0)
            release(stream)


class Checkpoints:
    def __init__(self, directory, *, min_age_s=600):
        self.root = Path(directory) / "checkpoints"
        self.min_age_s = min_age_s
        self.lock = THREAD_LOCK

    def doc_dir(self, main_path):
        return self.root / doc_key(main_path)

    @contextmanager
    def _locked(self, main_path):
        directory = self.doc_dir(main_path)
        with self.lock:
            directory.mkdir(parents=True, exist_ok=True)
            with file_lock(directory / ".lock"):
                yield directory, self._load(directory, main_path)

    @staticmethod
    def _load(directory, main_path):
        try:
            return json.loads(retry_file_op(lambda: (directory / "index.json").read_bytes()))
        except FileNotFoundError:
            return {"doc_path": str(main_path), "seq": 0, "head_id": None, "last_agent_ms": 0,
                    "tracked_rels": [], "entries": []}

    @staticmethod
    def _save(directory, index):
        tmp = directory / "index.tmp"
        retry_file_op(lambda: tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8"))
        retry_file_op(lambda: tmp.replace(directory / "index.json"))

    @staticmethod
    def _entry(index, cp_id):
        return next((entry for entry in reversed(index["entries"]) if entry["id"] == cp_id), None)

    def _head(self, index):
        return self._entry(index, index["head_id"]) or (index["entries"][-1] if index["entries"] else None)

    def _target(self, index, cp_id):
        entry = self._entry(index, cp_id)
        if entry is None:
            raise ValueError(f"找不到版本 {cp_id}")
        return entry

    @staticmethod
    def _blob(directory, sha):
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise ValueError("Invalid checkpoint blob ID")
        return directory / "blobs" / sha

    def _read_blob(self, directory, sha):
        try:
            data = self._blob(directory, sha).read_bytes()
        except OSError as exc:
            raise ValueError(f"无法读取版本文件 {sha}") from exc
        if digest(data) != sha:
            raise ValueError(f"版本文件校验失败 {sha}")
        return data

    def _new_entry(self, directory, index, path, sources, files, deleted, skipped,
                   *, kind, label, label_auto, build_id, previous, now):
        tree = tree_hash(files)
        if index["entries"]:
            now = max(now, index["entries"][-1]["epoch_ms"] + 1)
        blobs = directory / "blobs"
        blobs.mkdir(exist_ok=True)
        for rel, sha in files.items():
            blob = self._blob(directory, sha)
            if not blob.exists():
                tmp = directory / "blob.tmp"
                retry_file_op(lambda: tmp.write_bytes(sources[rel]))
                retry_file_op(lambda: tmp.replace(blob))
        added = removed = 0
        if previous:
            old_files = previous["files"]
            for rel in sorted(files.keys() | old_files.keys()):
                if old_files.get(rel) == files.get(rel):
                    continue
                old = decode(self._read_blob(directory, old_files[rel])).splitlines() if rel in old_files else []
                new = decode(sources.get(rel, b"")).splitlines()
                for tag, a, b, c, d in SequenceMatcher(None, old, new).get_opcodes():
                    if tag != "equal":
                        added += d - c
                        removed += b - a
        return {"id": f"cp_{now}_{tree[:8]}", "epoch_ms": now,
                "created_at": datetime.fromtimestamp(now / 1000).strftime("%Y-%m-%d %H:%M:%S"),
                "kind": kind, "label": label, "label_auto": label_auto, "main_rel": path.name,
                "source_sha256": files.get(path.name), "tree_sha256": tree, "build_id": build_id,
                "prev_id": previous["id"] if previous else None,
                "stats": {"added_lines": added, "deleted_lines": removed},
                "files": files, "deleted_rels": deleted, "skipped_rels": skipped}

    def _prune(self, index):
        entries = index["entries"]
        protected = {index["head_id"], entries[0]["id"]}
        pre_agent = next((entry for entry in reversed(entries) if entry["kind"] == "pre_agent"), None)
        if pre_agent:
            protected.add(pre_agent["id"])
        agents = [entry for entry in entries if entry["kind"] == "agent"]
        protected.update(entry["id"] for entry in agents[-25:])
        for kind, cap in (("auto", 60), ("restore_backup", 60), ("agent", 60),
                          ("manual", 80), ("pre_agent", 80)):
            for entry in entries[:]:
                if len(entries) <= cap:
                    break
                if entry["kind"] == kind and entry["id"] not in protected:
                    entries.remove(entry)

    def _gc(self, directory, index):
        referenced = {sha for entry in index["entries"] for sha in entry["files"].values()}
        cutoff = time.time() - self.min_age_s
        for blob in (directory / "blobs").glob("*"):
            try:
                if re.fullmatch(r"[0-9a-f]{64}", blob.name) and blob.name not in referenced and blob.stat().st_mtime < cutoff:
                    blob.unlink()
            except OSError:
                pass

    def record(self, main_path, dep_files=(), *, origin="auto", label=None, build_id=None, build_matches=None):
        path = Path(main_path).resolve()
        with self._locked(path) as (directory, index):
            head = self._head(index)
            try:
                sources, deleted, skipped = collect_sources(path, dep_files, index["tracked_rels"])
            except OSError:
                return None
            files = hashes(sources)
            if path.name not in files and path.name not in skipped:
                return None
            if (sources.get(path.name) == b"" and head and
                    head["files"].get(path.name) not in (None, digest(b""))):
                return None
            if build_id and build_matches and not build_matches(files):
                build_id = None
            now = time.time_ns() // 1_000_000
            tree = tree_hash(files)
            tracked = sorted(set(files) | set(deleted) | set(skipped))
            initial_seq = index["seq"]
            initial_tracked = index["tracked_rels"]
            index["tracked_rels"] = tracked
            same = head and tree == head["tree_sha256"]
            if same and origin == "agent" and head["kind"] == "auto" and head["epoch_ms"] >= index["last_agent_ms"]:
                head.update(kind="agent", label=label or "Agent 介入改稿", label_auto=not bool(label))
                index["last_agent_ms"] = now
                index["seq"] += 1
            elif same and origin == "manual" and label and head["kind"] == "auto":
                head.update(kind="manual", label=label, label_auto=False)
                index["seq"] += 1
            elif not same or (origin == "manual" and label):
                entries = index["entries"]
                kind = "baseline" if head is None else "auto" if origin == "app" else origin
                default_labels = {"baseline": "初始打开基线", "agent": "Agent 介入改稿", "pre_agent": "Agent 改稿前基线",
                                  "manual": "手动存档", "auto": "自动保存草稿"}
                coalesce = (kind == "auto" and len(entries) >= 2 and head is entries[-1] and
                            head["kind"] == entries[-2]["kind"] == "auto" and now - head["epoch_ms"] < 180_000)
                head = self._new_entry(directory, index, path, sources, files, deleted, skipped,
                                       kind=kind, label=label or default_labels[kind],
                                       label_auto=kind in ("baseline", "agent", "auto") and not bool(label),
                                       build_id=build_id, previous=entries[-2] if coalesce else head, now=now)
                if coalesce:
                    entries[-1] = head
                else:
                    entries.append(head)
                index["head_id"] = head["id"]
                if kind == "agent":
                    index["last_agent_ms"] = now
                index["seq"] += 1
            if build_id and not head.get("build_id"):
                head["build_id"] = build_id
                index["seq"] += 1
            if index["seq"] == initial_seq and tracked != initial_tracked:
                index["seq"] += 1
            if index["seq"] != initial_seq:
                self._prune(index)
                self._save(directory, index)
                self._gc(directory, index)
            return head

    def enrich_head_label(self, main_path, note):
        if not note or not note.strip():
            return
        path = Path(main_path).resolve()
        with self._locked(path) as (directory, index):
            head = self._head(index)
            if head and head["kind"] == "agent" and head.get("label_auto"):
                head.update(label=f"Agent：{note.strip()[:60]}", label_auto=False)
                index["seq"] += 1
                self._save(directory, index)

    def status(self, main_path):
        path = Path(main_path).resolve()
        index = self._load(self.doc_dir(path), path)
        head = self._head(index)
        return {"checkpoints_seq": index["seq"], "head_id": index["head_id"],
                "head_tree_sha256": head["tree_sha256"] if head else None,
                "checkpoint_count": len(index["entries"])}

    def _summary(self, index, entry):
        previous = self._entry(index, entry["prev_id"])
        old = previous["files"] if previous else {}
        files = entry["files"]
        return {**{key: value for key, value in entry.items() if key != "files"},
                "file_count": len(files),
                "changed_files": sorted(rel for rel in files.keys() | old.keys() if files.get(rel) != old.get(rel))}

    def list_entries(self, main_path):
        path = Path(main_path).resolve()
        index = self._load(self.doc_dir(path), path)
        sources, _, _ = collect_sources(path, prev_tracked=index["tracked_rels"])
        return {"checkpoints_seq": index["seq"], "head_id": index["head_id"],
                "current_tree_sha256": tree_hash(hashes(sources)),
                "entries": [self._summary(index, entry) for entry in reversed(index["entries"])]}

    def read_flattened_tex(self, main_path, cp_id=None):
        path = Path(main_path).resolve()

        def flatten(rel, depth, ancestors, directory=None, files=None):
            target = validate_rel_path(rel, path.parent)
            rel = target.relative_to(path.parent).as_posix()
            if files is None:
                data = stable_read_bytes(target)
            else:
                if rel not in files:
                    raise FileNotFoundError(rel)
                data = self._read_blob(directory, files[rel])
            text = decode(data)
            if depth == 5:
                return text

            def expand(match):
                if match[1] is None:
                    return match[0]
                child = include_rel(match[1])
                try:
                    canonical = validate_rel_path(child, path.parent).relative_to(path.parent).as_posix()
                except (ValueError, RuntimeError):
                    return match[0]
                if canonical in ancestors or canonical == rel:
                    return match[0]
                try:
                    return "\n" + flatten(canonical, depth + 1, (*ancestors, rel), directory, files) + "\n"
                except FileNotFoundError:
                    return match[0]

            return INCLUDE.sub(expand, text)

        if cp_id is None:
            return flatten(path.name, 0, ())
        with self._locked(path) as (directory, index):
            checkpoint = self._target(index, cp_id)
            return flatten(checkpoint["main_rel"], 0, (), directory, checkpoint["files"])

    def _restore_plan(self, directory, index, path, cp_id):
        checkpoint = self._target(index, cp_id)
        targets = {}
        resolved_blobs = {}
        for rel, sha in checkpoint["files"].items():
            target = validate_rel_path(rel, path.parent).resolve()
            if resolved_blobs.setdefault(target, sha) != sha:
                raise ValueError(f"版本文件指向同一路径，但内容不同 {rel}")
            data = self._read_blob(directory, sha)
            try:
                original = stable_read_bytes(target)
            except FileNotFoundError:
                original = None
            if original != data:
                targets[rel] = (target, data, original)
        sources, deleted, skipped = collect_sources(path, prev_tracked=index["tracked_rels"])
        files = hashes(sources)
        head = self._head(index)
        return checkpoint, targets, tree_hash(files) != head["tree_sha256"], (sources, files, deleted, skipped)

    def preview_restore(self, main_path, cp_id):
        path = Path(main_path).resolve()
        with self._locked(path) as (directory, index):
            checkpoint, targets, dirty, _ = self._restore_plan(directory, index, path, cp_id)
            return {"checkpoint": self._summary(index, checkpoint), "overwrite_files": sorted(targets),
                    "dirty_current": dirty}

    def restore(self, main_path, cp_id):
        path = Path(main_path).resolve()
        with self._locked(path) as (directory, index):
            _, targets, dirty, disk = self._restore_plan(directory, index, path, cp_id)
            if dirty:
                backup = self._new_entry(directory, index, path, *disk, kind="restore_backup",
                                         label="回退前自动备份", label_auto=False, build_id=None,
                                         previous=self._head(index), now=time.time_ns() // 1_000_000)
                index["entries"].append(backup)
                index["seq"] += 1
            index["head_id"] = cp_id
            index["seq"] += 1
            self._prune(index)
            staged, replaced, created_dirs = [], [], []
            try:
                for i, rel in enumerate(sorted(targets)):
                    target, data, original = targets[rel]
                    absent = []
                    parent = target.parent
                    while not parent.exists():
                        absent.append(parent)
                        parent = parent.parent
                    for parent in reversed(absent):
                        parent.mkdir()
                        created_dirs.append(parent)
                    tmp = target.parent / f".latex-studio-restore-{os.getpid()}-{i}.tmp"
                    with tmp.open("xb") as stream:
                        staged.append((tmp, target, original))
                        stream.write(data)
                for tmp, target, original in staged:
                    try:
                        current = stable_read_bytes(target)
                    except FileNotFoundError:
                        current = None
                    if current != original:
                        raise OSError(f"Source changed before restore: {target}")
                for tmp, target, original in staged:
                    retry_file_op(lambda: os.replace(tmp, target))
                    replaced.append((tmp, target, original))
                self._save(directory, index)
            except OSError as exc:
                rollback_errors = {}
                for tmp, target, original in reversed(replaced):
                    try:
                        if original is None:
                            retry_file_op(target.unlink)
                        else:
                            retry_file_op(lambda: tmp.write_bytes(original))
                            retry_file_op(lambda: os.replace(tmp, target))
                    except OSError as error:
                        rollback_errors[tmp] = str(error)
                for tmp, _, _ in staged:
                    if tmp in rollback_errors:
                        continue
                    try:
                        retry_file_op(lambda: tmp.unlink(missing_ok=True))
                    except OSError:
                        pass
                for parent in reversed(created_dirs):
                    try:
                        parent.rmdir()
                    except OSError:
                        pass
                if rollback_errors:
                    raise ValueError(f"回退失败，无法完整恢复原状：{'; '.join(rollback_errors.values())}") from exc
                raise ValueError(f"回退失败（文件被其他程序占用），已完整恢复原状：{exc}") from exc
            self._gc(directory, index)
            return {"restored_id": cp_id, "overwrite_files": sorted(targets), "checkpoints_seq": index["seq"]}

