"""Immutable PDF snapshots and a two-process raster cache."""
import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import cached_property
import hashlib
import json
from pathlib import Path
from queue import Queue
import re
import shutil
import subprocess
import sys
from threading import Lock, RLock
import time
import uuid

from .synctex_engine import SyncIndex, _extract_pdf_lines_fast, pdf_line_metric, region_only_boxes, semantic_pdf_field
from .win_proc import retry_file_op


MUPDF_LOCK = Lock()


def transform_point(matrix, x, y):
    a, b, c, d, e, f = matrix
    return x * a + y * c + e, x * b + y * d + f


def transform_rect(matrix, box):
    x, y, w, h = box
    corners = [transform_point(matrix, px, py) for px in (x, x + w) for py in (y, y + h)]
    xs, ys = zip(*corners)
    return [min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)]


def page_fingerprints(document):
    references = re.compile(rb"(?<![\w.])(\d+)\s+\d+\s+R\b")
    subset = re.compile(rb"/[A-Z]{6}\+")
    memo = {}

    def digest(xref, visiting):
        if xref in visiting:
            return b"cycle"
        if xref not in memo:
            obj = document.xref_object(xref, compressed=True).encode()
            obj = subset.sub(b"/", obj)
            obj = references.sub(lambda match: resolve(match, visiting | {xref}), obj)
            stream = document.xref_stream_raw(xref) if document.xref_is_stream(xref) else None
            hashed = hashlib.sha256(obj)
            if stream:
                hashed.update(stream)
            memo[xref] = hashed.hexdigest().encode()
        return memo[xref]

    def resolve(match, visiting):
        xref = int(match[1])
        if 0 < xref < document.xref_length():
            return digest(xref, visiting)
        return match[0]

    fingerprints = []
    for page in document:
        hashed = hashlib.sha256(repr((tuple(page.rect), tuple(page.cropbox), page.rotation)).encode())
        for key in ("Resources", "Contents", "Group", "UserUnit"):
            source = page.xref
            kind, value = document.xref_get_key(source, key)
            while key == "Resources" and kind == "null":
                parent_kind, parent = document.xref_get_key(source, "Parent")
                if parent_kind != "xref":
                    break
                source = int(parent.split()[0])
                kind, value = document.xref_get_key(source, key)
            hashed.update(references.sub(lambda match: resolve(match, set()), subset.sub(b"/", value.encode())))
        fingerprints.append(hashed.hexdigest())
    return fingerprints


@dataclass(frozen=True)
class Snapshot:
    build_id: str
    path: Path
    tex_path: Path
    pdf: bytes
    page_fps: list
    page_sizes: list
    page_matrices: list
    outline: list
    index: SyncIndex

    def forward(self, file=None, line=None, search_text=None, *, source_overrides=None):
        match = self.index.forward(file, line, search_text, source_overrides=source_overrides)
        page = match["page"]
        if not page or not 1 <= page <= len(self.page_sizes):
            return match
        if search_text and match["rects_bp"] and len(search_text) <= 500:
            import pymupdf as fitz

            with MUPDF_LOCK, fitz.open(stream=self.pdf, filetype="pdf") as document:
                candidates = document[page - 1].search_for(search_text)
            if candidates:
                x, y, _, height = match["rects_bp"][0]
                nearest = min(candidates, key=lambda box: (box.y0 - y)**2 + (box.x0 - x)**2)
                # SyncTeX disambiguates repeated phrases. Keep its rectangles when
                # the nearest occurrence belongs to a different PDF line.
                if max(nearest.y0 - y - height, y - nearest.y1, 0) <= 6:
                    match["rects_bp"] = [[nearest.x0, nearest.y0, nearest.width, nearest.height]]
        rotation, _ = self.page_matrices[page - 1]
        match["rects_bp"] = [transform_rect(rotation, box) for box in match["rects_bp"]]
        return match

    def inverse(self, page, x, y, rect=None, selected_text="", context_before="", context_after="",
                *, source_overrides=None, live_word=None, semantic=False, live_lines=None):
        rotation, derotation = self.page_matrices[page - 1]
        page_x, page_y = x, y
        x, y = transform_point(derotation, x, y)
        raw_rect = transform_rect(derotation, rect) if rect else None
        def lookup(hint, selection_rect=raw_rect):
            return self.index.inverse(
                page, x, y, selection_rect, hint, context_before=context_before, context_after=context_after,
                source_overrides=source_overrides, live_layout=live_word is not None,
            )

        if semantic:
            # A fragment such as a citation year can match the bibliography better than the clicked source.
            result = lookup("" if live_lines is None else live_word or "", None)
            field_x, field_y = page_x, page_y
            metrics = live_lines
            if live_lines is None:
                with MUPDF_LOCK:
                    lines, margins, *_ = _extract_pdf_lines_fast(self.pdf, page, keep_math_glyphs=True)
                metrics = [pdf_line_metric(line, semantic=True) for line in lines + margins]
                field_x, field_y = x, y
            field = semantic_pdf_field(self.index, result, page, field_x, field_y, metrics, source_overrides,
                                       live=live_lines is not None)
            if field and "phrase_span" not in field:
                # Wrapped PDF text sometimes points to a neighbouring source line or a generated .bbl entry.
                refined = lookup(field["selected_text"], None)
                resolved = semantic_pdf_field(self.index, refined, page, field_x, field_y, metrics, source_overrides,
                                              live=live_lines is not None)
                if resolved and "phrase_span" in resolved:
                    result, field = refined, resolved
            if field:
                if live_lines is None:
                    field["rects_bp"] = [transform_rect(rotation, box) for box in field["rects_bp"]]
                result.update(field)
                return result
        result = lookup(selected_text or (self.word_at(page, x, y) if live_word is None else live_word))
        result["selected_text"] = selected_text
        return result

    def word_at(self, page_number, x, y):
        import pymupdf as fitz

        with MUPDF_LOCK, fitz.open(stream=self.pdf, filetype="pdf") as document:
            words = document[page_number - 1].get_text("words")
        index = next((i for i, word in enumerate(words) if word[0] <= x <= word[2] and word[1] <= y <= word[3]), None)
        if index is None:
            return ""
        line = words[index][5:7]
        nearby = words[max(0, index - 1):index + 2]
        return " ".join(word[4] for word in nearby if word[5:7] == line)

    def text_layer(self):
        return self._text_layer

    @cached_property
    def _text_layer(self):
        import pymupdf as fitz

        regions = region_only_boxes(self.index)
        with MUPDF_LOCK, fitz.open(stream=self.pdf, filetype="pdf") as document:
            layers = []
            for page in document:
                words = []
                for x0, y0, x1, y1, word, *_ in page.get_text("words"):
                    y = (y0 + y1) / 2
                    region = any(bx - 3 <= x1 and bx + bw + 3 >= x0 and by - 2 <= y <= by + bh + 2
                                 for bx, by, bw, bh in regions[page.number + 1])
                    box = fitz.Rect(x0, y0, x1, y1) * page.rotation_matrix
                    words.append([*(round(value, 2) for value in box), word, *([True] if region else [])])
                layers.append(words)
            return layers


class Worker:
    def __init__(self):
        self.process = None
        self.loaded = OrderedDict()

    def request(self, snapshot, page, width, clip, png):
        if self.process is None or self.process.poll() is not None:
            self.close()
            self.process = subprocess.Popen(
                [sys.executable, "-u", str(Path(__file__).with_name("render_worker.py"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, shell=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        key = snapshot.build_id
        message = {"build_id": key, "page": page, "width": width, "clip": clip, "png": png}
        if key not in self.loaded:
            snap_path = Path(snapshot.path) if getattr(snapshot, "path", None) else None
            if snap_path is not None and snap_path.is_file():
                message["pdf_path"] = str(snap_path)
            else:
                message["pdf"] = base64.b64encode(snapshot.pdf).decode("ascii")
        try:
            self.process.stdin.write(json.dumps(message).encode() + b"\n")
            self.process.stdin.flush()
            reply = json.loads(self.process.stdout.readline())
        except (OSError, ValueError) as exc:
            self.close()
            raise RuntimeError("Raster worker exited unexpectedly") from exc
        self.loaded[key] = None
        self.loaded.move_to_end(key)
        if len(self.loaded) > 4:
            self.loaded.popitem(last=False)
        if "error" in reply:
            raise ValueError(reply["error"])
        return reply

    def close(self):
        if self.process is not None:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process.stdout.close()
            self.process = None
        self.loaded.clear()


class Renderer:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "snapshots"
        self.lock = RLock()
        self.snapshots = OrderedDict()
        self.cache = OrderedDict()
        self.workers = [Worker(), Worker()]
        self.available = Queue()
        for worker in self.workers:
            self.available.put(worker)
        self.prefetch = ThreadPoolExecutor(max_workers=2)

    def _build_snapshot(self, key, backup_pdf, sync, tex_path, source_root=None):
        import pymupdf as fitz

        pdf = retry_file_op(Path(backup_pdf).read_bytes)
        with MUPDF_LOCK, fitz.open(stream=pdf, filetype="pdf") as document:
            fps = page_fingerprints(document)
            sizes = [[page.rect.width, page.rect.height] for page in document]
            matrices = [(tuple(page.rotation_matrix), tuple(page.derotation_matrix)) for page in document]
            outline = document.get_toc()
        return Snapshot(
            key,
            Path(backup_pdf),
            Path(tex_path),
            pdf,
            fps,
            sizes,
            matrices,
            outline,
            SyncIndex(tex_path, sync, source_root),
        )

    def snapshot(self, pdf_path, sync_path, tex_path, source_root=None):
        pdf = retry_file_op(Path(pdf_path).read_bytes)
        key = uuid.uuid4().hex
        directory = self.root / key
        directory.mkdir(parents=True, exist_ok=True)
        backup_pdf = directory / "doc.pdf"
        sync = directory / "doc.synctex.gz"
        aux = directory / "doc.aux"
        meta = directory / "meta.json"
        resolved_tex = Path(tex_path).resolve()
        resolved_root = Path(source_root).resolve() if source_root else resolved_tex.parent
        try:
            retry_file_op(lambda: backup_pdf.write_bytes(pdf))
            if Path(sync_path).is_file():
                retry_file_op(lambda: shutil.copyfile(sync_path, sync))
            aux_src = Path(pdf_path).with_suffix(".aux")
            if aux_src.is_file():
                try:
                    retry_file_op(lambda: shutil.copyfile(aux_src, aux))
                except OSError:
                    pass
            for included_aux in aux_src.parent.rglob("*.aux"):
                if included_aux == aux_src or not included_aux.is_file():
                    continue
                dest = directory / "aux" / included_aux.relative_to(aux_src.parent)
                try:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    retry_file_op(lambda: shutil.copyfile(included_aux, dest))
                except OSError:
                    pass
            meta_bytes = json.dumps(
                {"tex_path": str(resolved_tex), "source_root": str(resolved_root)},
                ensure_ascii=False,
            ).encode("utf-8")
            retry_file_op(lambda: meta.write_bytes(meta_bytes))
            snapshot = self._build_snapshot(key, backup_pdf, sync, resolved_tex, resolved_root)
        except BaseException:
            retry_file_op(lambda: shutil.rmtree(directory, ignore_errors=True))
            raise
        with self.lock:
            self.snapshots[key] = snapshot
            self.snapshots.move_to_end(key)
            existing = sorted(
                (path for path in self.root.iterdir() if path.is_dir() and re.fullmatch(r"[0-9a-f]{32}", path.name)),
                key=lambda path: path.stat().st_mtime_ns, reverse=True,
            )
            keep = set(list(self.snapshots)[-16:])
            keep.update([path.name for path in existing if path.name not in keep][:max(0, 16 - len(keep))])
            for path in existing:
                if path.name not in keep:
                    self.snapshots.pop(path.name, None)
                    retry_file_op(lambda: shutil.rmtree(path, ignore_errors=True))
            while len(self.snapshots) > 4:
                self.snapshots.popitem(last=False)
        return snapshot

    @staticmethod
    def _infer_tex_from_synctex(sync_file):
        import gzip

        if not sync_file.is_file():
            return None
        try:
            with gzip.open(sync_file, "rt", encoding="utf-8", errors="replace") as stream:
                for raw in stream:
                    if raw.startswith("Content:"):
                        break
                    if raw.startswith("Input:"):
                        parts = raw.rstrip().split(":", 2)
                        if len(parts) == 3 and parts[2].lower().endswith(".tex"):
                            candidate = Path(parts[2])
                            if candidate.is_file():
                                return candidate.resolve()
        except OSError:
            return None
        return None

    def get(self, build_id):
        if not isinstance(build_id, str) or not re.fullmatch(r"[0-9a-f]{32}", build_id):
            raise ValueError("Build snapshot is unavailable. Compile the document again.")
        with self.lock:
            snapshot = self.snapshots.get(build_id)
            if snapshot is not None:
                self.snapshots.move_to_end(build_id)
                return snapshot
        directory = self.root / build_id
        backup_pdf = directory / "doc.pdf"
        sync = directory / "doc.synctex.gz"
        meta = directory / "meta.json"
        if backup_pdf.is_file():
            tex_path = None
            source_root = None
            if meta.is_file():
                try:
                    info = json.loads(retry_file_op(meta.read_bytes).decode("utf-8"))
                    tex_path = Path(info["tex_path"])
                    source_root = Path(info.get("source_root") or tex_path.parent)
                except (OSError, ValueError, KeyError):
                    tex_path = None
            if tex_path is None:
                tex_path = self._infer_tex_from_synctex(sync) or (directory / "document.tex")
                source_root = tex_path.parent
            snapshot = self._build_snapshot(build_id, backup_pdf, sync, tex_path, source_root)
            with self.lock:
                self.snapshots[build_id] = snapshot
                self.snapshots.move_to_end(build_id)
            return snapshot
        raise ValueError("Build snapshot is unavailable. Compile the document again.")

    def warm(self, snapshot):
        for page in range(1, min(2, len(snapshot.page_fps)) + 1):
            self.prefetch.submit(self.render, snapshot, page, 1200)

    def render(self, snapshot, page, width, clip=None, view_epoch=None, *, png=False):
        if not 1 <= page <= len(snapshot.page_fps):
            raise ValueError("Page is outside the snapshot")
        started = time.perf_counter()
        page_width, page_height = snapshot.page_sizes[page - 1]
        if clip:
            x, y, w, h = clip
            x0, y0 = max(0, x), max(0, y)
            w, h = min(x + w, page_width) - x0, min(y + h, page_height) - y0
            if w <= 0 or h <= 0:
                raise ValueError("Clip does not intersect the page")
            aspect = h / w
        else:
            aspect = page_height / page_width
            if not png:
                width = min((900, 1200, 1600, 2200, 3000), key=lambda candidate: abs(width - candidate))
        if width > 6000 or width * width * aspect > 36_000_000:
            raise ValueError("Requested raster exceeds the pixel limit")
        fingerprint = snapshot.page_fps[page - 1]
        key = (fingerprint, width, tuple(clip) if clip else None, png)
        with self.lock:
            reply = self.cache.get(key)
            if reply is not None:
                self.cache.move_to_end(key)
        hit = reply is not None
        if not hit:
            worker = self.available.get()
            try:
                reply = worker.request(snapshot, page, width, clip, png)
            finally:
                self.available.put(worker)
            if not png:
                with self.lock:
                    self.cache[key] = reply
                    self.cache.move_to_end(key)
                    while len(self.cache) > 32:
                        self.cache.popitem(last=False)
        result = {"build_id": snapshot.build_id, "page": page, "page_fp": fingerprint,
                  "width_px": reply["width_px"], "height_px": reply["height_px"],
                  "page_width_bp": page_width, "page_height_bp": page_height, "clip_bp": clip, "cache_hit": hit,
                  "render_ms": round((time.perf_counter() - started) * 1000, 2), "view_epoch": view_epoch}
        if png:
            result["png"] = base64.b64decode(reply["data"])
        else:
            result["data_uri"] = "data:image/webp;base64," + reply["data"]
        return result

    def close(self):
        self.prefetch.shutdown(wait=True, cancel_futures=True)
        for worker in self.workers:
            worker.close()
