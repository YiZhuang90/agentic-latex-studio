"""Atomic annotation persistence with SyncTeX reprojection."""
import hashlib
import json
import os
from pathlib import Path
from threading import RLock
import uuid

from .win_proc import retry_file_op


class Annotations:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "annotations"
        self.lock = RLock()

    def path(self, tex_path):
        return self.root / (hashlib.sha256(os.path.normcase(str(tex_path)).encode()).hexdigest() + ".json")

    def apply(self, action, tex_path, annotation=None, annotation_id=None):
        file = self.path(tex_path)
        with self.lock:
            try:
                entries = json.loads(retry_file_op(lambda: file.read_text(encoding="utf-8")))
            except FileNotFoundError:
                entries = []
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
            self.root.mkdir(parents=True, exist_ok=True)
            temporary = file.with_suffix(".tmp")
            retry_file_op(lambda: temporary.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8"))
            retry_file_op(lambda: temporary.replace(file))
            return entries

    def project(self, entries, snapshot):
        output = []
        for entry in entries:
            file = entry.get("tex_file") or entry.get("file")
            line = entry.get("line") or entry.get("line_start")
            search = entry.get("search_text") or entry.get("selected_text")
            pinned = entry.get("semantic_kind") or entry.get("crop_box_bp")
            if not snapshot or (pinned and entry.get("rects_bp") and entry.get("build_id") == snapshot.build_id):
                output.append(entry)
                continue
            try:
                focus = snapshot.forward(file, line, search)
            except (OSError, TypeError, ValueError):
                focus = {"page": None, "rects_bp": [], "resolved_line_range": None}
            output.append({**entry, **focus, "build_id": snapshot.build_id})
        return output
