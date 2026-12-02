"""Paragraph-cached local + Antigravity flash_lite subagent proofreader (zero external APIs)."""
import hashlib
import json
import os
from pathlib import Path
import re
from threading import RLock
import time
import uuid

from .synctex_engine import (
    _is_brace_balanced,
    _scan_balanced_group,
    _strip_tex_comment,
    decode_source,
    is_content_source,
)
from .win_proc import retry_file_op


_CACHE_VERSION = 2
_MAX_CACHE_ENTRIES = 800
_MAX_PENDING_BATCHES = 64
_VALID_CATEGORIES = ("typo", "duplication", "grammar", "latex_punct")
_UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S | re.I)
_BAD_JSON_ESCAPE_RE = re.compile(r'\\(?!["\\/bfnrtu])')

_SKIP_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
    "tabular", "tabular*", "tikzpicture", "verbatim", "lstlisting", "minted",
    "thebibliography", "filecontents", "filecontents*",
}
_FLOAT_ENVS = {"figure", "figure*", "table", "table*"}
_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")
_INPUT_RE = re.compile(r"\\(?:input|include)\s*\{([^{}]+)\}")
_STRUCTURAL_LINE_RE = re.compile(
    r"^\s*(?:\\(?:documentclass|usepackage|hypersetup|newcommand|renewcommand|providecommand|def|"
    r"bibliographystyle|bibliography|maketitle|tableofcontents|newpage|clearpage|pagebreak|"
    r"centering|includegraphics|label|vspace|hspace|noindent|bigskip|medskip|smallskip|"
    r"begin\{[^}]+\}|end\{[^}]+\})|%)"
)
_DUP_WORD_RE = re.compile(r"(?<![A-Za-z\\])\b([A-Za-z]{2,})[ \t]+\1\b(?![A-Za-z])", re.I)
_UNESCAPED_PCT_RE = re.compile(r"(?<![\\\d])\b(\d+(?:\.\d+)?)%(?=[ \t]+[a-z]{2,})")
_ARTICLE_A_VOWEL_RE = re.compile(r"(?<![A-Za-z\\])\b(a)[ \t]+([aeiou][a-z]{2,})\b")
_ARTICLE_A_EXCEPTIONS = (
    "uni", "use", "usu", "uti", "ubiq", "uran", "eur", "eup", "one", "once", "ouija",
    "utop", "ukrain", "ugand", "uruguay", "euler",
)
_PRESERVE_CMD_RE = re.compile(r"\\(?:cite\w*|ref|eqref|autoref|cref|Cref|label)\*?\{[^{}]*\}")


def _collect_project_tex_files(main_tex_path: Path, active_files=None, max_files=12) -> list[Path]:
    root = main_tex_path.parent.resolve()
    ordered = []
    seen = set()

    def visit(path: Path):
        if len(ordered) >= max_files:
            return
        try:
            resolved = path.resolve()
            if not resolved.is_file() or not resolved.is_relative_to(root) or not is_content_source(resolved):
                return
            key = os.path.normcase(str(resolved))
            if key in seen:
                return
            seen.add(key)
            ordered.append(resolved)
            text, _ = decode_source(resolved.read_bytes())
        except OSError:
            return
        for raw_line in text.splitlines():
            clean = _strip_tex_comment(raw_line)
            for m in _INPUT_RE.finditer(clean):
                target_name = m.group(1).strip()
                if not target_name:
                    continue
                cand = resolved.parent / target_name
                if cand.suffix == "":
                    cand = cand.with_suffix(".tex")
                if not cand.is_file():
                    cand = root / target_name
                    if cand.suffix == "":
                        cand = cand.with_suffix(".tex")
                if cand.is_file():
                    visit(cand)

    visit(main_tex_path)
    if active_files:
        for af in active_files:
            if af:
                visit(Path(af))
    return ordered


def _extract_command_chunks(full_text: str, pattern: re.Pattern, file_str: str, sha: str, counter: list[int]) -> list[dict]:
    chunks = []
    pos = 0
    n = len(full_text)
    while pos < n:
        m = pattern.search(full_text, pos)
        if not m:
            break
        line_start = full_text.rfind("\n", 0, m.start()) + 1
        prefix_on_line = full_text[line_start:m.start()]
        if re.search(r"(?<!\\)%", prefix_on_line):
            pos = m.end()
            continue
        open_brace = m.end() - 1
        close_brace = _scan_balanced_group(full_text, open_brace, "{", "}")
        pos = close_brace
        inner_s, inner_e = open_brace + 1, close_brace - 1
        if inner_e > inner_s:
            chunk_text = full_text[inner_s:inner_e]
            if len(chunk_text.strip()) >= 12:
                cid = f"c{counter[0]}"
                counter[0] += 1
                chunks.append({
                    "chunk_id": cid,
                    "chunk_hash": hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()[:16],
                    "file": file_str,
                    "source_sha256": sha,
                    "start_line": full_text.count("\n", 0, inner_s) + 1,
                    "char_offset": inner_s,
                    "end_offset": inner_e,
                    "text": chunk_text,
                })
    return chunks


def extract_prose_chunks(main_tex_path: Path, active_files=None) -> tuple[list[dict], dict[str, str]]:
    """Extract offset-preserving prose chunks across active .tex files."""
    chunks = []
    file_texts = {}
    counter = [0]
    title_re = re.compile(r"\\title\*?(?:\[[^\]]*\])?\s*\{")
    caption_re = re.compile(r"\\caption\*?(?:\[[^\]]*\])?\s*\{")

    for tex_path in _collect_project_tex_files(Path(main_tex_path), active_files=active_files):
        try:
            raw = tex_path.read_bytes()
        except OSError:
            continue
        sha = hashlib.sha256(raw).hexdigest()
        full_text, _ = decode_source(raw)
        file_str = str(tex_path)
        file_texts[file_str] = full_text

        doc_m = re.search(r"(?m)^(?![ \t]*%)[^\r\n]*\\begin\s*\{document\}", full_text)
        if doc_m:
            preamble = full_text[:doc_m.start()]
            chunks.extend(_extract_command_chunks(preamble, title_re, file_str, sha, counter))
            body_start_offset = doc_m.end()
        else:
            body_start_offset = 0

        line_spans = []
        cursor = 0
        for m in re.finditer(r"[^\n]*(?:\n|$)", full_text):
            if m.start() == m.end():
                continue
            line_spans.append((m.start(), m.end()))
            cursor = m.end()
        if cursor < len(full_text):
            line_spans.append((cursor, len(full_text)))

        env_stack = []
        para_start = None
        para_end = None

        def flush_para():
            nonlocal para_start, para_end
            if para_start is not None and para_end is not None and para_end > para_start:
                seg = full_text[para_start:para_end]
                lead = len(seg) - len(seg.lstrip())
                trail = len(seg) - len(seg.rstrip())
                s = para_start + lead
                e = para_end - trail
                if e > s:
                    chunk_text = full_text[s:e]
                    if len(re.findall(r"[A-Za-z]{2,}", chunk_text)) >= 3:
                        cid = f"c{counter[0]}"
                        counter[0] += 1
                        chunks.append({
                            "chunk_id": cid,
                            "chunk_hash": hashlib.sha256(chunk_text.encode("utf-8")).hexdigest()[:16],
                            "file": file_str,
                            "source_sha256": sha,
                            "start_line": full_text.count("\n", 0, s) + 1,
                            "char_offset": s,
                            "end_offset": e,
                            "text": chunk_text,
                        })
            para_start = None
            para_end = None

        for ls, le in line_spans:
            if le <= body_start_offset:
                continue
            line_text = full_text[ls:le].rstrip("\r\n")
            stripped = line_text.strip()
            uncommented = _strip_tex_comment(line_text)

            begins = [bm.group(1) for bm in _ENV_BEGIN_RE.finditer(uncommented)]
            ends = [em.group(1) for em in _ENV_END_RE.finditer(uncommented)]

            if begins or ends:
                flush_para()
                for b in begins:
                    env_stack.append(b)
                for e_name in ends:
                    for idx in range(len(env_stack) - 1, -1, -1):
                        if env_stack[idx] == e_name:
                            del env_stack[idx]
                            break
                continue

            if not stripped or stripped.startswith("%"):
                flush_para()
                continue

            if any(env in _SKIP_ENVS for env in env_stack):
                flush_para()
                continue

            if any(env in _FLOAT_ENVS for env in env_stack):
                flush_para()
                cm = caption_re.search(uncommented)
                if cm:
                    open_brace = ls + cm.end() - 1
                    close_brace = _scan_balanced_group(full_text, open_brace, "{", "}")
                    in_s, in_e = open_brace + 1, close_brace - 1
                    if in_e > in_s:
                        cap_text = full_text[in_s:in_e]
                        if len(re.findall(r"[A-Za-z]{2,}", cap_text)) >= 3:
                            cid = f"c{counter[0]}"
                            counter[0] += 1
                            chunks.append({
                                "chunk_id": cid,
                                "chunk_hash": hashlib.sha256(cap_text.encode("utf-8")).hexdigest()[:16],
                                "file": file_str,
                                "source_sha256": sha,
                                "start_line": full_text.count("\n", 0, in_s) + 1,
                                "char_offset": in_s,
                                "end_offset": in_e,
                                "text": cap_text,
                            })
                continue

            if _STRUCTURAL_LINE_RE.match(line_text):
                flush_para()
                continue

            if para_start is None:
                para_start = ls
            para_end = le

        flush_para()
    return chunks, file_texts


def _is_inside_math_or_comment(text: str, pos: int) -> bool:
    line_start = text.rfind("\n", 0, pos) + 1
    in_math = False
    i = line_start
    while i < pos:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return True
        if ch == "$":
            if i + 1 < pos and text[i + 1] == "$":
                in_math = not in_math
                i += 2
                continue
            in_math = not in_math
        i += 1
    return in_math


def _local_regex_issues(chunk: dict, full_text: str) -> list[dict]:
    found = []
    text = chunk["text"]
    base = chunk["char_offset"]

    # 1. Adjacent duplicate words ("the the", "is is")
    for m in _DUP_WORD_RE.finditer(text):
        word = m.group(1)
        if word.lower() in ("that", "had"):
            continue
        if _is_inside_math_or_comment(text, m.start()):
            continue
        orig = m.group(0)
        if text.count(orig) != 1:
            continue
        span_s = base + m.start()
        span_e = base + m.end()
        found.append({
            "id": hashlib.sha256(f"{chunk['file']}:{span_s}:{orig}:{word}".encode("utf-8")).hexdigest()[:12],
            "category": "duplication",
            "file": chunk["file"],
            "line": full_text.count("\n", 0, span_s) + 1,
            "span": [span_s, span_e],
            "source_sha256": chunk["source_sha256"],
            "original": orig,
            "replacement": word,
            "message": f"重复词「{word}」",
        })

    # 2. Unescaped % after digits before lowercase prose
    for m in _UNESCAPED_PCT_RE.finditer(text):
        if _is_inside_math_or_comment(text, m.start()):
            continue
        orig = m.group(0)
        repl = f"{m.group(1)}\\%"
        if text.count(orig) != 1:
            continue
        span_s = base + m.start()
        span_e = base + m.end()
        found.append({
            "id": hashlib.sha256(f"{chunk['file']}:{span_s}:{orig}:{repl}".encode("utf-8")).hexdigest()[:12],
            "category": "latex_punct",
            "file": chunk["file"],
            "line": full_text.count("\n", 0, span_s) + 1,
            "span": [span_s, span_e],
            "source_sha256": chunk["source_sha256"],
            "original": orig,
            "replacement": repl,
            "message": "数字后的 % 未转义，后续内容会被 LaTeX 注释",
        })

    # 3. Obvious "a + vowel-sound word" article error (excluding standard consonant-sound exceptions)
    for m in _ARTICLE_A_VOWEL_RE.finditer(text):
        nxt = m.group(2)
        if any(nxt.startswith(prefix) for prefix in _ARTICLE_A_EXCEPTIONS):
            continue
        if _is_inside_math_or_comment(text, m.start()):
            continue
        # Skip if immediately preceded by "(" like "(a) and" or macro brace
        if m.start() > 0 and text[m.start() - 1] in "({\\$":
            continue
        orig = m.group(0)
        repl = f"an {nxt}"
        if text.count(orig) != 1:
            continue
        span_s = base + m.start()
        span_e = base + m.end()
        found.append({
            "id": hashlib.sha256(f"{chunk['file']}:{span_s}:{orig}:{repl}".encode("utf-8")).hexdigest()[:12],
            "category": "grammar",
            "file": chunk["file"],
            "line": full_text.count("\n", 0, span_s) + 1,
            "span": [span_s, span_e],
            "source_sha256": chunk["source_sha256"],
            "original": orig,
            "replacement": repl,
            "message": f"冠词错误：应为「an {nxt}」",
        })
    return found


def _ground_issue(chunk: dict, raw_issue: dict, full_text: str) -> dict | None:
    if not isinstance(raw_issue, dict):
        return None
    category = str(raw_issue.get("category", "")).strip()
    if category not in _VALID_CATEGORIES:
        return None
    original = raw_issue.get("original")
    replacement = raw_issue.get("replacement")
    message = str(raw_issue.get("message", "")).strip()[:120]
    if not isinstance(original, str) or not isinstance(replacement, str):
        return None
    if not (3 <= len(original) <= 180) or original == replacement:
        return None
    if not _is_brace_balanced(original) or not _is_brace_balanced(replacement):
        return None
    orig_cmds = _PRESERVE_CMD_RE.findall(original)
    if orig_cmds and any(cmd not in replacement for cmd in orig_cmds):
        return None
    if chunk["text"].count(original) != 1:
        return None
    rel_pos = chunk["text"].find(original)
    span_s = chunk["char_offset"] + rel_pos
    span_e = span_s + len(original)
    if full_text[span_s:span_e] != original:
        return None
    return {
        "id": hashlib.sha256(f"{chunk['file']}:{span_s}:{original}:{replacement}".encode("utf-8")).hexdigest()[:12],
        "category": category,
        "file": chunk["file"],
        "line": full_text.count("\n", 0, span_s) + 1,
        "span": [span_s, span_e],
        "source_sha256": chunk["source_sha256"],
        "original": original,
        "replacement": replacement,
        "message": message or "拼写或语法建议",
    }


def _dedup_issues(issues: list[dict]) -> list[dict]:
    merged = []
    seen = set()
    for issue in issues:
        key = (os.path.normcase(issue["file"]), issue["span"][0], issue["span"][1])
        if key in seen:
            continue
        overlaps = any(
            os.path.normcase(ex["file"]) == key[0]
            and not (issue["span"][1] <= ex["span"][0] or issue["span"][0] >= ex["span"][1])
            for ex in merged
        )
        if overlaps:
            continue
        seen.add(key)
        merged.append(issue)
    merged.sort(key=lambda item: (item["file"], item["line"], item["span"][0]))
    return merged


class Proofreader:
    def __init__(self, data_dir, agy_dir=None):
        self.cache_path = Path(data_dir) / "proofread_cache.json"
        self._agy_dir = Path(agy_dir) if agy_dir else None
        self._lock = RLock()
        self._last_served_hashes: dict[str, list[str]] = {}
        self._pending_batches: dict[str, dict] = {}

    def _load_cache(self) -> dict:
        try:
            if self.cache_path.is_file():
                data = json.loads(retry_file_op(lambda: self.cache_path.read_text(encoding="utf-8")))
                if isinstance(data, dict) and data.get("v") == _CACHE_VERSION and isinstance(data.get("entries"), dict):
                    return data
        except (OSError, ValueError):
            pass
        return {"v": _CACHE_VERSION, "model": "flash_lite", "entries": {}}

    def _save_cache(self, cache: dict):
        entries = cache.get("entries", {})
        if len(entries) > _MAX_CACHE_ENTRIES:
            keys = list(entries.keys())[-_MAX_CACHE_ENTRIES:]
            cache["entries"] = {k: entries[k] for k in keys}
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cache_path.with_suffix(".tmp")
        try:
            retry_file_op(lambda: tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8"))
            retry_file_op(lambda: os.replace(tmp, self.cache_path))
        except OSError:
            pass
        finally:
            tmp.unlink(missing_ok=True)

    def get_uncached_chunks(self, tex_path, active_files=None, *, force: bool = False, max_bytes: int = 34_000) -> dict:
        resolved_main = Path(tex_path).resolve()
        chunks, file_texts = extract_prose_chunks(resolved_main, active_files=active_files)
        with self._lock:
            cache = self._load_cache()
            entries = cache["entries"]
            model_used = cache.get("model") or "flash_lite"

        all_uncached = []
        cached_count = 0
        cached_issues = []
        local_issues = []

        for chunk in chunks:
            full_text = file_texts.get(chunk["file"], "")
            h = chunk["chunk_hash"]
            if not force and h in entries:
                cached_count += 1
                for raw_item in entries[h]:
                    grounded = _ground_issue(chunk, raw_item, full_text)
                    if grounded is not None:
                        cached_issues.append(grounded)
            else:
                all_uncached.append(chunk)
            local_issues.extend(_local_regex_issues(chunk, full_text))

        # Pack uncached chunks within the compact byte budget (< 40 KB)
        packed = []
        used_bytes = 0
        for chunk in all_uncached:
            item = {
                "chunk_id": chunk["chunk_id"],
                "chunk_hash": chunk["chunk_hash"],
                "file": chunk["file"],
                "start_line": chunk["start_line"],
                "char_offset": chunk["char_offset"],
                "text": chunk["text"],
            }
            item_size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
            if packed and used_bytes + item_size > max_bytes:
                break
            packed.append(item)
            used_bytes += item_size

        if packed:
            with self._lock:
                self._last_served_hashes[os.path.normcase(str(resolved_main))] = [
                    c["chunk_hash"] for c in packed
                ]

        merged_issues = _dedup_issues([*cached_issues, *local_issues])
        return {
            "tex_path": str(resolved_main),
            "model_used": model_used,
            "uncached_chunks": packed,
            "uncached_count": len(all_uncached),
            "cached_chunks": cached_count,
            "cached_issues": _dedup_issues(cached_issues),
            "local_issues": _dedup_issues(local_issues),
            "issues": merged_issues,
        }

    def publish_subagent_issues(
        self,
        tex_path,
        checked_chunk_hashes=None,
        raw_issues=None,
        *,
        active_files=None,
        model_used: str = "flash_lite",
        mark_all_checked: bool = True,
    ) -> dict:
        resolved_main = Path(tex_path).resolve()
        norm_main = os.path.normcase(str(resolved_main))
        chunks, file_texts = extract_prose_chunks(resolved_main, active_files=active_files)
        by_id = {c["chunk_id"]: c for c in chunks}
        by_hash = {c["chunk_hash"]: c for c in chunks}
        by_file: dict[str, list[dict]] = {}
        by_basename: dict[str, list[dict]] = {}
        for c in chunks:
            by_file.setdefault(os.path.normcase(c["file"]), []).append(c)
            by_basename.setdefault(Path(c["file"]).name.lower(), []).append(c)

        grouped_to_cache: dict[str, list[dict]] = {}
        for raw_h in (checked_chunk_hashes or ()):
            if isinstance(raw_h, str) and raw_h.strip() in by_hash:
                grouped_to_cache.setdefault(raw_h.strip(), [])

        if mark_all_checked or not checked_chunk_hashes:
            with self._lock:
                last_served = self._last_served_hashes.pop(norm_main, None)
            served_valid = [h for h in (last_served or ()) if h in by_hash]
            target_hashes = served_valid if served_valid else list(by_hash.keys())
            for h in target_hashes:
                grouped_to_cache.setdefault(h, [])

        verified_new = []
        seen_per_chunk: dict[str, set[tuple[str, str]]] = {}
        for raw_item in (raw_issues or ()):
            if not isinstance(raw_item, dict):
                continue
            target_chunk = None
            cid = raw_item.get("chunk_id")
            cidx = raw_item.get("chunk_index")
            chash = raw_item.get("chunk_hash")
            if isinstance(cid, str):
                cid_s = cid.strip()
                if cid_s in by_id:
                    target_chunk = by_id[cid_s]
                elif f"c{cid_s}" in by_id:
                    target_chunk = by_id[f"c{cid_s}"]
            if target_chunk is None and type(cidx) is int and 0 <= cidx < len(chunks):
                target_chunk = chunks[cidx]
            if target_chunk is None and isinstance(chash, str) and chash.strip() in by_hash:
                target_chunk = by_hash[chash.strip()]
            if target_chunk is None:
                orig = raw_item.get("original")
                f_hint = raw_item.get("file")
                line_hint = raw_item.get("line") if type(raw_item.get("line")) is int else None
                pools = []
                if isinstance(f_hint, str) and f_hint.strip():
                    f_clean = f_hint.strip()
                    try:
                        resolved_hint = os.path.normcase(str(Path(f_clean).resolve()))
                    except OSError:
                        resolved_hint = ""
                    if resolved_hint in by_file:
                        pools.append(by_file[resolved_hint])
                    bname = Path(f_clean).name.lower()
                    if bname in by_basename:
                        pools.append(by_basename[bname])
                else:
                    if norm_main in by_file:
                        pools.append(by_file[norm_main])
                pools.append(chunks)

                if isinstance(orig, str) and orig:
                    for pool in pools:
                        matches = [c for c in pool if c["text"].count(orig) == 1]
                        if len(matches) == 1:
                            target_chunk = matches[0]
                            break
                        if len(matches) > 1 and line_hint is not None:
                            matches.sort(key=lambda c: abs(c["start_line"] - line_hint))
                            target_chunk = matches[0]
                            break
            if target_chunk is None:
                continue
            full_text = file_texts.get(target_chunk["file"], "")
            grounded = _ground_issue(target_chunk, raw_item, full_text)
            if grounded is None:
                continue
            ch_key = target_chunk["chunk_hash"]
            dedup_pair = (grounded["original"], grounded["replacement"])
            seen_set = seen_per_chunk.setdefault(ch_key, set())
            if dedup_pair in seen_set:
                continue
            seen_set.add(dedup_pair)
            verified_new.append(grounded)
            grouped_to_cache.setdefault(ch_key, []).append({
                "category": grounded["category"],
                "original": grounded["original"],
                "replacement": grounded["replacement"],
                "message": grounded["message"],
            })

        with self._lock:
            cache = self._load_cache()
            cache["model"] = model_used or "flash_lite"
            for h, items in grouped_to_cache.items():
                cache["entries"][h] = items
            self._save_cache(cache)

        refreshed = self.get_uncached_chunks(resolved_main, active_files=active_files)
        return {
            "status": "ok",
            "model_used": model_used or "flash_lite",
            "published_count": len(verified_new),
            "checked_count": len(grouped_to_cache),
            "uncached_count": refreshed["uncached_count"],
            "cached_chunks": refreshed["cached_chunks"],
            "issues": refreshed["issues"],
        }

    def read_status(self, tex_path, active_files=None, *, force: bool = False) -> dict:
        data = self.get_uncached_chunks(tex_path, active_files=active_files, force=force)
        return {
            "status": "ok",
            "model_used": data["model_used"] if data["cached_chunks"] > 0 else "flash_lite",
            "uncached_count": data["uncached_count"],
            "cached_chunks": data["cached_chunks"],
            "scanned_chunks": 0,
            "issues": data["issues"],
        }

    def prepare_background_job(
        self,
        tex_path,
        active_files=None,
        *,
        force: bool = False,
        max_bytes: int = 35_000,
    ) -> dict:
        data = self.get_uncached_chunks(
            tex_path, active_files=active_files, force=force, max_bytes=max_bytes
        )
        if data["uncached_count"] == 0 and not force:
            return {
                "status": "already_cached",
                "model_used": data["model_used"],
                "uncached_count": 0,
                "cached_chunks": data["cached_chunks"],
                "scanned_chunks": 0,
                "issues": data["issues"],
            }

        packed = data["uncached_chunks"]
        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            self._pending_batches[job_id] = {
                "tex_path": data["tex_path"],
                "hashes": [c["chunk_hash"] for c in packed],
                "created_at": time.monotonic(),
            }
            if len(self._pending_batches) > _MAX_PENDING_BATCHES:
                oldest = sorted(
                    self._pending_batches.items(), key=lambda kv: kv[1]["created_at"]
                )
                for old_key, _ in oldest[: len(self._pending_batches) - _MAX_PENDING_BATCHES]:
                    self._pending_batches.pop(old_key, None)

        chunk_blocks = []
        for chunk in packed:
            fname = Path(chunk["file"]).name
            chunk_blocks.append(
                f"[{chunk['chunk_id']} | {fname}:L{chunk['start_line']}]\n{chunk['text']}"
            )
        chunks_body = "\n\n".join(chunk_blocks)

        bg_prompt = (
            "You are a strictly read-only academic LaTeX copy-editor performing a silent "
            "background proofread for Agentic LaTeX Studio.\n"
            "DO NOT edit any files, DO NOT call read_file or shell tools — ALL prose chunks "
            "to inspect are embedded below.\n\n"
            "### Execution Rules\n"
            "1. Model routing: If your own running model is a heavy model (NOT `flash_lite`) "
            "AND you have `invoke_subagent`, call "
            "`invoke_subagent(TypeName=\"research\", Role=\"Flash-Lite Copy Editor\", "
            "Model=\"flash_lite\", Prompt=...)` passing the exact embedded chunks and rules below, "
            "then emit the final fenced JSON block in your final reply. "
            "If you ARE already running on `flash_lite` (or have no `invoke_subagent`), "
            "inspect all chunks directly in ONE turn with ZERO tool calls.\n"
            "2. **Mandatory Step-by-Step Analysis First**: Before outputting JSON, write 1 concise "
            "line per suspicious chunk checking word-by-word part-of-speech and grammar. "
            "Specifically watch for:\n"
            "   - `duplication`: stray/leftover editing words between adjective and noun "
            "(e.g. `supercritical one transition` -> `supercritical transition`, `the rapid one growth` -> `the rapid growth`) "
            "or adjacent duplicate words (`the the` -> `the`).\n"
            "   - `typo`: unmistakable English spelling errors (`trubulence` -> `turbulence`).\n"
            "   - `grammar`: clear objective grammar errors (`an pipe` -> `a pipe`, `results shows` -> `results show`, `are was` -> `was`).\n"
            "   - `latex_punct`: broken LaTeX syntax such as unescaped `%` before prose (`20% increase` -> `20\\% increase`) or accidental `..`.\n"
            "   - Strictly IGNORE British/American spelling differences (`behaviour`, `colour`, `centre`, `stabilize`), "
            "stylistic preferences, math `$...$`, LaTeX macros (`\\cite*`, `\\ref`, `\\eqref`, `\\label`), and `\\note{...}` comments.\n"
            "3. End your final reply with a SINGLE fenced `json` code block in this EXACT schema "
            "(use `\"issues\": []` if no objective defects exist; keep `original` exact verbatim "
            "from the chunk with 1-3 surrounding words and balanced `{}` braces; `message` in Simplified Chinese <= 36 chars):\n"
            "```json\n"
            f'{{"latex_studio_proofread": true, "job_id": "{job_id}", "issues": '
            '[{"chunk_id": "c1", "category": "duplication", "original": "supercritical one transition", '
            '"replacement": "supercritical transition", "message": "多余数词 one"}]}\n'
            "```\n\n"
            f"### Manuscript Chunks ({len(packed)} of {data['uncached_count']} uncached)\n\n"
            f"{chunks_body}\n"
        )

        return {
            "status": "prepared",
            "job_id": job_id,
            "model_used": "flash_lite",
            "uncached_count": data["uncached_count"],
            "cached_chunks": data["cached_chunks"],
            "scanned_chunks": len(packed),
            "bg_prompt": bg_prompt,
            "issues": data["issues"],
        }

    def collect_background_result(
        self,
        tex_path,
        conversation_id: str,
        job_id: str | None = None,
        *,
        active_files=None,
        agy_dir=None,
    ) -> dict:
        if not isinstance(conversation_id, str) or not _UUID_RE.match(conversation_id) or ".." in conversation_id:
            raise ValueError("Invalid conversation_id (expected 36-char UUID)")

        base_agy = Path(agy_dir) if agy_dir else (self._agy_dir or (Path.home() / ".gemini" / "antigravity"))
        logs_dir = base_agy / "brain" / conversation_id / ".system_generated" / "logs"
        compact_path = logs_dir / "transcript.jsonl"
        full_path = logs_dir / "transcript_full.jsonl"

        payload, detected_model = _read_transcript_proofread_payload(
            compact_path, full_path, expected_job_id=job_id
        )
        if payload is None:
            st = self.read_status(tex_path, active_files=active_files)
            return {
                "status": "running",
                "done": False,
                "model_used": st["model_used"],
                "uncached_count": st["uncached_count"],
                "cached_chunks": st["cached_chunks"],
                "scanned_chunks": 0,
                "issues": st["issues"],
            }

        effective_job_id = job_id or (
            payload.get("job_id") if isinstance(payload.get("job_id"), str) else None
        )
        batch = None
        if effective_job_id:
            with self._lock:
                batch = self._pending_batches.pop(effective_job_id, None)
        batch_hashes = batch["hashes"] if batch else None

        res = self.publish_subagent_issues(
            tex_path,
            checked_chunk_hashes=batch_hashes,
            raw_issues=payload.get("issues") or [],
            active_files=active_files,
            model_used=detected_model or "flash_lite",
            mark_all_checked=(batch_hashes is None),
        )
        return {
            "status": "ok",
            "done": True,
            "job_id": effective_job_id or "",
            "model_used": res["model_used"],
            "published_count": res["published_count"],
            "checked_count": res["checked_count"],
            "uncached_count": res["uncached_count"],
            "cached_chunks": res["cached_chunks"],
            "scanned_chunks": res["checked_count"],
            "issues": res["issues"],
        }


def _try_parse_json_object(raw: str) -> dict | None:
    for candidate in (raw, _BAD_JSON_ESCAPE_RE.sub(r"\\\\", raw)):
        try:
            obj = json.loads(candidate)
        except ValueError:
            continue
        if (
            isinstance(obj, dict)
            and obj.get("latex_studio_proofread") is True
            and isinstance(obj.get("issues"), list)
        ):
            return obj
    return None


def _extract_proofread_payload(text: str, expected_job_id: str | None = None) -> dict | None:
    if not isinstance(text, str) or "latex_studio_proofread" not in text:
        return None
    candidates = []
    # 1. Prefer fenced ```json ... ``` blocks (scan last-to-first)
    for m in reversed(list(_FENCED_JSON_RE.finditer(text))):
        parsed = _try_parse_json_object(m.group(1))
        if parsed is not None:
            candidates.append(parsed)

    # 2. Fallback: balanced {...} objects containing "latex_studio_proofread"
    if not candidates:
        search_end = len(text)
        while True:
            marker = text.rfind("latex_studio_proofread", 0, search_end)
            if marker < 0:
                break
            search_end = marker
            brace_pos = text.rfind("{", 0, marker)
            while brace_pos >= 0:
                end_pos = _scan_balanced_group(text, brace_pos, "{", "}")
                if end_pos > marker:
                    parsed = _try_parse_json_object(text[brace_pos:end_pos])
                    if parsed is not None:
                        candidates.append(parsed)
                        break
                brace_pos = text.rfind("{", 0, brace_pos)

    if not candidates:
        return None
    if expected_job_id:
        for cand in candidates:
            if cand.get("job_id") == expected_job_id:
                return cand
    return candidates[0]


def _read_full_transcript_content(full_path: Path, line_idx: int, step_index) -> str | None:
    if not full_path.is_file():
        return None
    try:
        lines = full_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if 0 <= line_idx < len(lines):
        try:
            row = json.loads(lines[line_idx])
            if isinstance(row, dict) and (step_index is None or row.get("step_index") == step_index):
                val = row.get("content")
                if isinstance(val, str):
                    return val
        except ValueError:
            pass
    if step_index is not None:
        for raw_line in reversed(lines):
            if not raw_line.strip():
                continue
            try:
                row = json.loads(raw_line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("step_index") == step_index:
                val = row.get("content")
                if isinstance(val, str):
                    return val
    return None


def _read_transcript_proofread_payload(
    compact_path: Path,
    full_path: Path,
    *,
    expected_job_id: str | None = None,
) -> tuple[dict | None, str]:
    if not compact_path.is_file():
        return None, ""
    try:
        raw_lines = compact_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None, ""

    found_payload = None
    found_model = ""
    for line_idx, raw_line in enumerate(raw_lines):
        if not raw_line.strip():
            continue
        try:
            row = json.loads(raw_line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if row.get("type") != "PLANNER_RESPONSE" or row.get("status") != "DONE":
            continue
        if row.get("tool_calls"):
            continue
        content = row.get("content") or ""
        truncated = row.get("truncated_fields") or ()
        if (isinstance(truncated, list) and "content" in truncated) or (
            "latex_studio_proofread" not in content and full_path.is_file() and "<truncated " in content
        ):
            full_content = _read_full_transcript_content(full_path, line_idx, row.get("step_index"))
            if full_content is not None:
                content = full_content
        payload = _extract_proofread_payload(content, expected_job_id=expected_job_id)
        if payload is not None:
            found_payload = payload
            model_name = row.get("model")
            found_model = model_name if isinstance(model_name, str) and model_name.strip() else "flash_lite"
    return found_payload, found_model


def format_chunks_for_model(data: dict) -> str:
    """Format uncached chunks cleanly for model tool content[0].text (< 42 KB)."""
    packed = data.get("uncached_chunks") or []
    tex_path = data.get("tex_path", "")
    uncached_count = int(data.get("uncached_count", len(packed)))
    cached_chunks = int(data.get("cached_chunks", 0))
    if not packed:
        return (
            f"All {cached_chunks} prose chunk(s) of {tex_path} are already cached "
            "(0 uncached). No proofreading needed."
        )
    header = (
        f"Manuscript: {tex_path}\n"
        f"Showing {len(packed)} of {uncached_count} uncached prose chunk(s) ({cached_chunks} cached).\n"
        "Inspect each numbered chunk below for objective typos, stray/leftover editing words, "
        "duplicate words, unmistakable grammar errors, or unescaped `%`. "
        "Then call `latex_publish_proofread(tex_path=..., issues=[...])` "
        "(chunk hashes are tracked server-side; do NOT copy hashes).\n"
    )
    parts = [header]
    used = len(header.encode("utf-8"))
    for chunk in packed:
        fname = Path(chunk["file"]).name
        block = f"\n[{chunk['chunk_id']} | {fname}:L{chunk['start_line']}]\n{chunk['text']}\n"
        bsize = len(block.encode("utf-8"))
        if len(parts) > 1 and used + bsize > 41_000:
            break
        parts.append(block)
        used += bsize
    return "".join(parts)
