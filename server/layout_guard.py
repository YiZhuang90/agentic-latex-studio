"""Bounded, advisory checks on normal PDF snapshots."""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from difflib import SequenceMatcher
import hashlib
import os
from pathlib import Path
import re
import time

import pymupdf as fitz

from .renderer import MUPDF_LOCK, transform_rect


FLOATS = {"figure", "figure*", "table", "table*", "tabular", "tabular*"}
DISPLAY = {name + star for name in ("equation", "align", "gather", "multline", "eqnarray")
           for star in ("", "*")} | {"subequations", r"\["}
TOKENS = re.compile(r"\\(begin|end)\s*\{([\w*]+)\}|\\[\[\]]|\\includegraphics\*?\b")
RULER = re.compile(r"Focus on Fluids articles must not exceed this page length|\bRapids\b", re.I)


def strip_comments(text):
    return re.sub(r"\\[^\n]|%[^\n]*", lambda m: m[0] if m[0][0] == "\\" else "", text)


def constructs(text):
    """Yield (kind, start offset, end offset) in comment-stripped TeX."""
    opened = defaultdict(list)
    found = []
    for match in TOKENS.finditer(text):
        token = match[0]
        if token.startswith(r"\includegraphics"):
            found.append(("includegraphics", match.start(), match.end()))
            continue
        kind = match[2] or r"\["
        if match[1] == "begin" or token == r"\[":
            opened[kind].append(match.start())
        elif opened[kind]:
            start = opened[kind].pop()
            if kind in FLOATS | DISPLAY:
                found.append((kind, start, match.end()))
    return sorted(found, key=lambda item: item[1])


def line_ranges(text):
    newlines = [m.start() for m in re.finditer("\n", text)]
    return [(kind, bisect_left(newlines, start) + 1, bisect_left(newlines, end) + 1)
            for kind, start, end in constructs(text)]


def projections(snapshot, file, start, end, deadline=float("inf"), *, include_boxes=False):
    """Project a source range via the in-memory forward SyncTeX index."""
    if time.perf_counter() >= deadline:
        return {}
    index = getattr(snapshot, "index", None)
    if index is not None:
        key = os.path.normcase(os.path.normpath(str(file)))
        lines = index.by_source_line.get(key, {})
        by_row = defaultdict(list)
        for line in range(start, end + 1):
            if time.perf_counter() >= deadline:
                break
            for page, _, _, box, kind in lines.get(line, ()):
                if time.perf_counter() >= deadline:
                    break
                if kind != "[":
                    by_row[page, line].append((box, kind))
        result = defaultdict(list)
        for (page, _), entries in by_row.items():
            if time.perf_counter() >= deadline:
                break
            matrix = snapshot.page_matrices[page - 1][0]
            boxes = ([box for box, kind in entries if kind != "("] if not include_boxes else []) or [
                box for box, _ in entries]
            result[page].extend(transform_rect(matrix, box) for box in boxes)
        return result
    forward = getattr(snapshot, "forward", None) or getattr(getattr(snapshot, "sync", None), "forward", None)
    if forward:
        result = defaultdict(list)
        for line in range(start, end + 1):
            if time.perf_counter() >= deadline:
                break
            hit = forward(str(file), line)
            if hit.get("page") and hit.get("rects_bp"):
                result[hit["page"]].extend(hit["rects_bp"])
        return result
    return {}


def xyxy(box):
    x, y, w, h = box
    return fitz.Rect(x, y, x + w, y + h)


def union(boxes):
    rect = fitz.Rect()
    for box in boxes:
        rect |= xyxy(box)
    return rect


def crop(rect, bounds, pad_y=8):
    clipped = fitz.Rect(rect.x0 - 8, rect.y0 - pad_y, rect.x1 + 8, rect.y1 + pad_y) & bounds
    return [round(v, 2) for v in (clipped.x0, clipped.y0, clipped.width, clipped.height)]


def widest_line(lines, boxes, deadline):
    intervals = []
    for top, bottom in sorted((box[1] - 2, box[1] + box[3] + 2) for box in boxes):
        if intervals and top <= intervals[-1][1]:
            intervals[-1][1] = max(bottom, intervals[-1][1])
        else:
            intervals.append([top, bottom])
    tops = [top for top, _ in intervals]
    widest = None
    for line in lines:
        if time.perf_counter() >= deadline:
            break
        index = bisect_right(tops, line.y1) - 1
        if index >= 0 and line.y0 <= intervals[index][1] and (widest is None or line.x1 > widest.x1):
            widest = line
    return widest if widest is not None else union(boxes)


def fingerprint(*parts):
    return hashlib.sha256(repr(parts).encode()).hexdigest()[:24]


def rendered_lines(page, *, deadline=float("inf")):
    for block in page.get_text("dict", flags=0)["blocks"]:
        if time.perf_counter() >= deadline:
            return
        for line in block.get("lines", ()):
            if time.perf_counter() >= deadline:
                return
            yield [(fitz.Rect(span["bbox"]) * page.rotation_matrix, span["text"]) for span in line["spans"]]


@contextmanager
def open_pdf_until(snapshot, deadline):
    if not MUPDF_LOCK.acquire(timeout=max(0, deadline - time.perf_counter())):
        yield None
        return
    try:
        with fitz.open(stream=snapshot.pdf, filetype="pdf") as document:
            yield document
    finally:
        MUPDF_LOCK.release()


def touched_targets(snapshot, sources, old_sources, deadline):
    targets = []
    for file, source in sources.items():
        if time.perf_counter() >= deadline:
            break
        old = old_sources.get(file)
        if old is None or old == source:
            continue
        before, after = strip_comments(old).splitlines(), strip_comments(source)
        ranges = line_ranges(after)
        # Common prefix/suffix trimming keeps a one-line edit cheap even in long manuscripts.
        new = after.splitlines()
        prefix = 0
        while prefix < min(len(before), len(new)) and before[prefix] == new[prefix]:
            prefix += 1
        suffix = 0
        while suffix < min(len(before), len(new)) - prefix and before[-1 - suffix] == new[-1 - suffix]:
            suffix += 1
        old_slice = before[prefix:len(before) - suffix]
        new_slice = new[prefix:len(new) - suffix]
        edits = (SequenceMatcher(None, old_slice, new_slice).get_opcodes()
                 if len(old_slice) * len(new_slice) <= 20_000 else
                 [("replace", 0, len(old_slice), 0, len(new_slice))])
        for op, _, _, lo, hi in edits:
            if op == "equal":
                continue
            lo, hi = lo + prefix + 1, hi + prefix
            for _, start, end in ranges:
                if end < lo or start > max(lo, hi):
                    continue
                for page, boxes in projections(snapshot, file, max(start, lo), min(end, max(lo, hi)), deadline).items():
                    bounds = fitz.Rect(0, 0, *snapshot.page_sizes[page - 1])
                    target = {"page": page, "crop_box_bp": crop(union(boxes), bounds),
                              "reason": "本次修改涉及公式/图表环境，建议抽检视觉排版"}
                    if target not in targets:
                        targets.append(target)
                    if len(targets) == 3:
                        return targets
    return targets


def analyze_layout(snapshot, diagnostics=None, *, mode="normal", dirty_pages=None,
                   page_limit=None, tex_sources=None, old_tex=None, new_tex=None,
                   origin=None, full=False):
    result = {"layout_alerts": [], "inspect_targets": [], "scanned_pages": [], "truncated": False}
    if mode != "normal" or snapshot is None:
        return result
    deadline = time.perf_counter() + 0.045
    alerts = result["layout_alerts"]
    sources = tex_sources or {}
    if new_tex is not None:
        sources = {**sources, str(snapshot.tex_path): new_tex}
    if isinstance(old_tex, str):
        old_tex = {str(snapshot.tex_path): old_tex}
    masks = defaultdict(list)
    grounded = defaultdict(list)
    for file, source in sources.items():
        if time.perf_counter() >= deadline:
            break
        for kind, start, end in line_ranges(strip_comments(source)):
            if time.perf_counter() >= deadline:
                break
            if kind in FLOATS:
                for page, boxes in projections(snapshot, file, start, end, deadline, include_boxes=True).items():
                    masks[page].append(union(boxes))
    for item in (diagnostics or {}).get("overfull_boxes", ()):
        if time.perf_counter() >= deadline:
            break
        file, start, excess = item.get("file"), item.get("line"), item["excess_pt"]
        if excess <= 2.0 or not file or not start:
            continue
        path = Path(file)
        root = Path(snapshot.tex_path).parent
        path = path if path.is_absolute() else root / path
        source = sources.get(str(path), "").splitlines()
        snippet = source[start - 1].strip() if start <= len(source) else str(start)
        rel_file = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        fp = fingerprint("overfull", rel_file, round(excess, 0), fingerprint(snippet))
        for page, boxes in projections(snapshot, path, start, item.get("line_end") or start, deadline).items():
            grounded[page].append((boxes, excess, fp))
    with open_pdf_until(snapshot, deadline) as pdf:
        if pdf is None:
            result["truncated"] = True
            return result
        count = len(pdf)
        pages = set(range(1, count + 1)) if full or (dirty_pages is None and count <= 12) else set(dirty_pages or ())
        limit_exceeded = page_limit is not None and 0 < page_limit < count
        if limit_exceeded:
            following = pdf[page_limit].rect
            limit_alert = dict(kind="page_limit", severity="warning", page=page_limit + 1,
                               crop_box_bp=[0, 0, following.width, min(80, following.height)],
                               excess_bp=count - page_limit, fingerprint=fingerprint("page_limit", page_limit),
                               message=f"当前共 {count} 页，超过设定的 {page_limit} 页上限")
            alerts.append(limit_alert)
        special = ({page_limit} if limit_exceeded else set()) | ({count} if count >= 3 else set())
        body = {}
        for number in sorted(pages | special | grounded.keys()):
            if time.perf_counter() >= deadline:
                break
            if not 1 <= number <= count:
                continue
            page = pdf[number - 1]
            bounds = page.rect
            lines = list(rendered_lines(page, deadline=deadline))
            if time.perf_counter() >= deadline:
                break
            normal = []
            all_lines = []
            content = []
            for spans in lines:
                if time.perf_counter() >= deadline:
                    break
                entire = fitz.Rect()
                line = fitz.Rect()
                words = []
                for rect, value in spans:
                    entire |= rect
                    if (rect.y0 < 42 or rect.y1 > bounds.height - 42 or
                            (rect.x1 < bounds.width * 0.18 and value.strip().isdigit())):
                        continue
                    content.append(value)
                    if any(mask.contains(rect.tl + (rect.br - rect.tl) * 0.5) for mask in masks[number]):
                        continue
                    line |= rect
                    words.append(value)
                value = "".join(words)
                ruler = (number in {4, 10, page_limit} and RULER.search(" ".join(v for _, v in spans)))
                if value.strip() and not ruler:
                    normal.append((line, value))
                if spans:
                    all_lines.append(entire)
                if limit_exceeded and number == page_limit and ruler:
                    limit_alert.update(page=number, crop_box_bp=crop(entire, bounds))
            if time.perf_counter() >= deadline:
                break
            if number in pages:
                body[number] = (bounds, normal)
            if number == count and count >= 3:
                if (sum(not c.isdigit() and not c.isspace() for value in content for c in value) < 60
                        and not re.search(r"\b(?:appendix|appendices|bibliography|references)\b",
                                          " ".join(v for spans in lines for _, v in spans), re.I)
                        and not page.get_image_info() and time.perf_counter() < deadline and not page.get_drawings()):
                    alerts.append(dict(kind="trailing_sparse_page", severity="info", page=number,
                                       crop_box_bp=crop(bounds, bounds),
                                       fingerprint=fingerprint("trailing_sparse_page"),
                                       message=f"第 {number} 页正文较少，建议确认是否需要保留"))
            for boxes, excess, fp in grounded[number]:
                if time.perf_counter() >= deadline:
                    break
                # Use vertical overlap: an overflowing line can extend past the SyncTeX box.
                line = widest_line(all_lines, boxes, deadline)
                alerts.append(dict(kind="overfull_box", severity="warning", page=number,
                                   crop_box_bp=crop(line, bounds, 18), excess_pt=excess, fingerprint=fp,
                                   message=f"第 {number} 页存在编译器报告的排版溢出（+{excess:g} pt）"))
        document_bins = Counter()
        for _, rows in body.values():
            document_bins.update(round(rect.x1 / 2) * 2 for rect, _ in rows)
        for number, (bounds, rows) in body.items():
            if time.perf_counter() >= deadline:
                break
            bins = Counter(round(rect.x1 / 2) * 2 for rect, _ in rows) if len(rows) >= 6 else document_bins
            if bins.total() >= 6:
                body_x1 = max(bins, key=lambda x: (bins[x], x))
                for rect, value in rows:
                    if time.perf_counter() >= deadline:
                        break
                    if rect.x1 > body_x1 + 6 or rect.x1 > bounds.width - 14:
                        excess = round(rect.x1 - body_x1, 1)
                        alerts.append(dict(kind="margin_protrusion", severity="warning", page=number,
                                           crop_box_bp=crop(rect, bounds), excess_bp=excess,
                                           fingerprint=fingerprint("margin", value.strip()),
                                           message=f"第 {number} 页存在超出右版心的排版行（约 +{excess} bp）"))
            if time.perf_counter() < deadline:
                result["scanned_pages"].append(number)
    if origin == "agent" and old_tex:
        result["inspect_targets"] = touched_targets(snapshot, sources, old_tex, deadline)
    result["truncated"] = time.perf_counter() >= deadline
    return result


def alert_delta(alerts, previous):
    values = {}
    introduced = {}
    unchanged = set()
    for alert in alerts:
        fp = alert["fingerprint"]
        excess = alert.get("excess_pt", alert.get("excess_bp", 0))
        values[fp] = max(values.get(fp, excess), excess)
        if fp not in previous or excess - previous[fp] >= 1.0:
            introduced[fp] = alert
        else:
            unchanged.add(fp)
    return values, list(introduced.values()), len(unchanged - introduced.keys())
