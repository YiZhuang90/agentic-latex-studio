"""Atomic annotation persistence with SyncTeX reprojection."""
import hashlib
import json
import os
from pathlib import Path
from threading import RLock
import uuid

from .renderer import MUPDF_LOCK, page_fingerprints, transform_rect
from .win_proc import retry_file_op


_MARKUP_TYPES = {"Highlight", "StrikeOut", "Underline", "Squiggly"}
_IMPORT_TYPES = _MARKUP_TYPES | {"Text", "FreeText", "Square"}


def _xywh(rect):
    return [rect.x0, rect.y0, rect.width, rect.height]


def _read_pdf_annotations(pdf_path):
    import pymupdf as fitz

    with MUPDF_LOCK, fitz.open(pdf_path) as document:
        if not document.is_pdf or document.needs_pass:
            raise ValueError("请选择可以直接打开的 PDF 文件")
        fingerprints = page_fingerprints(document)
        for page in document:
            for annot in page.annots():
                subtype = annot.type[1]
                if subtype not in _IMPORT_TYPES:
                    continue
                rect = annot.rect
                rectangles = []
                selected_text = ""
                if subtype in _MARKUP_TYPES:
                    vertices = annot.vertices or []
                    for i in range(0, len(vertices) - 3, 4):
                        xs, ys = zip(*vertices[i:i + 4])
                        quad_rect = fitz.Rect(min(xs), min(ys), max(xs), max(ys))
                        if quad_rect.is_valid and not quad_rect.is_empty:
                            rectangles.append(quad_rect)
                    selected_text = "\n".join(filter(None, (
                        page.get_textbox(box + (-0.5, -0.5, 0.5, 0.5)).strip() for box in rectangles or [rect]
                    )))
                info = annot.info
                author = info.get("title") or ""
                comment = info.get("content") or (annot.get_text().strip() if subtype == "FreeText" else "")
                boxes = [_xywh(box) for box in rectangles or [rect]]
                key = (page.number + 1, subtype, author, comment,
                       [[round(value, 2) for value in box] for box in boxes])
                yield ({
                    "pdf_import_id": hashlib.sha256(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest(),
                    "pdf_subtype": subtype, "pdf_page": page.number + 1, "author": author, "comment": comment,
                    "rect_bp": list(rect), "rects_bp": boxes, "selected_text": selected_text, "status": "open",
                }, fingerprints[page.number])


class Annotations:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "annotations"
        self.lock = RLock()

    def path(self, tex_path):
        return self.root / (hashlib.sha256(os.path.normcase(str(tex_path)).encode()).hexdigest() + ".json")

    def _load(self, file):
        try:
            return json.loads(retry_file_op(lambda: file.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return []

    def _save(self, file, entries):
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = file.with_suffix(".tmp")
        retry_file_op(lambda: temporary.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8"))
        retry_file_op(lambda: temporary.replace(file))

    def apply(self, action, tex_path, annotation=None, annotation_id=None):
        file = self.path(tex_path)
        with self.lock:
            entries = self._load(file)
            if action == "list":
                return entries
            if action == "add":
                if not annotation:
                    raise ValueError("An annotation is required")
                entries.append({**annotation, "id": uuid.uuid4().hex})
            else:
                index = next((i for i, entry in enumerate(entries) if entry["id"] == annotation_id), None)
                if index is None:
                    raise ValueError("Annotation does not exist")
                if action == "delete":
                    del entries[index]
                else:
                    entries[index].update({**(annotation or {}), "id": annotation_id})
            self._save(file, entries)
            return entries

    def import_pdf(self, tex_path, pdf_path, snapshot, *, source_overrides=None):
        # Read all PDF geometry before inverse SyncTeX can acquire the MuPDF lock.
        incoming = list(_read_pdf_annotations(pdf_path))
        file = self.path(tex_path)
        with self.lock:
            entries = self._load(file)
            seen = {entry.get("pdf_import_id") for entry in entries}
            imported = 0
            for entry, fingerprint in incoming:
                key = entry["pdf_import_id"]
                if key in seen:
                    continue
                page = entry["pdf_page"]
                matching_page = page <= len(snapshot.page_fps) and snapshot.page_fps[page - 1] == fingerprint
                if not matching_page and snapshot.page_fps.count(fingerprint) == 1:
                    page = snapshot.page_fps.index(fingerprint) + 1
                    matching_page = True
                if page > len(snapshot.page_sizes):
                    continue
                rotation, _ = snapshot.page_matrices[page - 1]
                x0, y0, x1, y1 = entry["rect_bp"]
                x, y, w, h = transform_rect(rotation, [x0, y0, x1 - x0, y1 - y0])
                boxes = [transform_rect(rotation, box) for box in entry["rects_bp"]]
                anchor = snapshot.inverse(page, x + w / 2, y + h / 2,
                                          rect=(x, y, w, h) if matching_page else None,
                                          selected_text=entry["selected_text"], source_overrides=source_overrides)
                if not anchor.get("file") or not anchor.get("line_start"):
                    continue
                entries.append({**entry, "id": uuid.uuid4().hex, "page": page, "rects_bp": boxes,
                                "build_id": snapshot.build_id if matching_page else None,
                                "file": anchor["file"], "line_start": anchor["line_start"],
                                "line_end": anchor["line_end"], "tex_snippet": anchor["tex_snippet"]})
                seen.add(key)
                imported += 1
            if imported:
                self._save(file, entries)
        return {"imported_count": imported, "skipped_count": len(incoming) - imported,
                "annotations": self.project(entries, snapshot)}

    def project(self, entries, snapshot):
        output = []
        for entry in entries:
            file = entry.get("tex_file") or entry.get("file")
            line = entry.get("line") or entry.get("line_start")
            search = entry.get("search_text") or entry.get("selected_text")
            has_geometry = entry.get("rects_bp") or entry.get("crop_box_bp")
            build = entry.get("build_id")
            if not snapshot or (has_geometry and build == snapshot.build_id):
                output.append(entry)
                continue
            if not build and has_geometry and entry.get("page") and not entry.get("pdf_import_id"):
                output.append({**entry, "build_id": snapshot.build_id})
                continue
            try:
                focus = snapshot.forward(file, line, search)
            except (OSError, TypeError, ValueError):
                focus = {"page": None, "rects_bp": [], "resolved_line_range": None}
            if has_geometry and (not focus.get("page") or not focus.get("rects_bp")):
                output.append(entry)
                continue
            projected = {**entry, **focus, "build_id": snapshot.build_id}
            if entry.get("crop_box_bp") and focus.get("rects_bp"):
                # On reflow, fit the frame to the relocated source instead of reusing old page coordinates.
                xs, ys, widths, heights = zip(*focus["rects_bp"])
                left, top = min(xs), min(ys)
                projected["crop_box_bp"] = [left, top, max(x + w for x, w in zip(xs, widths)) - left,
                                            max(y + h for y, h in zip(ys, heights)) - top]
            output.append(projected)
        return output
