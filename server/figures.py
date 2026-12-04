"""PDF figure bounding-box detection (raster + vector Form XObjects) and LaTeX figure resize/replace."""
import os
from pathlib import Path
import re
import tempfile

from .synctex_engine import _strip_tex_comment, _without_comments, decode_source, is_content_source
from .win_proc import retry_file_op


_VERBATIM_ENVS = {"verbatim", "verbatim*", "lstlisting", "minted", "comment"}
_SUBFIG_ENVS = {"minipage", "subfigure", "subtable"}
_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")
_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
_INCLUDEGRAPHICS_RE = re.compile(
    r"(?P<cmd>\\includegraphics\*?)\s*(?:\[(?P<opts>[^\]]*)\])?\s*\{(?P<path>[^{}]+)\}"
)
_WIDTH_OPT_RE = re.compile(
    r"(?:^|,)\s*width\s*=\s*(?:(?P<val>[0-9]*\.?[0-9]+)\s*)?(?P<unit>\\(?:textwidth|linewidth|columnwidth))\b"
)
_SCALE_OPT_RE = re.compile(r"(?:^|,)\s*scale\s*=\s*(?P<val>[0-9]*\.?[0-9]+)\b")
_PDF_TOKEN_RE = re.compile(
    r"/[^\s\[\]()<>/{}%]+|[+-]?(?:\d+\.?\d*|\.\d+)|[A-Za-z*'\"]+"
)


def _collect_reachable_tex(main_tex_path: Path, project_root: Path) -> list[Path]:
    root = project_root.resolve()
    ordered: list[Path] = []
    seen: set[str] = set()

    def visit(path: Path):
        try:
            resolved = path.resolve()
        except OSError:
            return
        key = os.path.normcase(str(resolved))
        if key in seen or not resolved.is_file() or not resolved.is_relative_to(root):
            return
        seen.add(key)
        ordered.append(resolved)
        try:
            text, _ = decode_source(retry_file_op(resolved.read_bytes))
        except OSError:
            return
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _INPUT_RE.finditer(clean):
                target = m.group(1).strip().strip('"').strip("'")
                if not target:
                    continue
                for base in (resolved.parent, root):
                    cand = base / target
                    if cand.suffix == "":
                        cand = cand.with_suffix(".tex")
                    if cand.is_file():
                        visit(cand)
                        break

    visit(main_tex_path)
    return ordered


def _parse_width_options(options_raw: str, *, in_subfig: bool) -> tuple[float | None, str]:
    default_unit = r"\linewidth" if in_subfig else r"\textwidth"
    if not options_raw:
        return None, default_unit
    wm = _WIDTH_OPT_RE.search(options_raw)
    if wm:
        val_str = wm.group("val")
        val = float(val_str) if val_str else 1.0
        return round(val, 4), wm.group("unit")
    sm = _SCALE_OPT_RE.search(options_raw)
    if sm:
        return round(float(sm.group("val")), 4), "scale"
    return None, default_unit


def scan_includegraphics(tex_path: Path, project_root: Path | None = None) -> list[dict]:
    """Scan \\includegraphics[...]{...} across tex_path and reachable \\input files."""
    main_path = Path(tex_path).resolve()
    root = Path(project_root).resolve() if project_root else main_path.parent
    figures: list[dict] = []
    counter = 0

    for cur_tex in _collect_reachable_tex(main_path, root):
        try:
            text, _ = decode_source(retry_file_op(cur_tex.read_bytes))
        except OSError:
            continue
        verbatim_stack: list[str] = []
        subfig_stack: list[str] = []
        for line_no, raw_line in enumerate(text.splitlines(), 1):
            clean = _strip_tex_comment(raw_line)
            if verbatim_stack:
                for em in _ENV_END_RE.finditer(clean):
                    if em.group(1) == verbatim_stack[-1]:
                        verbatim_stack.pop()
                continue
            for bm in _ENV_BEGIN_RE.finditer(clean):
                env = bm.group(1)
                if env in _VERBATIM_ENVS:
                    verbatim_stack.append(env)
                elif env in _SUBFIG_ENVS:
                    subfig_stack.append(env)
            if verbatim_stack:
                continue

            for m in _INCLUDEGRAPHICS_RE.finditer(clean):
                counter += 1
                opts = (m.group("opts") or "").strip()
                fig_path = m.group("path").strip()
                in_sub = bool(subfig_stack)
                width_val, width_unit = _parse_width_options(opts, in_subfig=in_sub)
                figures.append({
                    "id": f"fig_{line_no}_{counter}",
                    "file": str(cur_tex),
                    "line": line_no,
                    "path": fig_path,
                    "options_raw": opts,
                    "width_value": width_val,
                    "width_unit": width_unit,
                    "in_subfig": in_sub,
                })

            for em in _ENV_END_RE.finditer(clean):
                env = em.group(1)
                for p in range(len(subfig_stack) - 1, -1, -1):
                    if subfig_stack[p] == env:
                        del subfig_stack[p]
                        break
    return figures


def figure_source_span(text, line, path):
    """Resolve a rendered graphic to its editable float or include command."""
    masked = _without_comments(text)
    matches = [match for match in _INCLUDEGRAPHICS_RE.finditer(masked)
               if match["path"].strip() == path and masked.count("\n", 0, match.start()) + 1 == line]
    if len(matches) != 1:
        return None
    include = matches[0]
    for block in re.finditer(r"\\begin\s*\{(figure\*?)\}.*?\\end\s*\{\1\}", masked, re.S):
        if block.start() <= include.start() and include.end() <= block.end():
            return block.span()
    return include.span()


def _strip_pdf_comments_and_strings(stream: str) -> str:
    """Replace PDF literal strings (...) and % comments with spaces so CTM tokenizer stays exact."""
    out = []
    i = 0
    n = len(stream)
    paren_depth = 0
    while i < n:
        ch = stream[i]
        if paren_depth > 0:
            if ch == "\\":
                i += 2
                continue
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
            i += 1
            continue
        if ch == "%":
            nl = stream.find("\n", i)
            i = n if nl < 0 else nl + 1
            out.append(" ")
            continue
        if ch == "(":
            paren_depth = 1
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _matmul_2d(m_op: tuple[float, ...], m_cur: tuple[float, ...]) -> tuple[float, ...]:
    """PDF CTM concatenation: p_page = m_cur(m_op(p_local))."""
    a1, b1, c1, d1, e1, f1 = m_op
    a2, b2, c2, d2, e2, f2 = m_cur
    return (
        a1 * a2 + b1 * c2,
        a1 * b2 + b1 * d2,
        c1 * a2 + d1 * c2,
        c1 * b2 + d1 * d2,
        e1 * a2 + f1 * c2 + e2,
        e1 * b2 + f1 * d2 + f2,
    )


def _apply_ctm(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return a * x + c * y + e, b * x + d * y + f


def _extract_xobject_boxes(page) -> list[list[float]]:
    """Compute exact 72-DPI top-left bp bounding boxes for all top-level Form & Image XObjects without decoding bitmaps."""
    xobj_bboxes: dict[str, tuple[float, float, float, float]] = {}
    try:
        for entry in page.get_xobjects():
            # PyMuPDF tuple: (xref, name, invoker_xref, bbox)
            if len(entry) >= 4 and entry[2] == 0 and entry[3]:
                bx0, by0, bx1, by1 = entry[3]
                if bx1 > bx0 and by1 > by0:
                    xobj_bboxes[str(entry[1])] = (float(bx0), float(by0), float(bx1), float(by1))
    except Exception:
        pass
    try:
        for entry in page.get_images(full=False):
            # PyMuPDF tuple: (xref, smask, width, height, bpc, colorspace, alt_cs, name, filter)
            # ISO 32000 §8.9.5: Image XObjects always draw in the [0,0,1,1] unit square transformed by CTM.
            if len(entry) >= 8 and entry[7]:
                xobj_bboxes.setdefault(str(entry[7]), (0.0, 0.0, 1.0, 1.0))
    except Exception:
        pass
    if not xobj_bboxes:
        return []

    try:
        raw_stream = page.read_contents().decode("latin-1", errors="replace")
    except Exception:
        return []

    cleaned = _strip_pdf_comments_and_strings(raw_stream)
    tokens = _PDF_TOKEN_RE.findall(cleaned)
    ctm = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    stack: list[tuple[float, ...]] = []
    operands: list[str] = []
    boxes: list[list[float]] = []

    import pymupdf as fitz

    try:
        inv_tm = ~page.transformation_matrix
    except Exception:
        inv_tm = None
    page_rect = page.rect

    for tok in tokens:
        if tok == "q":
            stack.append(ctm)
            operands.clear()
        elif tok == "Q":
            if stack:
                ctm = stack.pop()
            operands.clear()
        elif tok == "cm":
            if len(operands) >= 6:
                try:
                    vals = tuple(float(v) for v in operands[-6:])
                    ctm = _matmul_2d(vals, ctm)
                except ValueError:
                    pass
            operands.clear()
        elif tok == "Do":
            if operands and operands[-1].startswith("/"):
                name = operands[-1][1:]
                if name in xobj_bboxes:
                    bx0, by0, bx1, by1 = xobj_bboxes[name]
                    pts_pdf = [
                        _apply_ctm(ctm, bx0, by0),
                        _apply_ctm(ctm, bx1, by0),
                        _apply_ctm(ctm, bx0, by1),
                        _apply_ctm(ctm, bx1, by1),
                    ]
                    if inv_tm is not None:
                        pts_pg = [fitz.Point(px, py) * inv_tm for px, py in pts_pdf]
                    else:
                        ph = float(page.mediabox.height)
                        pts_pg = [fitz.Point(px, ph - py) for px, py in pts_pdf]
                    r = fitz.Rect(
                        min(p.x for p in pts_pg),
                        min(p.y for p in pts_pg),
                        max(p.x for p in pts_pg),
                        max(p.y for p in pts_pg),
                    ) & page_rect
                    if not r.is_empty and r.width >= 8.0 and r.height >= 8.0:
                        boxes.append([round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)])
            operands.clear()
        elif tok[0] in "/+-0123456789.":
            operands.append(tok)
            if len(operands) > 12:
                operands = operands[-12:]
        else:
            operands.clear()

    return boxes


_extract_form_xobject_boxes = _extract_xobject_boxes


def _estimate_page_textwidth_bp(page) -> float:
    """Estimate body text column width in 72-DPI bp from prose lines (excluding lineno margins/captions)."""
    pw = float(page.rect.width)
    widths: list[float] = []
    try:
        d = page.get_text("dict", flags=0)
        for blk in d.get("blocks", ()):
            if blk.get("type") != 0:
                continue
            for ln in blk.get("lines", ()):
                txt = "".join(s.get("text", "") for s in ln.get("spans", ())).strip()
                if len(txt) < 35:
                    continue
                x0, _, x1, _ = ln["bbox"]
                w = float(x1 - x0)
                if pw * 0.42 <= w <= pw * 0.94:
                    widths.append(w)
    except Exception:
        widths = []
    if not widths:
        return round(pw * 0.72, 2)
    widths.sort()
    # 90th percentile cleanly selects full-width justified body lines over narrower captions
    idx = min(len(widths) - 1, int(len(widths) * 0.90))
    return round(widths[idx], 2)


def _box_overlap_area(a: list[float], b: list[float]) -> float:
    ox = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    oy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return ox * oy


def _box_center_dist(a: list[float], b: list[float]) -> float:
    ax, ay = (a[0] + a[2]) * 0.5, (a[1] + a[3]) * 0.5
    bx, by = (b[0] + b[2]) * 0.5, (b[1] + b[3]) * 0.5
    return ((ax - bx) ** 2 + (ay - by) ** 2) ** 0.5


def _dedup_boxes(boxes: list[list[float]]) -> list[list[float]]:
    unique: list[list[float]] = []
    for box in boxes:
        if any(
            abs(box[0] - u[0]) <= 2.5 and abs(box[1] - u[1]) <= 2.5
            and abs(box[2] - u[2]) <= 2.5 and abs(box[3] - u[3]) <= 2.5
            for u in unique
        ):
            continue
        unique.append(box)
    return unique


def _synctex_hint_box(rects_xywh: list[list[float]], page_rect) -> list[float] | None:
    """Convert SyncTeX [x, y, w, h] rects on an \\includegraphics line to a tight [x0, y0, x1, y1] hint."""
    if not rects_xywh:
        return None
    # Filter out pdfTeX's unscaled negative-x ghost bitmap markers (r[0] < -2)
    on_page = [
        r for r in rects_xywh
        if len(r) == 4 and r[0] >= -2.0 and r[3] < page_rect.height * 0.92
    ]
    if not on_page:
        on_page = [r for r in rects_xywh if len(r) == 4 and r[3] < page_rect.height * 0.92]
    if not on_page:
        return None
    # Tall boxes (h >= 20 bp) correspond directly to the figure hbox (ignoring 9pt caption/lineno stubs)
    tall = [r for r in on_page if r[3] >= 20.0]
    pool = tall if tall else on_page
    tallest_h = max(r[3] for r in pool)
    row = [r for r in pool if r[3] >= tallest_h * 0.85]
    xs = sorted({round(r[0], 2) for r in row})
    y0 = min(r[1] for r in row)
    y1 = max(r[1] + r[3] for r in row)
    if len(xs) >= 3 and row[0][2] > 10 and row[-1][2] > 10:
        x0, x1 = xs[0], xs[1]
        if (x1 - x0) < 20.0:
            x0, x1 = xs[0], xs[-1]
    else:
        x0 = min(r[0] for r in row)
        x1 = max(r[0] + r[2] for r in row)
    x0 = max(float(page_rect.x0), x0)
    y0 = max(float(page_rect.y0), y0)
    x1 = min(float(page_rect.x1), x1)
    y1 = min(float(page_rect.y1), y1)
    if x1 <= x0 + 4.0 or y1 <= y0 + 4.0:
        return None
    return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]


def _lookup_synctex_line(synctex_index, file_path: str, line: int) -> tuple[int | None, list[list[float]]]:
    """O(1) lookup of (page, rects_xywh) for (file, line) without triggering slow text fallbacks."""
    by_sl = getattr(synctex_index, "by_source_line", None)
    if isinstance(by_sl, dict):
        norm_key = os.path.normcase(str(Path(file_path).resolve()))
        nodes = by_sl.get(norm_key, {}).get(int(line))
        if not nodes:
            target_name = Path(file_path).name.lower()
            for k, line_map in by_sl.items():
                if Path(k).name.lower() == target_name:
                    nodes = line_map.get(int(line))
                    if nodes:
                        break
        if not nodes:
            return None, []
        # Pick the primary page (preferring the page with the tallest graphic node, breaking ties by earliest page)
        by_p: dict[int, list[list[float]]] = {}
        for node in nodes:
            p = int(node[0])
            rect = node[3]
            if isinstance(rect, (list, tuple)) and len(rect) == 4:
                by_p.setdefault(p, []).append(list(rect))
        if not by_p:
            return None, []
        best_p = max(
            by_p.keys(),
            key=lambda p: (max((r[3] for r in by_p[p]), default=0.0), -p),
        )
        return best_p, by_p[best_p]

    try:
        fwd = synctex_index.forward(file_path, line, None)
        if not fwd or not fwd.get("page"):
            fwd = synctex_index.forward(None, line, None)
        if fwd and fwd.get("page"):
            return int(fwd["page"]), list(fwd.get("rects_bp") or [])
    except Exception:
        pass
    return None, []


def locate_rendered_figures(
    pdf_source: Path | bytes,
    synctex_index,
    figures: list[dict],
) -> list[dict]:
    """Match scanned \\includegraphics entries to exact rendered PDF bounding boxes."""
    if not figures or synctex_index is None:
        return []
    import pymupdf as fitz

    if isinstance(pdf_source, (bytes, bytearray)):
        doc = fitz.open(stream=bytes(pdf_source), filetype="pdf")
    else:
        doc = fitz.open(str(pdf_source))

    page_cache: dict[int, dict] = {}
    used_candidates: set[tuple[int, int]] = set()
    located: list[dict] = []

    def get_page_info(pno: int) -> dict:
        if pno in page_cache:
            return page_cache[pno]
        page = doc[pno - 1]
        pr = page.rect
        candidates = _dedup_boxes(_extract_xobject_boxes(page))
        info = {
            "page": page,
            "rect": pr,
            "candidates": candidates,
            "clusters": None,
            "rasters_fallback": None,
            "textwidth_bp": _estimate_page_textwidth_bp(page),
        }
        page_cache[pno] = info
        return info

    def get_lazy_clusters(pinfo: dict) -> list[list[float]]:
        if pinfo["clusters"] is not None:
            return pinfo["clusters"]
        page = pinfo["page"]
        pr = pinfo["rect"]
        clusters = []
        try:
            for cl in page.cluster_drawings():
                r = fitz.Rect(cl) & pr
                if not r.is_empty and r.width >= 20.0 and r.height >= 20.0 and r.width < pr.width * 0.96:
                    clusters.append([round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)])
        except Exception:
            clusters = []
        pinfo["clusters"] = clusters
        return clusters

    def get_lazy_rasters(pinfo: dict) -> list[list[float]]:
        if pinfo["rasters_fallback"] is not None:
            return pinfo["rasters_fallback"]
        page = pinfo["page"]
        pr = pinfo["rect"]
        rasters = []
        try:
            for im in page.get_image_info(xrefs=True):
                b = im.get("bbox")
                if not b:
                    continue
                r = fitz.Rect(b) & pr
                if not r.is_empty and r.width >= 8.0 and r.height >= 8.0:
                    rasters.append([round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2)])
        except Exception:
            rasters = []
        pinfo["rasters_fallback"] = _dedup_boxes(rasters)
        return pinfo["rasters_fallback"]

    try:
        page_count = len(doc)
        for fig in figures:
            pno, raw_rects = _lookup_synctex_line(synctex_index, fig["file"], fig["line"])
            if pno is None or not 1 <= pno <= page_count:
                continue

            pinfo = get_page_info(pno)
            pr = pinfo["rect"]
            hint = _synctex_hint_box(raw_rects, pr)

            chosen_box = None
            candidates = pinfo["candidates"]
            if candidates:
                available = [
                    (idx, box) for idx, box in enumerate(candidates)
                    if (pno, idx) not in used_candidates
                ]
                if not available:
                    available = list(enumerate(candidates))
                if len(available) == 1:
                    chosen_box = available[0][1]
                    used_candidates.add((pno, available[0][0]))
                elif hint is not None:
                    best_idx, best_box = max(
                        available,
                        key=lambda item: (
                            _box_overlap_area(item[1], hint),
                            -_box_center_dist(item[1], hint),
                        ),
                    )
                    if _box_overlap_area(best_box, hint) > 0 or _box_center_dist(best_box, hint) <= 160.0:
                        chosen_box = best_box
                        used_candidates.add((pno, best_idx))

            if chosen_box is None and hint is not None:
                clusters = get_lazy_clusters(pinfo)
                if clusters:
                    best_cl = max(
                        clusters,
                        key=lambda box: (_box_overlap_area(box, hint), -_box_center_dist(box, hint)),
                    )
                    if _box_overlap_area(best_cl, hint) > 0:
                        chosen_box = best_cl

            if chosen_box is None and hint is not None:
                chosen_box = hint

            if chosen_box is None and not candidates:
                rasters = get_lazy_rasters(pinfo)
                if len(rasters) == 1:
                    chosen_box = rasters[0]

            if chosen_box is None:
                continue

            tw = pinfo["textwidth_bp"]
            if fig["width_value"] is not None and fig["width_unit"] in (
                r"\textwidth", r"\linewidth", r"\columnwidth"
            ):
                current_ratio = round(max(0.05, min(1.0, float(fig["width_value"]))), 2)
            else:
                current_ratio = round(max(0.05, min(1.0, (chosen_box[2] - chosen_box[0]) / max(1.0, tw))), 2)

            located.append({
                "id": fig["id"],
                "file": fig["file"],
                "line": fig["line"],
                "path": fig["path"],
                "page": pno,
                "box_bp": [round(v, 2) for v in chosen_box],
                "textwidth_bp": round(tw, 2),
                "width_value": fig["width_value"],
                "width_unit": fig["width_unit"],
                "current_ratio": current_ratio,
                "options_raw": fig["options_raw"],
            })
    finally:
        doc.close()

    return located


def _split_kv_options(options_raw: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in options_raw:
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        elif ch == "," and depth == 0:
            item = "".join(buf).strip()
            if item:
                parts.append(item)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _is_line_inside_subfig(lines: list[str], target_line: int) -> bool:
    stack: list[str] = []
    for ln in lines[: max(0, target_line)]:
        clean = _strip_tex_comment(ln)
        for bm in _ENV_BEGIN_RE.finditer(clean):
            if bm.group(1) in _SUBFIG_ENVS:
                stack.append(bm.group(1))
        for em in _ENV_END_RE.finditer(clean):
            for p in range(len(stack) - 1, -1, -1):
                if stack[p] == em.group(1):
                    del stack[p]
                    break
    return bool(stack)


def _format_width_option(ratio: float, unit: str) -> str:
    clamped = max(0.15, min(1.00, float(ratio)))
    if abs(clamped - 1.0) < 0.005:
        return f"width={unit}"
    val_str = f"{clamped:.2f}".rstrip("0").rstrip(".")
    return f"width={val_str}{unit}"


def update_figure_in_tex(
    tex_path: Path,
    line: int,
    *,
    new_width_ratio: float | None = None,
    new_path: str | None = None,
) -> str:
    """Atomically update width ratio and/or image path of \\includegraphics on 1-based line."""
    path = Path(tex_path).resolve()
    if not path.is_file() or path.suffix.lower() not in (".tex", ".ltx") or not is_content_source(path):
        raise ValueError("只能修改项目内的 LaTeX 源码文件")
    raw = retry_file_op(path.read_bytes)
    updated = edit_figure_bytes(raw, line, new_width_ratio=new_width_ratio, new_path=new_path)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, prefix=f".latex-studio-fig-{os.getpid()}-", suffix=".tmp", delete=False
    ) as stream:
        tmp = Path(stream.name)
    try:
        tmp.write_bytes(updated)
        retry_file_op(lambda: os.replace(tmp, path))
    finally:
        tmp.unlink(missing_ok=True)
    return decode_source(updated)[0]


def edit_figure_bytes(raw, line, *, new_width_ratio=None, new_path=None):
    if new_width_ratio is None and (new_path is None or not str(new_path).strip()):
        raise ValueError("必须提供 new_width_ratio 或 new_path")

    text, encoding = decode_source(raw)
    eol = "\r\n" if "\r\n" in text else "\n"
    trailing_nl = text.endswith("\n")
    lines = text.splitlines()
    if not 1 <= int(line) <= len(lines):
        raise ValueError(f"图像行号超出范围：{line}")

    raw_line = lines[int(line) - 1]
    clean_prefix = _strip_tex_comment(raw_line)
    comment_tail = raw_line[len(clean_prefix):]
    m = _INCLUDEGRAPHICS_RE.search(clean_prefix)
    if not m:
        raise ValueError(f"第 {line} 行未找到 \\includegraphics 命令")

    cmd = m.group("cmd")
    opts_raw = (m.group("opts") or "").strip()
    fig_path = m.group("path").strip()

    updated_opts = opts_raw
    if new_width_ratio is not None:
        in_sub = _is_line_inside_subfig(lines, int(line) - 1)
        _, parsed_unit = _parse_width_options(opts_raw, in_subfig=in_sub)
        target_unit = (
            parsed_unit
            if parsed_unit in (r"\textwidth", r"\linewidth", r"\columnwidth")
            else (r"\linewidth" if in_sub else r"\textwidth")
        )
        width_expr = _format_width_option(new_width_ratio, target_unit)

        if opts_raw:
            items = _split_kv_options(opts_raw)
            replaced = False
            new_items = []
            for item in items:
                if re.match(r"^width\s*=", item, re.I):
                    if not replaced:
                        new_items.append(width_expr)
                        replaced = True
                elif re.match(r"^scale\s*=", item, re.I):
                    if not replaced:
                        new_items.append(width_expr)
                        replaced = True
                else:
                    new_items.append(item)
            if not replaced:
                new_items.insert(0, width_expr)
            updated_opts = ", ".join(new_items)
        else:
            updated_opts = width_expr

    updated_path = new_path.strip() if (new_path is not None and str(new_path).strip()) else fig_path
    rebuilt = f"{cmd}[{updated_opts}]{{{updated_path}}}" if updated_opts else f"{cmd}{{{updated_path}}}"
    lines[int(line) - 1] = clean_prefix[:m.start()] + rebuilt + clean_prefix[m.end():] + comment_tail

    updated = eol.join(lines) + (eol if trailing_nl else "")
    return updated.encode(encoding)
