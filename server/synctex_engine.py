"""Index SyncTeX nodes and resolve source text selections."""
from collections import defaultdict
from difflib import SequenceMatcher
import gzip
import hashlib
import os
from pathlib import Path
import re
import subprocess
import unicodedata

from .win_proc import run_tool


_DEFAULT_MATH_MACROS = {
    r"\Rey": r"\textit{Re}",
    r"\Real": r"\mathrm{Re}",
    r"\Imag": r"\mathrm{Im}",
}

_TEX_DISPLAY_ACCENTS = {
    ('"', "a"): "ä", ('"', "o"): "ö", ('"', "u"): "ü", ('"', "e"): "ë", ('"', "i"): "ï",
    ('"', "A"): "Ä", ('"', "O"): "Ö", ('"', "U"): "Ü", ('"', "E"): "Ë", ('"', "I"): "Ï",
    ("'", "a"): "á", ("'", "e"): "é", ("'", "i"): "í", ("'", "o"): "ó", ("'", "u"): "ú",
    ("'", "A"): "Á", ("'", "E"): "É", ("'", "I"): "Í", ("'", "O"): "Ó", ("'", "U"): "Ú",
    ("`", "a"): "à", ("`", "e"): "è", ("`", "i"): "ì", ("`", "o"): "ò", ("`", "u"): "ù",
    ("^", "a"): "â", ("^", "e"): "ê", ("^", "i"): "î", ("^", "o"): "ô", ("^", "u"): "û",
    ("~", "n"): "ñ", ("~", "a"): "ã", ("~", "o"): "õ",
    ("c", "c"): "ç", ("c", "C"): "Ç", ("v", "c"): "č", ("v", "s"): "š", ("v", "z"): "ž",
}

_TEX_ACCENT_CMD_RE = re.compile(
    r"\{\\([\"'`^~=.])\{?([A-Za-z]|\\i|\\j)\}?\}|"
    r"\\([\"'`^~=.])\{?([A-Za-z]|\\i|\\j)\}?|"
    r"\{\\([uvHckrbdt])(?:\s+|\{)([A-Za-z]|\\i|\\j)\}?\}"
    r"|\\([uvHckrbdt])\{([A-Za-z]|\\i|\\j)\}"
)

_TEX_SPECIAL_LETTERS = (
    (re.compile(r"\\i(?![A-Za-z])"), "i"),
    (re.compile(r"\\j(?![A-Za-z])"), "j"),
    (re.compile(r"\\aa(?![A-Za-z])"), "a"),
    (re.compile(r"\\AA(?![A-Za-z])"), "A"),
    (re.compile(r"\\ae(?![A-Za-z])"), "ae"),
    (re.compile(r"\\AE(?![A-Za-z])"), "AE"),
    (re.compile(r"\\oe(?![A-Za-z])"), "oe"),
    (re.compile(r"\\OE(?![A-Za-z])"), "OE"),
    (re.compile(r"\\o(?![A-Za-z])"), "o"),
    (re.compile(r"\\O(?![A-Za-z])"), "O"),
    (re.compile(r"\\l(?![A-Za-z])"), "l"),
    (re.compile(r"\\L(?![A-Za-z])"), "L"),
    (re.compile(r"\\ss(?![A-Za-z])"), "ss"),
)

_SECTION_NUM_PREFIX_RE = re.compile(r"^\s*(?:appendix\s+[a-z]\.?|\d+(?:\.\d+)*\.?)\s+", re.I)
_FLOAT_LABEL_COLON_RE = re.compile(r"^\s*(?:figure|fig\.?|table|tab\.?)\s+[A-Za-z0-9.]+\s*[:.]\s*", re.I)
_FLOAT_LABEL_LOOSE_RE = re.compile(r"^\s*(?:figure|fig\.?|table|tab\.?)\s+[A-Za-z0-9.]+\s+", re.I)
_TRAIL_AFFIL_RE = re.compile(r"(?<=[a-z\u00e0-\u024f])[0-9\u00b9\u00b2\u00b3\u2070-\u2079\u2020\u2021\u00a7]+(?=\s*[,;.]|\s*$|\s+and\b)")
_PDF_HYPHEN_BREAK_RE = re.compile(r"([A-Za-z\u00C0-\u024F])-\s*[\r\n]+\s*([A-Za-z\u00C0-\u024F])")
_CITE_CMD_RE = re.compile(r"^\\(cite[A-Za-z]*)\*?(?:\[[^\]]*\])*\{([^{}]+)\}$")
_ANY_CITE_RE = re.compile(r"\\(cite[A-Za-z]*)\*?(?:\[[^\]]*\])*\{([^{}]+)\}")

_SUPER_SUB_TRANS = str.maketrans({
    "⁰": "0", "¹": "1", "²": "2", "³": "3", "⁴": "4",
    "⁵": "5", "⁶": "6", "⁷": "7", "⁸": "8", "⁹": "9",
    "⁺": "+", "⁻": "-", "⁼": "=", "⁽": "(", "⁾": ")", "ⁿ": "n", "ⁱ": "i",
    "₀": "0", "₁": "1", "₂": "2", "₃": "3", "₄": "4",
    "₅": "5", "₆": "6", "₇": "7", "₈": "8", "₉": "9",
    "₊": "+", "₋": "-", "₌": "=", "₍": "(", "₎": ")",
    "−": "-", "–": "-", "—": "-", "‐": "-", "‑": "-",
})

_UNICODE_MATH_TO_TOKEN = {
    "×": " times ", "⋅": " cdot ", "·": " cdot ", "±": " pm ", "∓": " mp ",
    "≈": " approx ", "∼": " sim ", "≃": " simeq ", "≳": " gtsim ", "≲": " ltsim ",
    "≤": " le ", "⩽": " le ", "≥": " ge ", "⩾": " ge ", "≠": " neq ",
    "→": " to ", "∞": " infty ", "√": " sqrt ", "∝": " propto ",
    "α": " alpha ", "β": " beta ", "γ": " gamma ", "δ": " delta ",
    "ε": " epsilon ", "ϵ": " epsilon ", "ζ": " zeta ", "η": " eta ",
    "θ": " theta ", "ϑ": " theta ", "κ": " kappa ", "λ": " lambda ",
    "μ": " mu ", "ν": " nu ", "ξ": " xi ", "π": " pi ", "ρ": " rho ",
    "σ": " sigma ", "τ": " tau ", "υ": " upsilon ", "φ": " phi ", "ϕ": " phi ",
    "χ": " chi ", "ψ": " psi ", "ω": " omega ",
    "Γ": " gamma ", "Δ": " delta ", "Θ": " theta ", "Λ": " lambda ",
    "Ξ": " xi ", "Π": " pi ", "Σ": " sigma ", "Φ": " phi ", "Ψ": " psi ", "Ω": " omega ",
}

_TEX_MATH_TO_TOKEN = {
    "times": "times", "cdot": "cdot", "pm": "pm", "mp": "mp",
    "approx": "approx", "sim": "sim", "simeq": "simeq",
    "gtrsim": "gtsim", "lesssim": "ltsim",
    "le": "le", "leq": "le", "leqslant": "le",
    "ge": "ge", "geq": "ge", "geqslant": "ge",
    "ne": "neq", "neq": "neq", "to": "to", "rightarrow": "to",
    "infty": "infty", "sqrt": "sqrt", "propto": "propto",
    "alpha": "alpha", "beta": "beta", "gamma": "gamma", "delta": "delta",
    "epsilon": "epsilon", "varepsilon": "epsilon", "zeta": "zeta", "eta": "eta",
    "theta": "theta", "vartheta": "theta", "kappa": "kappa", "lambda": "lambda",
    "mu": "mu", "nu": "nu", "xi": "xi", "pi": "pi", "rho": "rho", "varrho": "rho",
    "sigma": "sigma", "tau": "tau", "upsilon": "upsilon",
    "phi": "phi", "varphi": "phi", "chi": "chi", "psi": "psi", "omega": "omega",
    "Gamma": "gamma", "Delta": "delta", "Theta": "theta", "Lambda": "lambda",
    "Xi": "xi", "Pi": "pi", "Sigma": "sigma", "Phi": "phi", "Psi": "psi", "Omega": "omega",
    "exp": "exp", "log": "log", "ln": "ln", "sin": "sin", "cos": "cos", "tan": "tan",
    "frac": " ",
}


def _tex_accents_to_unicode(text):
    def repl(match):
        groups = match.groups()
        for idx in (0, 2, 4, 6):
            if groups[idx] is not None:
                accent, base = groups[idx], groups[idx + 1]
                base = "i" if base == r"\i" else ("j" if base == r"\j" else base)
                return _TEX_DISPLAY_ACCENTS.get((accent, base), base)
        return match.group(0)

    out = _TEX_ACCENT_CMD_RE.sub(repl, text)
    out = out.replace(r"{\i}", "ı").replace(r"\i", "ı")
    return out


def _fold_tex_accents(text):
    if not text:
        return ""

    def repl(match):
        groups = match.groups()
        for idx in (0, 2, 4, 6):
            if groups[idx] is not None:
                base = groups[idx + 1]
                return "i" if base == r"\i" else ("j" if base == r"\j" else base)
        return match.group(0)

    out = _TEX_ACCENT_CMD_RE.sub(repl, text)
    for pattern, replacement in _TEX_SPECIAL_LETTERS:
        out = pattern.sub(replacement, out)
    out = out.replace("\u0131", "i").replace("\u00df", "ss").replace("\u00ad", "").replace("\u00a0", " ")
    out = unicodedata.normalize("NFKD", out)
    return "".join(ch for ch in out if unicodedata.category(ch) != "Mn")


def _query_variants(query, *, in_float=False):
    if not query:
        return []
    base = query.replace("\u00ad", "").replace("\u00a0", " ").strip()
    if not base:
        return []
    variants = []

    def add(value):
        cleaned = value.strip()
        if cleaned and cleaned not in variants:
            variants.append(cleaned)

    if _PDF_HYPHEN_BREAK_RE.search(base):
        add(_PDF_HYPHEN_BREAK_RE.sub(r"\1-\2", base))
        add(_PDF_HYPHEN_BREAK_RE.sub(r"\1\2", base))
    else:
        add(base)
    for v in list(variants):
        no_float = _FLOAT_LABEL_COLON_RE.sub("", v).strip()
        if no_float and no_float != v:
            add(no_float)
        if in_float:
            no_float_loose = _FLOAT_LABEL_LOOSE_RE.sub("", v).strip()
            if no_float_loose and no_float_loose != v:
                add(no_float_loose)
        no_sec = _SECTION_NUM_PREFIX_RE.sub("", v).strip()
        if no_sec and no_sec != v:
            add(no_sec)
        no_affil = _TRAIL_AFFIL_RE.sub("", v).strip()
        if no_affil and no_affil != v:
            add(no_affil)
    return variants


def normalize(file, root):
    return os.path.normcase(str((Path(root) / file).resolve()))


def plain_text(value, strip_numbers=False):
    value = _fold_tex_accents(value)
    value = re.sub(
        r"\\(?:begin|end|cite\w*|label|ref|eqref|aff|corresp|email|documentclass|usepackage|bibliographystyle|bibliography)\*?(?:\[[^]]*\])*\{[^{}]*\}",
        " ",
        value,
    )
    value = re.sub(r"\\and(?![A-Za-z])", " ", value)
    value = re.sub(r"\\[a-zA-Z@]+\*?", " ", value)
    value = re.sub(r"\bet\s+al\.?(?:\s*\(?\d{4}[a-z]?\)?)?", " ", value, flags=re.I)
    tokens = re.findall(r"[a-zA-Z]{2,}|\w+", value.replace("~", " ").casefold())
    if strip_numbers:
        tokens = [t for t in tokens if not t.isdigit()]
    return " ".join(tokens)


def _key_cite_tokens(key):
    parts = re.findall(r"[a-z]+|\d{4}", _fold_tex_accents(key).lower())
    return " ".join(parts)


def _cite_keys_plain(keys, bib_map=None):
    tokens = []
    for raw_key in keys:
        key = raw_key.strip()
        if not key:
            continue
        entry = bib_map.get(key) if bib_map else None
        if entry and entry.get("search"):
            tokens.append(entry["search"])
        else:
            tokens.append(_key_cite_tokens(key))
    return " ".join(t for t in tokens if t)


def _query_cite_plain(value):
    folded = _fold_tex_accents(value).replace("\u00a0", " ")
    folded = re.sub(r"\bet\s+al\.?", " ", folded, flags=re.I)
    folded = re.sub(r"\b(?:and|&)\b", " ", folded, flags=re.I)
    tokens = re.findall(r"[a-z]{2,}|\d{4}", folded.casefold())
    return " ".join(tokens)


def _expand_cites_for_scoring(text, bib_map=None):
    def repl(match):
        keys = [k.strip() for k in match.group(2).split(",") if k.strip()]
        return " " + _cite_keys_plain(keys, bib_map) + " "
    return _ANY_CITE_RE.sub(repl, text)


def extract_math_macros(full_text):
    macros = dict(_DEFAULT_MATH_MACROS)
    if not full_text:
        return macros
    doc_pos = full_text.find(r"\begin{document}")
    preamble = full_text[:doc_pos] if doc_pos > 0 else full_text[:12000]
    pattern = re.compile(r"\\(?:re|provide)?newcommand\*?\s*(?:\{\s*(\\[A-Za-z@]+)\s*\}|(\\[A-Za-z@]+))\s*")
    i = 0
    n = len(preamble)
    while i < n:
        m = pattern.search(preamble, i)
        if not m:
            break
        name = m.group(1) or m.group(2)
        pos = m.end()
        if pos < n and preamble[pos] == "[":
            # Skip macros with arguments (e.g. \newcommand{\note}[1]{...})
            i = _scan_balanced_group(preamble, pos, "[", "]")
            continue
        if pos < n and preamble[pos] == "{":
            end_pos = _scan_balanced_group(preamble, pos, "{", "}")
            body = preamble[pos + 1:end_pos - 1].strip()
            if body and "#" not in body:
                macros[name] = body
            i = end_pos
        else:
            i = pos + 1
    return macros


def _math_plain(value, macros=None):
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    if macros:
        ordered = sorted(macros.items(), key=lambda kv: len(kv[0]), reverse=True)
        for _ in range(2):
            changed = False
            for name, body in ordered:
                if name in text:
                    new_text = re.sub(re.escape(name) + r"(?![A-Za-z@])", lambda _, b=body: b, text)
                    if new_text != text:
                        text = new_text
                        changed = True
            if not changed:
                break
    text = text.translate(_SUPER_SUB_TRANS)
    for sym, tok in _UNICODE_MATH_TO_TOKEN.items():
        if sym in text:
            text = text.replace(sym, tok)

    def cmd_repl(match):
        cmd = match.group(1)
        if cmd in _TEX_MATH_TO_TOKEN:
            return " " + _TEX_MATH_TO_TOKEN[cmd] + " "
        return " "

    text = re.sub(r"\\([A-Za-z]+)", cmd_repl, text)
    text = re.sub(r"\\[^A-Za-z\s]", " ", text)
    text = re.sub(r"[${}^_\[\]()\\]", " ", text)
    tokens = re.findall(r"\d+\.\d+|\d+|[A-Za-z]+|[=+\-/<>]", text.casefold())
    return " ".join(tokens)


def _looks_like_math_query(text):
    if not text:
        return False
    if any(ch in text for ch in "×⋅·±≈∼≃≳≲≤⩽≥⩾≠→∞√∝⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻₀₁₂₃₄₅₆₇₈₉−=<>"):
        return True
    if any(ch in _UNICODE_MATH_TO_TOKEN for ch in text):
        return True
    if re.search(r"\d+(?:\.\d+)?\s*(?:x|\*|/|\\times)\s*\d+", text, re.I):
        return True
    if re.search(r"\b10\s*[-−]\s*\d+\b", text):
        return True
    return False


def _extract_bib_surname(author_str):
    cleaned = _tex_accents_to_unicode(author_str)
    cleaned = re.sub(r"[{}]", "", cleaned).strip()
    if not cleaned:
        return ""
    if "," in cleaned:
        return cleaned.split(",", 1)[0].strip()
    parts = cleaned.split()
    if not parts:
        return ""
    if len(parts) >= 2 and parts[-2].lower() in ("de", "del", "da", "di", "van", "von", "der", "la", "le"):
        return f"{parts[-2]} {parts[-1]}"
    return parts[-1]


def _parse_bib_fields(body):
    fields = {}
    i = 0
    n = len(body)
    field_re = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*")
    while i < n:
        m = field_re.search(body, i)
        if not m:
            break
        key = m.group(1).lower()
        pos = m.end()
        if pos >= n:
            break
        if body[pos] == "{":
            end_pos = _scan_balanced_group(body, pos, "{", "}")
            val = body[pos + 1:end_pos - 1]
            i = end_pos
        elif body[pos] == '"':
            j = pos + 1
            while j < n:
                if body[j] == "\\":
                    j += 2
                    continue
                if body[j] == '"':
                    break
                j += 1
            val = body[pos + 1:j]
            i = j + 1
        else:
            m_val = re.match(r"[^,\r\n}]+", body[pos:])
            val = m_val.group(0).strip() if m_val else ""
            i = pos + (m_val.end() if m_val else 1)
        fields[key] = val.strip()
    return fields


def _split_bib_authors(raw_author):
    authors = []
    depth = 0
    start = 0
    i = 0
    n = len(raw_author)
    while i < n:
        ch = raw_author[i]
        if ch == "{":
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
        elif depth == 0 and raw_author[i:i + 5].lower() == " and " and (i == 0 or raw_author[i - 1] != "\\"):
            authors.append(raw_author[start:i].strip())
            start = i + 5
            i += 5
            continue
        i += 1
    tail = raw_author[start:].strip()
    if tail:
        authors.append(tail)
    return authors


def parse_bib_database(source_root, directory=None):
    entries = {}
    bib_files = []
    try:
        root = Path(source_root)
        if root.is_dir():
            bib_files.extend(sorted(root.glob("*.bib")))
    except OSError:
        pass
    entry_head_re = re.compile(r"@([A-Za-z]+)\s*\{\s*([^,\s{}]+)\s*,")
    for bib_path in bib_files[:12]:
        try:
            text, _ = decode_source(bib_path.read_bytes())
        except OSError:
            continue
        pos = 0
        n = len(text)
        while pos < n:
            m = entry_head_re.search(text, pos)
            if not m:
                break
            entry_type = m.group(1).lower()
            key = m.group(2).strip()
            open_brace = text.find("{", m.start())
            end_brace = _scan_balanced_group(text, open_brace, "{", "}")
            pos = end_brace
            if entry_type in ("comment", "preamble", "string") or not key:
                continue
            fields = _parse_bib_fields(text[m.end():end_brace - 1])
            raw_author = fields.get("author") or fields.get("editor") or ""
            surnames = [s for s in (_extract_bib_surname(a) for a in _split_bib_authors(raw_author)) if s]
            year_m = re.search(r"\d{4}", fields.get("year", ""))
            year = year_m.group(0) if year_m else ""
            if len(surnames) == 1:
                author_label = surnames[0]
            elif len(surnames) == 2:
                author_label = f"{surnames[0]} & {surnames[1]}"
            elif len(surnames) >= 3:
                author_label = f"{surnames[0]} et al."
            else:
                author_label = key
            label = f"{author_label} ({year})" if year else author_label
            raw_title = _tex_accents_to_unicode(fields.get("title", ""))
            title = " ".join(re.sub(r"[{}]", "", raw_title).split())[:140]
            search_surnames = surnames[:2] if len(surnames) <= 2 else surnames[:1]
            search_parts = [_fold_tex_accents(s).casefold() for s in search_surnames]
            if year:
                search_parts.append(year)
            search = " ".join(re.findall(r"[a-z]{2,}|\d{4}", " ".join(search_parts))) or _key_cite_tokens(key)
            entries[key] = {
                "key": key,
                "label": label,
                "title": title,
                "search": search,
            }

    if directory is not None:
        try:
            bbl_dir = Path(directory)
            if bbl_dir.is_dir():
                bbl_re = re.compile(r"\\bibitem\s*(?:\[([^\]]+)\])?\s*\{([^{}]+)\}")
                for bbl_path in sorted(bbl_dir.glob("*.bbl"))[:4]:
                    try:
                        text, _ = decode_source(bbl_path.read_bytes())
                    except OSError:
                        continue
                    for bm in bbl_re.finditer(text):
                        opt, key = (bm.group(1) or "").strip(), bm.group(2).strip()
                        if not key or key in entries:
                            continue
                        clean_opt = " ".join(_tex_accents_to_unicode(re.sub(r"[{}]", "", opt)).split())
                        label = clean_opt or key
                        search = _query_cite_plain(clean_opt) if clean_opt else _key_cite_tokens(key)
                        entries[key] = {"key": key, "label": label, "title": "", "search": search}
        except OSError:
            pass
    return entries


_ABBREV_RE = re.compile(r"(?:e\.g|i\.e|cf|vs|fig|figs|eq|eqs|tab|sec|al|approx|ca)\.$", re.I)


def is_content_source(file_path):
    p = Path(file_path)
    if p.suffix.lower() not in (".tex", ".ltx", ".bib", ".bbl"):
        return False
    norm_file = os.path.normcase(str(p))
    return "miktex" not in norm_file and "texlive" not in norm_file


def decode_source(raw):
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"


def split_tex_sentence_spans(text):
    sentences = []
    brace_depth = 0
    in_math = False
    start = 0
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
            if brace_depth == 0 and not in_math and i + 1 < n and text[i + 1].isspace():
                prev = i - 1
                while prev > start and text[prev].isspace():
                    prev -= 1
                if prev >= start and text[prev] in ".!?":
                    prefix = text[max(0, prev - 8):prev + 1]
                    if not _ABBREV_RE.search(prefix):
                        j = i + 1
                        while j < n and text[j].isspace():
                            j += 1
                        if j < n and (text[j].isupper() or text[j] == "\\"):
                            seg = text[start:i + 1].strip()
                            if seg:
                                sentences.append((i + 1 - len(seg), i + 1, seg))
                            start = j
                            i = j
                            continue
        elif ch == "$":
            if i + 1 < n and text[i + 1] == "$":
                i += 2
                continue
            in_math = not in_math
        elif ch in ".!?" and brace_depth == 0 and not in_math:
            if i + 1 < n and text[i + 1].isspace():
                prefix = text[max(0, i - 8):i + 1]
                if not _ABBREV_RE.search(prefix):
                    j = i + 1
                    while j < n and text[j].isspace():
                        j += 1
                    seg = text[start:i + 1].strip()
                    if seg:
                        sentences.append((i + 1 - len(seg), i + 1, seg))
                    start = j
                    i = j
                    continue
        i += 1
    tail = text[start:].strip()
    if tail:
        tail_start = len(text) - len(text[start:].lstrip())
        sentences.append((tail_start, tail_start + len(tail), tail))
    return sentences


def split_tex_sentences(text):
    return [sentence for _, _, sentence in split_tex_sentence_spans(text)]


_BLOCK_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
    "tabular", "tabular*", "figure", "figure*", "table", "table*",
}
_PROSE_ENVS = {
    "abstract", "keywords", "itemize", "enumerate", "description",
    "quote", "quotation", "center", "flushleft", "flushright",
    "minipage", "verse",
}
_UNWRAP_TEXT_CMDS = {
    "title", "subtitle", "shorttitle", "author", "shortauthor",
    "affiliation", "affil", "address", "corresp",
    "part", "chapter", "section", "subsection", "subsubsection",
    "paragraph", "subparagraph", "caption", "backsection",
    "emph", "textit", "textbf", "textrm", "textsc", "textsf", "texttt",
    "text", "underline", "note", "footnote",
}
_SECTION_CMDS = {
    "part", "chapter", "section", "subsection", "subsubsection",
    "paragraph", "subparagraph",
}
_PREAMBLE_META_CMD_RE = re.compile(
    r"\\(?:title|subtitle|shorttitle|author|shortauthor|affiliation|affil|address|date|corresp)\*?(?:\[[^\]]*\])?\s*\{"
)
_BRACED_EXPAND_CMD_RE = re.compile(
    r"\\(?:title|subtitle|shorttitle|author|shortauthor|affiliation|affil|address|"
    r"part|chapter|section|subsection|subsubsection|paragraph|subparagraph|caption|footnote|backsection)\*?"
    r"(?:\[[^\]]*\])?\s*\{"
)
_MATH_ONLY_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
}
_FLOAT_ENVS = {"figure", "figure*", "table", "table*", "tabular", "tabular*"}
_INLINE_STYLE_CMDS = {
    "emph", "textit", "textbf", "textrm", "textsc", "textsf", "texttt",
    "text", "underline",
}
_FLOAT_SKIP_CMDS = {
    "includegraphics", "renewcommand", "setlength", "hline",
    "toprule", "midrule", "bottomrule", "cline", "multicolumn", "multirow",
}
_NON_PROSE_META_CMDS = {
    "aff", "corresp", "email", "label", "ref", "eqref", "pageref",
    "and", "thanks", "orcid", "fnref", "fntext", "maketitle",
    "centering", "raggedright", "raggedleft", "noindent", "item",
    "vspace", "hspace", "smallskip", "medskip", "bigskip", "index",
}
_ENV_BEGIN_RE = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
_ENV_END_RE = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")
_PROSE_ENV_WRAP_RE = re.compile(
    r"^\s*\\begin\s*\{([a-zA-Z*]+)\}(?:\[[^\]]*\])?\s*([\s\S]*?)\s*\\end\s*\{\1\}\s*$"
)
_EQUATION_ENV_RE = re.compile(
    r"^(\\begin\s*\{equation\*?\})([\s\S]*?)(\\end\s*\{equation\*?\})$"
)


def _strip_tex_comment(line):
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return line[:i]
        i += 1
    return line


def _brace_delta(line):
    row = _strip_tex_comment(line)
    depth = 0
    min_depth = 0
    i = 0
    n = len(row)
    while i < n:
        ch = row[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < min_depth:
                min_depth = depth
        i += 1
    return depth, min_depth


def _has_non_prose_env(text):
    return any(m.group(1) not in _PROSE_ENVS for m in _ENV_BEGIN_RE.finditer(text))


def _has_math_only_env(text):
    return any(m.group(1) in _MATH_ONLY_ENVS for m in _ENV_BEGIN_RE.finditer(text))


def _is_float_block(text):
    return "\\includegraphics" in text or any(m.group(1) in _FLOAT_ENVS for m in _ENV_BEGIN_RE.finditer(text))


def _is_brace_balanced(text):
    depth = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def expand_tex_construct(lines, start, end):
    n = len(lines)
    if not n:
        return start, end
    start = max(1, min(start, n))
    end = max(start, min(end, n))
    # 1. If landed on blank/comment-only line, step outward to nearest non-empty line
    while start > 1 and not lines[start - 1].strip():
        start -= 1
    while end < n and not lines[end - 1].strip():
        end += 1

    # 2. Check if [start..end] sits inside or on the boundary of a math/figure/table block (<= 35 lines)
    search_up = max(0, start - 30)
    open_env = None
    open_line = None
    for idx in range(search_up, end):
        row = _strip_tex_comment(lines[idx])
        for m in _ENV_BEGIN_RE.finditer(row):
            if m.group(1) in _BLOCK_ENVS:
                open_env = m.group(1)
                open_line = idx + 1
        for m in _ENV_END_RE.finditer(row):
            if m.group(1) == open_env and (idx + 1) < start:
                open_env = None
                open_line = None

    if open_env and open_line is not None:
        close_line = None
        for idx in range(max(open_line - 1, start - 1), min(n, open_line + 35)):
            row = _strip_tex_comment(lines[idx])
            if any(m.group(1) == open_env for m in _ENV_END_RE.finditer(row)):
                close_line = idx + 1
                break
        if close_line is not None and open_line <= end and close_line >= start:
            start = min(start, open_line)
            end = max(end, close_line)

    # 3. Expand multi-line braced commands (\author{...}, \title{...}, \affiliation{...}, \section{...}, \caption{...})
    # Check upward up to 15 lines if start sits inside an unclosed braced command
    scan_up_start = max(0, start - 15)
    running_depth = 0
    cmd_start_line = None
    for idx in range(start - 2, scan_up_start - 1, -1):
        row = _strip_tex_comment(lines[idx])
        if not row.strip():
            break
        if _ENV_BEGIN_RE.search(row) or _ENV_END_RE.search(row):
            break
        delta, _ = _brace_delta(row)
        running_depth += delta
        if running_depth > 0 and _BRACED_EXPAND_CMD_RE.search(row):
            cmd_start_line = idx + 1
            break
    if cmd_start_line is not None:
        start = min(start, cmd_start_line)

    # Now balance braces downward from start (up to 15 lines) when start..end begins a braced command
    head_block = "\n".join(_strip_tex_comment(lines[i]) for i in range(start - 1, end))
    if _BRACED_EXPAND_CMD_RE.search(head_block):
        cum_depth = 0
        for idx in range(start - 1, end):
            d, _ = _brace_delta(lines[idx])
            cum_depth += d
        if cum_depth > 0:
            limit_end = min(n, start + 15)
            for idx in range(end, limit_end):
                d, _ = _brace_delta(lines[idx])
                cum_depth += d
                end = idx + 1
                if cum_depth <= 0:
                    break
    return start, end


def slice_focused_tex(lines, start, end, selected_text):
    full_text = "\n".join(lines)
    line_offsets = [0, *(match.end() for match in re.finditer("\n", full_text))]
    snippet, before, after, _, _ = slice_focused_tex_span(full_text, line_offsets, start, end, selected_text)
    return snippet, before, after


def slice_focused_tex_span(full_text, line_offsets, start, end, selected_text, *, bib_map=None, macros=None):
    def line_end(line):
        if line >= len(line_offsets):
            return len(full_text)
        offset = line_offsets[line] - 1
        return offset - 1 if offset and full_text[offset - 1] == "\r" else offset

    block_char_start = line_offsets[start - 1]
    block_char_end = line_end(end)
    raw_block = full_text[block_char_start:block_char_end]
    default_before = full_text[line_offsets[max(0, start - 3)]:line_end(start - 1)][:300] if start > 1 else ""
    default_after = full_text[line_offsets[end]:line_end(end + 2)][:300] if end < len(line_offsets) else ""
    whole = raw_block, default_before, default_after, block_char_start, block_char_end
    if (
        not selected_text
        or not selected_text.strip()
        or len(raw_block) <= 220
        or _has_math_only_env(raw_block)
        or _is_float_block(raw_block)
    ):
        return whole

    # Unwrap outer prose environment (\begin{abstract}...\end{abstract}) so sentences don't absorb tags
    work_block = raw_block
    work_offset = block_char_start
    env_m = _PROSE_ENV_WRAP_RE.match(raw_block)
    if env_m and env_m.group(1) in _PROSE_ENVS:
        work_offset = block_char_start + env_m.start(2)
        work_block = env_m.group(2)

    sentences = split_tex_sentence_spans(work_block)
    if len(sentences) <= 1:
        return whole

    variants = _query_variants(selected_text, in_float="\\caption" in raw_block)
    q_word_lists = []
    for v in variants:
        w = plain_text(v, strip_numbers=True).split()
        if w and w not in q_word_lists:
            q_word_lists.append(w)
    q_cite_str = _query_cite_plain(selected_text)
    q_cite_words = q_cite_str.split()
    q_math_str = _math_plain(selected_text, macros) if _looks_like_math_query(selected_text) else ""
    q_math_tokens = q_math_str.split()

    if not q_word_lists and not q_cite_words and not q_math_tokens:
        return whole

    scored = []
    for _, _, sent in sentences:
        sent_score = 0.0
        s_plain = plain_text(sent, strip_numbers=True)
        s_words = s_plain.split()
        s_bigrams = {f"{s_words[k]} {s_words[k + 1]}" for k in range(len(s_words) - 1)}
        for q_words in q_word_lists:
            q_set = set(q_words)
            q_bigrams = {f"{q_words[k]} {q_words[k + 1]}" for k in range(len(q_words) - 1)}
            bigram_hits = len(q_bigrams & s_bigrams)
            word_hits = sum(1 for w in s_words if w in q_set and len(w) >= 3)
            if len(q_words) == 1 and q_words[0] in s_words:
                word_hits = max(word_hits, 2)
            # Partial edge-word credit (e.g. "gth between the" inside "length between the")
            q_joined = " ".join(q_words)
            if len(q_words) >= 2 and len(q_joined) >= 6 and q_joined in s_plain:
                bigram_hits += len(q_words)
            elif len(q_words) >= 2:
                first_q, last_q = q_words[0], q_words[-1]
                if len(first_q) >= 2 and first_q not in s_words:
                    for k, sw in enumerate(s_words):
                        if sw.endswith(first_q):
                            word_hits += 1
                            if k + 1 < len(s_words) and s_words[k + 1] == q_words[1]:
                                bigram_hits += 1
                            break
                if len(last_q) >= 2 and last_q not in s_words:
                    for k, sw in enumerate(s_words):
                        if sw.startswith(last_q):
                            word_hits += 1
                            if k > 0 and s_words[k - 1] == q_words[-2]:
                                bigram_hits += 1
                            break
            sent_score = max(sent_score, bigram_hits * 2.5 + word_hits * 0.6)

        if q_cite_words and _ANY_CITE_RE.search(sent):
            best_cite = 0.0
            for cm in _ANY_CITE_RE.finditer(sent):
                keys = [k.strip() for k in cm.group(2).split(",") if k.strip()]
                c_plain = _cite_keys_plain(keys, bib_map)
                if not c_plain:
                    continue
                ratio = SequenceMatcher(None, q_cite_str, c_plain, autojunk=False).ratio()
                if ratio >= 0.80:
                    best_cite = max(best_cite, 4.0 * ratio)
                else:
                    c_set = set(c_plain.split())
                    overlap = sum(1 for w in q_cite_words if w in c_set)
                    if overlap == len(q_cite_words):
                        best_cite = max(best_cite, 2.5)
                    elif overlap >= 1:
                        best_cite = max(best_cite, overlap * 0.8)
            sent_score += best_cite

        if q_math_tokens:
            best_math = 0.0
            for ms, me, mk in _top_level_atoms(sent):
                if mk == "math":
                    m_plain = _math_plain(sent[ms:me], macros)
                    if m_plain:
                        ratio = SequenceMatcher(None, q_math_str, m_plain, autojunk=False).ratio()
                        if ratio >= 0.82:
                            best_math = max(best_math, 5.0 * ratio)
            sent_score = max(sent_score, best_math)
        scored.append(sent_score)

    best_idx = max(range(len(scored)), key=lambda k: scored[k])
    if scored[best_idx] < 1.1:
        return whole

    threshold = max(1.2, scored[best_idx] * 0.55 if scored[best_idx] >= 3.0 else scored[best_idx] * 0.28)
    hit_indices = [k for k, sc in enumerate(scored) if sc >= threshold]
    s_first, s_last = min(hit_indices), max(hit_indices)
    max_q_len = max((len(qw) for qw in q_word_lists), default=len(q_cite_words))
    # Prevent accidental span across distant coincidental words unless selection itself is long
    if s_last - s_first > max(2, max_q_len // 10 + 1):
        s_first = s_last = best_idx
        while s_first > 0 and scored[s_first - 1] >= threshold:
            s_first -= 1
        while s_last + 1 < len(scored) and scored[s_last + 1] >= threshold:
            s_last += 1

    if s_first == 0 and s_last == len(sentences) - 1 and work_offset == block_char_start:
        return whole
    span_start = work_offset + sentences[s_first][0]
    span_end = work_offset + sentences[s_last][1]
    ctx_before = sentences[s_first - 1][2] if s_first > 0 else default_before
    ctx_after = sentences[s_last + 1][2] if s_last + 1 < len(sentences) else default_after
    return full_text[span_start:span_end], ctx_before, ctx_after, span_start, span_end


def _scan_balanced_group(text, pos, open_ch="{", close_ch="}"):
    depth = 1
    i = pos + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return n


def _scan_math_end(text, pos, closing):
    i = pos
    n = len(text)
    while i < n:
        if text.startswith(closing, i):
            return i + len(closing)
        if text[i] == "\\":
            i += 2
        elif text[i] == "%":
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
        else:
            i += 1
    return n


_WORD_ATOM_RE = re.compile(
    r"(?:[A-Za-z0-9\u00C0-\u024F\u4e00-\u9fff''-]|"
    r"\\[\"'`^~=.](?:\{[A-Za-z]\}|[A-Za-z])|"
    r"\{\\[\"'`^~=.](?:\{[A-Za-z]\}|[A-Za-z])\})+"
)
_CMD_HEAD_RE = re.compile(r"\\[A-Za-z@]+\*?|\\.")
_CMD_NAME_RE = re.compile(r"^\\([A-Za-z@]+)\*?")


def _parse_unwrap_cmd(piece):
    m = _CMD_NAME_RE.match(piece)
    if not m:
        return None
    cmd_name = m.group(1)
    if cmd_name not in _UNWRAP_TEXT_CMDS:
        return None
    n = len(piece)
    j = m.end()
    while j < n:
        while j < n and piece[j] in " \t\r\n":
            j += 1
        if j < n and piece[j] == "[":
            j = _scan_balanced_group(piece, j, "[", "]")
        else:
            break
    if j < n and piece[j] == "{":
        end_grp = _scan_balanced_group(piece, j, "{", "}")
        if end_grp == n and piece[end_grp - 1] == "}":
            return cmd_name, j + 1, end_grp - 1
    return None


def _top_level_atoms(text):
    atoms = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace() or ch == "~":
            j = i + 1
            while j < n and (text[j].isspace() or text[j] == "~"):
                j += 1
            atoms.append((i, j, "space"))
            i = j
        elif ch == "%":
            nl = text.find("\n", i)
            j = n if nl < 0 else nl + 1
            atoms.append((i, j, "comment"))
            i = j
        elif text.startswith("$$", i):
            j = _scan_math_end(text, i + 2, "$$")
            atoms.append((i, j, "math"))
            i = j
        elif ch == "$":
            j = _scan_math_end(text, i + 1, "$")
            atoms.append((i, j, "math"))
            i = j
        elif text.startswith((r"\(", r"\["), i):
            closing = r"\)" if text.startswith(r"\(", i) else r"\]"
            j = _scan_math_end(text, i + 2, closing)
            atoms.append((i, j, "math"))
            i = j
        elif (
            (ch == "\\" and i + 1 < n and text[i + 1] in "\"'`^~=.")
            or (ch == "{" and i + 2 < n and text[i + 1] == "\\" and text[i + 2] in "\"'`^~=.")
        ) and (wm := _WORD_ATOM_RE.match(text, i)):
            atoms.append((i, wm.end(), "word"))
            i = wm.end()
        elif ch == "\\":
            m = _CMD_HEAD_RE.match(text, i)
            j = m.end() if m else i + 2
            while j < n:
                k = j
                while k < n and text[k] in " \t":
                    k += 1
                if k < n and text[k] in "{[":
                    close_ch = "}" if text[k] == "{" else "]"
                    end_grp = _scan_balanced_group(text, k, text[k], close_ch)
                    j = end_grp
                else:
                    break
            atoms.append((i, j, "cmd"))
            i = j
        elif ch == "{":
            j = _scan_balanced_group(text, i, "{", "}")
            atoms.append((i, j, "group"))
            i = j
        else:
            wm = _WORD_ATOM_RE.match(text, i)
            if wm:
                atoms.append((i, wm.end(), "word"))
                i = wm.end()
            else:
                atoms.append((i, i + 1, "punct"))
                i += 1
    return atoms


def _atom_plain(piece, kind, bib_map=None, macros=None):
    if kind == "math":
        return plain_text(piece, strip_numbers=False)
    if kind == "cmd":
        cm = _CITE_CMD_RE.match(piece)
        if cm:
            keys = [k.strip() for k in cm.group(2).split(",") if k.strip()]
            return _cite_keys_plain(keys, bib_map)
        m = _CMD_NAME_RE.match(piece)
        if m:
            cmd = m.group(1)
            if cmd in ("begin", "end"):
                return ""
            if cmd in _NON_PROSE_META_CMDS:
                return ""
            parsed = _parse_unwrap_cmd(piece)
            if parsed:
                _, inner_s, inner_e = parsed
                return plain_text(piece[inner_s:inner_e], strip_numbers=False)
    return plain_text(piece, strip_numbers=False)


def _collect_flat_atoms(text, *, base=0, cell_counter=None, enclosing_inline=None, depth=0):
    """Recursively collect offset-preserving atoms inside text-bearing commands, groups, and floats."""
    if cell_counter is None:
        cell_counter = [0]
    if depth > 8:
        return []
    out = []
    for s, e, k in _top_level_atoms(text):
        if k in ("space", "comment"):
            continue
        abs_s, abs_e = base + s, base + e
        piece = text[s:e]
        if k == "punct":
            if piece == "&":
                cell_counter[0] += 1
                continue
            out.append((abs_s, abs_e, "punct", cell_counter[0], enclosing_inline))
        elif k == "cmd":
            if piece.startswith(r"\\"):
                cell_counter[0] += 1
                continue
            if _CITE_CMD_RE.match(piece):
                out.append((abs_s, abs_e, "cmd", cell_counter[0], enclosing_inline))
                continue
            m = _CMD_NAME_RE.match(piece)
            cmd = m.group(1) if m else ""
            if cmd in ("begin", "end"):
                cell_counter[0] += 1
                continue
            if cmd in _NON_PROSE_META_CMDS or cmd in _FLOAT_SKIP_CMDS:
                continue
            parsed = _parse_unwrap_cmd(piece)
            if parsed:
                cmd_name, in_s, in_e = parsed
                if cmd_name in _INLINE_STYLE_CMDS:
                    inner_enclosing = enclosing_inline or (abs_s, abs_e)
                    out.extend(_collect_flat_atoms(
                        piece[in_s:in_e],
                        base=abs_s + in_s,
                        cell_counter=cell_counter,
                        enclosing_inline=inner_enclosing,
                        depth=depth + 1,
                    ))
                else:
                    cell_counter[0] += 1
                    out.extend(_collect_flat_atoms(
                        piece[in_s:in_e],
                        base=abs_s + in_s,
                        cell_counter=cell_counter,
                        enclosing_inline=None,
                        depth=depth + 1,
                    ))
                    cell_counter[0] += 1
                continue
            out.append((abs_s, abs_e, "cmd", cell_counter[0], enclosing_inline))
        elif k == "group" and len(piece) >= 2:
            inner_enclosing = enclosing_inline or (abs_s, abs_e)
            out.extend(_collect_flat_atoms(
                piece[1:-1],
                base=abs_s + 1,
                cell_counter=cell_counter,
                enclosing_inline=inner_enclosing,
                depth=depth + 1,
            ))
        else:
            out.append((abs_s, abs_e, k, cell_counter[0], enclosing_inline))
    return out


def _balance_span_with_inline(snippet, b_start, b_end, start_inline, end_inline):
    if _is_brace_balanced(snippet[b_start:b_end]):
        return b_start, b_end
    cand_s, cand_e = b_start, b_end
    if start_inline and start_inline[0] <= cand_s and start_inline[1] <= cand_e:
        cand_s = start_inline[0]
    if end_inline and end_inline[0] >= cand_s and end_inline[1] >= cand_e:
        cand_e = end_inline[1]
    if _is_brace_balanced(snippet[cand_s:cand_e]):
        return cand_s, cand_e
    if start_inline and end_inline and start_inline == end_inline and _is_brace_balanced(snippet[start_inline[0]:start_inline[1]]):
        return start_inline
    return None


def _match_single_math(snippet, atoms, selected_text, macros=None):
    math_atoms = [(a[0], a[1]) for a in atoms if a[2] == "math"]
    if not math_atoms:
        return None
    q_math = _math_plain(selected_text, macros)
    if not q_math:
        return None
    q_compact = q_math.replace(" ", "")
    scored = []
    for s, e in math_atoms:
        cand = _math_plain(snippet[s:e], macros)
        if not cand:
            continue
        ratio = SequenceMatcher(None, q_math, cand, autojunk=False).ratio()
        c_compact = cand.replace(" ", "")
        if q_compact and q_compact == c_compact:
            ratio = 1.0
        elif q_compact and c_compact:
            ratio = max(ratio, SequenceMatcher(None, q_compact, c_compact, autojunk=False).ratio() * 0.96)
        if ratio >= 0.85:
            scored.append((round(ratio, 4), s, e))
    if not scored:
        return None
    scored.sort(reverse=True)
    best_r, bs, be = scored[0]
    if len(scored) > 1 and scored[1][0] >= best_r - 0.015:
        return None
    return bs, be


def _match_single_citation(snippet, atoms, selected_text, bib_map=None):
    cite_atoms = []
    for a in atoms:
        s, e, k = a[0], a[1], a[2]
        if k == "cmd":
            cm = _CITE_CMD_RE.match(snippet[s:e])
            if cm:
                keys = [key.strip() for key in cm.group(2).split(",") if key.strip()]
                cite_atoms.append((s, e, keys))
    if not cite_atoms:
        return None
    q_cite = _query_cite_plain(selected_text)
    if not q_cite:
        return None
    # Guard against matching a long prose phrase to a single citation atom
    if len(q_cite.split()) > 6:
        return None
    scored = []
    for s, e, keys in cite_atoms:
        cand = _cite_keys_plain(keys, bib_map)
        if not cand:
            continue
        ratio = SequenceMatcher(None, q_cite, cand, autojunk=False).ratio()
        if ratio >= 0.82:
            scored.append((round(ratio, 4), -len(keys), s, e))
    if not scored:
        return None
    scored.sort(reverse=True)
    best_r, best_nk, bs, be = scored[0]
    if len(scored) > 1 and scored[1][0] >= best_r - 0.015 and scored[1][1] == best_nk:
        return None
    return bs, be


def narrow_phrase_span(snippet, selected_text, *, bib_map=None, macros=None, _depth=0):
    if not snippet or not selected_text or not selected_text.strip() or _has_math_only_env(snippet) or _depth > 6:
        return 0, len(snippet)

    # 1. Unwrap outer prose environment (\begin{keywords}...\end{keywords}, \begin{abstract}...\end{abstract})
    env_m = _PROSE_ENV_WRAP_RE.match(snippet)
    if env_m and env_m.group(1) in _PROSE_ENVS:
        inner_s, inner_e = env_m.start(2), env_m.end(2)
        sub_s, sub_e = narrow_phrase_span(
            snippet[inner_s:inner_e], selected_text, bib_map=bib_map, macros=macros, _depth=_depth + 1
        )
        return inner_s + sub_s, inner_s + sub_e

    atoms = _top_level_atoms(snippet)
    non_ws = [(s, e, k) for s, e, k in atoms if k not in ("space", "comment")]

    # 2. If the only substantive top-level atom is a text-bearing command (ignoring trailing \label{...} / metadata),
    #    unwrap its argument and recurse so \title{...}, \author{...}, \section{...}\label{...}, \emph{...}
    #    never leak wrapper commands into phrase_tex!
    substantive = []
    for s, e, k in non_ws:
        if k == "cmd":
            m_name = _CMD_NAME_RE.match(snippet[s:e])
            if m_name and m_name.group(1) in _NON_PROSE_META_CMDS:
                continue
        substantive.append((s, e, k))
    if len(substantive) == 1 and substantive[0][2] == "cmd":
        cs, ce, _ = substantive[0]
        parsed = _parse_unwrap_cmd(snippet[cs:ce])
        if parsed:
            cmd_name, inner_rel_s, inner_rel_e = parsed
            inner_s, inner_e = cs + inner_rel_s, cs + inner_rel_e
            inner_text = snippet[inner_s:inner_e]
            adj_query = selected_text
            if cmd_name in _SECTION_CMDS:
                stripped_sec = _SECTION_NUM_PREFIX_RE.sub("", selected_text.strip())
                if stripped_sec:
                    adj_query = stripped_sec
            sub_s, sub_e = narrow_phrase_span(
                inner_text, adj_query, bib_map=bib_map, macros=macros, _depth=_depth + 1
            )
            return inner_s + sub_s, inner_s + sub_e

    # Collect recursive offset-preserving flat atoms across \note{...}, \caption{...}, \emph{...}, floats, and tables
    flat_atoms = _collect_flat_atoms(snippet)
    if not flat_atoms:
        return 0, len(snippet)

    # 3. Direct single-math or single-citation atom match before general prose matching
    if _looks_like_math_query(selected_text):
        math_hit = _match_single_math(snippet, flat_atoms, selected_text, macros=macros)
        if math_hit is not None:
            return math_hit

    cite_hit = _match_single_citation(snippet, flat_atoms, selected_text, bib_map=bib_map)
    if cite_hit is not None:
        return cite_hit

    start_map = {a[0]: a for a in flat_atoms}
    end_map = {a[1]: a for a in flat_atoms}
    word_atoms = [a for a in flat_atoms if a[2] == "word"]
    in_float = _is_float_block(snippet) or "\\caption" in snippet

    # 4. Exact whitespace/tilde-tolerant match across query variants (including float label & partial edge-word snap)
    variants = _query_variants(selected_text, in_float=in_float)
    for variant in variants:
        parts = variant.split()
        if not parts:
            continue
        pattern = re.compile(r"(?:\s+|~)+".join(re.escape(p) for p in parts))
        exact = []
        for m in pattern.finditer(snippet):
            a_s = start_map.get(m.start())
            a_e = end_map.get(m.end())
            if a_s is not None and a_e is not None and a_s[3] == a_e[3]:
                bal = _balance_span_with_inline(snippet, m.start(), m.end(), a_s[4], a_e[4])
                if bal is not None:
                    exact.append(bal)
        if len(exact) == 1:
            return exact[0]

    # 4b. Partial edge-word exact match (e.g. "gth between the" -> "length between the" inside \note{...})
    for variant in variants:
        parts = variant.split()
        if not parts:
            continue
        if len(parts) == 1 and len(parts[0]) < 4:
            continue
        if len(parts) >= 2 and (len(parts[0]) < 2 or len(parts[-1]) < 2):
            continue
        pattern = re.compile(r"(?:\s+|~)+".join(re.escape(p) for p in parts))
        snapped = []
        for m in pattern.finditer(snippet):
            a_s = start_map.get(m.start())
            snap_s = m.start()
            if a_s is None:
                # Check if m.start() sits inside a word atom (suffix match of that word)
                for wa in word_atoms:
                    if wa[0] < m.start() < wa[1]:
                        a_s = wa
                        snap_s = wa[0]
                        break
            a_e = end_map.get(m.end())
            snap_e = m.end()
            if a_e is None:
                # Check if m.end() sits inside a word atom (prefix match of that word)
                for wa in word_atoms:
                    if wa[0] < m.end() < wa[1]:
                        a_e = wa
                        snap_e = wa[1]
                        break
            if a_s is not None and a_e is not None and a_s[3] == a_e[3]:
                bal = _balance_span_with_inline(snippet, snap_s, snap_e, a_s[4], a_e[4])
                if bal is not None and bal not in snapped:
                    snapped.append(bal)
        if len(snapped) == 1:
            return snapped[0]

    # 5. Also try single math atom even when query lacked obvious Unicode symbols (e.g. "20d" or "Re = 2040")
    math_hit = _match_single_math(snippet, flat_atoms, selected_text, macros=macros)
    if math_hit is not None:
        return math_hit

    # 6. Flat atom-sequence fuzzy matcher (respects cell barriers & brace balance, supports partial edge words)
    content = [
        (s, e, k, _atom_plain(snippet[s:e], k, bib_map=bib_map, macros=macros), cid, inl)
        for s, e, k, cid, inl in flat_atoms
    ]
    if len(content) <= 1:
        if len(content) == 1 and _is_brace_balanced(snippet[content[0][0]:content[0][1]]):
            if _lexical_overlap_score(selected_text, snippet[content[0][0]:content[0][1]], bib_map=bib_map, macros=macros) >= 0.80:
                return content[0][0], content[0][1]
        return 0, len(snippet)

    wanted_forms = []
    for variant in variants:
        w = plain_text(variant, strip_numbers=False)
        if w and w not in wanted_forms:
            wanted_forms.append(w)
        wc = _query_cite_plain(variant)
        if wc and wc not in wanted_forms:
            wanted_forms.append(wc)
    if not wanted_forms:
        return 0, len(snippet)

    candidates = []
    wf_splits = [w.split() for w in wanted_forms]
    q_word_counts = [len(ws) for ws in wf_splits]
    min_q_words = min(q_word_counts)
    max_q_words = max(q_word_counts)
    min_wf_len = min(len(w) for w in wanted_forms)
    max_wf_len = max(len(w) for w in wanted_forms)
    wanted_vocab = {tok for ws in wf_splits for tok in ws}
    wanted_firsts = {ws[0] for ws in wf_splits if ws and len(ws[0]) >= 2}
    wanted_lasts = {ws[-1] for ws in wf_splits if ws and len(ws[-1]) >= 2}
    max_span_atoms = min(len(content), max(16, max_q_words * 2 + 8))
    min_acc_words = max(1, min_q_words - max(3, min_q_words // 3))
    max_acc_words = max_q_words + max(6, max_q_words // 2)

    for i in range(len(content)):
        if not content[i][3]:
            continue
        start_cell = content[i][4]
        acc = []
        acc_words = 0
        acc_len = 0
        has_vocab_hit = False
        for j in range(i, min(len(content), i + max_span_atoms)):
            if content[j][4] != start_cell:
                break
            tok_str = content[j][3]
            if tok_str:
                acc.append(tok_str)
                tok_parts = tok_str.split()
                acc_words += len(tok_parts)
                acc_len += len(tok_str) + (1 if len(acc) > 1 else 0)
                if not has_vocab_hit:
                    if wanted_vocab.intersection(tok_parts):
                        has_vocab_hit = True
                    elif j == i and any(tok_parts[0].endswith(f) for f in wanted_firsts):
                        has_vocab_hit = True
                if acc_words > max_acc_words or acc_len > max(40, int(max_wf_len * 1.75)):
                    break
                if not has_vocab_hit or acc_words < min_acc_words or acc_len < int(min_wf_len * 0.55):
                    continue
                joined = " ".join(acc)
                ratio = 0.0
                for wf, ws in zip(wanted_forms, wf_splits):
                    cmp_joined = joined
                    if len(ws) >= 2:
                        j_words = cmp_joined.split()
                        if j_words and len(ws[0]) >= 2 and j_words[0] != ws[0] and j_words[0].endswith(ws[0]):
                            j_words[0] = ws[0]
                        if j_words and len(ws[-1]) >= 2 and j_words[-1] != ws[-1] and j_words[-1].startswith(ws[-1]):
                            j_words[-1] = ws[-1]
                        cmp_joined = " ".join(j_words)
                    if int(len(wf) * 0.55) <= len(cmp_joined) <= max(20, int(len(wf) * 1.65)):
                        r = SequenceMatcher(None, wf, cmp_joined, autojunk=False).ratio()
                        if r > ratio:
                            ratio = r
                if ratio >= 0.82:
                    bal = _balance_span_with_inline(
                        snippet, content[i][0], content[j][1], content[i][5], content[j][5]
                    )
                    if bal is not None:
                        candidates.append((round(ratio, 3), -(j - i), bal[0], bal[1]))
    if not candidates:
        return 0, len(snippet)
    candidates.sort(reverse=True)
    best_score, best_neg_len, b_start, b_end = candidates[0]
    # Reject if another disjoint phrase has essentially the same top score
    ambiguous = any(
        sc >= best_score - 0.015 and nl == best_neg_len and (cs >= b_end or ce <= b_start)
        for sc, nl, cs, ce in candidates[1:]
    )
    if ambiguous:
        return 0, len(snippet)

    # 7. If the narrowed span is itself a single text-bearing command (e.g. \emph{laminar flow}),
    #    recursively unwrap it so formatting commands stay intact!
    chosen = snippet[b_start:b_end]
    parsed_chosen = _parse_unwrap_cmd(chosen)
    if parsed_chosen:
        _, rel_in_s, rel_in_e = parsed_chosen
        sub_s, sub_e = narrow_phrase_span(
            chosen[rel_in_s:rel_in_e], selected_text, bib_map=bib_map, macros=macros, _depth=_depth + 1
        )
        return b_start + rel_in_s + sub_s, b_start + rel_in_s + sub_e
    return b_start, b_end


def _detect_math_expression(phrase_tex, macros=None):
    trimmed = (phrase_tex or "").strip()
    if not trimmed:
        return None
    eq_m = _EQUATION_ENV_RE.match(trimmed)
    if eq_m:
        return {
            "is_math": True,
            "math_delim": [eq_m.group(1), eq_m.group(3)],
            "math_inner": eq_m.group(2).strip(),
            "math_macros": dict(macros or _DEFAULT_MATH_MACROS),
        }
    atoms = _top_level_atoms(trimmed)
    if len(atoms) == 1 and atoms[0] == (0, len(trimmed), "math"):
        for open_d, close_d in (("$$", "$$"), (r"\[", r"\]"), (r"\(", r"\)"), ("$", "$")):
            if trimmed.startswith(open_d) and trimmed.endswith(close_d) and len(trimmed) > len(open_d) + len(close_d):
                return {
                    "is_math": True,
                    "math_delim": [open_d, close_d],
                    "math_inner": trimmed[len(open_d):-len(close_d)],
                    "math_macros": dict(macros or _DEFAULT_MATH_MACROS),
                }
    return None


def _detect_citation_expression(phrase_tex, bib_map=None):
    trimmed = (phrase_tex or "").strip()
    cm = _CITE_CMD_RE.match(trimmed)
    if not cm:
        return None
    cmd_name = cm.group(1)
    cite_keys = [k.strip() for k in cm.group(2).split(",") if k.strip()]
    available = []
    if bib_map:
        seen = set()
        for k in cite_keys:
            if k in bib_map and k not in seen:
                seen.add(k)
                e = bib_map[k]
                available.append({"key": e["key"], "label": e["label"], "title": e.get("title", "")})
        for k, e in bib_map.items():
            if len(available) >= 60:
                break
            if k not in seen:
                seen.add(k)
                available.append({"key": e["key"], "label": e["label"], "title": e.get("title", "")})
    return {
        "is_citation": True,
        "cite_cmd": cmd_name,
        "cite_keys": cite_keys,
        "available_cites": available,
    }


def _lexical_overlap_score(selected_text, phrase_tex, *, bib_map=None, macros=None):
    if not selected_text or not selected_text.strip() or not phrase_tex:
        return 0.0
    # Build normalized prose + cite + math representations for phrase_tex
    t_plain = plain_text(_expand_cites_for_scoring(phrase_tex, bib_map), strip_numbers=False)
    t_words = t_plain.split()
    t_math = _math_plain(phrase_tex, macros)
    best = 0.0
    for variant in _query_variants(selected_text):
        q_forms = []
        qp = plain_text(variant, strip_numbers=False)
        if qp:
            q_forms.append(qp)
        qc = _query_cite_plain(variant)
        if qc and qc not in q_forms:
            q_forms.append(qc)
        for q in q_forms:
            if not t_words:
                continue
            if " " + q + " " in " " + t_plain + " " or (len(q) >= 6 and q in t_plain):
                return 1.0
            full_r = SequenceMatcher(None, q, t_plain, autojunk=False).ratio()
            best = max(best, full_r)
            q_words = q.split()
            w = len(q_words)
            if w > 0 and len(t_words) >= w:
                q_set = set(q_words)
                min_overlap = max(1, int(w * 0.35))
                for idx in range(len(t_words) - w + 1):
                    win = t_words[idx:idx + w]
                    if len(q_set.intersection(win)) >= min_overlap:
                        win_r = SequenceMatcher(None, q, " ".join(win), autojunk=False).ratio()
                        if win_r > best:
                            best = win_r
                            if best >= 0.99:
                                return best
        if _looks_like_math_query(variant) and t_math:
            qm = _math_plain(variant, macros)
            if qm:
                if qm in t_math or qm.replace(" ", "") in t_math.replace(" ", ""):
                    return 1.0
                best = max(best, SequenceMatcher(None, qm, t_math, autojunk=False).ratio())
    return best


def _locate_text_single(lines, wanted, use_strip, hint=None, *, normalized=None):
    if not wanted:
        return None
    if normalized is None:
        normalized = [plain_text(line, strip_numbers=use_strip) for line in lines]
    words = wanted.split()
    vocabulary = set(words)
    width = len(words)
    max_window = min(20, max(14, width // 4 + 6))
    min_vocab_hits = max(1, int(len(vocabulary) * 0.45))
    best = None
    for start, first in enumerate(normalized):
        if not first:
            continue
        candidate = first
        for end in range(start, min(start + max_window, len(lines))):
            if end != start:
                if not normalized[end]:
                    break
                candidate += " " + normalized[end]
            if " " + wanted + " " in " " + candidate + " ":
                score = 1.0
            elif width >= 2 and len(wanted) >= 6 and wanted in candidate:
                score = 0.98
            elif width > 1 and len(vocabulary.intersection(candidate.split())) >= min_vocab_hits:
                tokens = candidate.split()
                scored_wins = [
                    SequenceMatcher(None, wanted, " ".join(tokens[index:index + width]), autojunk=False).ratio()
                    for index in range(max(1, len(tokens) - width + 1))
                    if len(vocabulary.intersection(tokens[index:index + width])) >= min_vocab_hits
                ]
                score = max(scored_wins) if scored_wins else 0
            else:
                score = 0
            rank = (score, -(end - start), -abs(start + 1 - hint) if hint else -start)
            if best is None or rank > best[0]:
                best = rank, start + 1, end + 1
            if score == 1 or len(candidate) > max(160, 3 * len(wanted)):
                break
    return (*best[1:], best[0][0]) if best and best[0][0] >= 0.76 else None


def _looks_like_citation_query(query):
    if not query or not re.search(r"\b(?:19|20)\d{2}[a-z]?\b", query):
        return False
    q_cite = _query_cite_plain(query)
    words = q_cite.split()
    return 2 <= len(words) <= 6 and any(w.isalpha() for w in words)


def locate_text(lines, query, hint=None, *, bib_map=None, macros=None):
    variants = _query_variants(query)
    if not variants:
        return None
    best = None

    # Citation priority path: preserve author+year tokens and expand \cite* commands so
    # "(Avila et al. 2011)" / "Hof (2023)" match \citep{avila2011} / \citet{hof2023directed}
    # at the SyncTeX hint line rather than matching a bare surname far away.
    if _looks_like_citation_query(query):
        q_cite = _query_cite_plain(query)
        cite_norm = [
            plain_text(_expand_cites_for_scoring(line, bib_map), strip_numbers=False)
            for line in lines
        ]
        c_res = _locate_text_single(lines, q_cite, False, hint, normalized=cite_norm)
        if c_res and c_res[2] >= 0.85:
            return c_res
        if c_res:
            best = c_res

    # Math priority path: when the query looks like a formula ("2.5 × 10−3", "Re ≈ 2040",
    # "δ = d/D ≳ 0.028"), match normalized math atoms directly so plain_text(strip_numbers=True)
    # cannot hijack it onto a stray prose word or preamble \newcommand line.
    if _looks_like_math_query(query):
        q_math = _math_plain(query, macros)
        if q_math:
            q_compact = q_math.replace(" ", "")
            math_best = None
            for idx, line in enumerate(lines):
                if "$" not in line and r"\(" not in line and r"\[" not in line:
                    continue
                for ms, me, mk in _top_level_atoms(line):
                    if mk != "math":
                        continue
                    cand = _math_plain(line[ms:me], macros)
                    if not cand:
                        continue
                    ratio = 1.0 if cand.replace(" ", "") == q_compact else SequenceMatcher(
                        None, q_math, cand, autojunk=False
                    ).ratio()
                    if ratio >= 0.85:
                        rank = (ratio, -abs(idx + 1 - hint) if hint else -idx)
                        if math_best is None or rank > math_best[0]:
                            math_best = (rank, idx + 1, idx + 1, ratio)
            if math_best:
                return (math_best[1], math_best[2], math_best[3])

    norm_cache = {}
    for variant in variants:
        stripped_q = plain_text(variant, strip_numbers=True)
        use_strip = bool(stripped_q)
        wanted = stripped_q or plain_text(variant, strip_numbers=False)
        if not wanted:
            continue
        if use_strip not in norm_cache:
            norm_cache[use_strip] = [plain_text(line, strip_numbers=use_strip) for line in lines]
        res = _locate_text_single(lines, wanted, use_strip, hint, normalized=norm_cache[use_strip])
        if res:
            if best is None or (res[2], -(res[1] - res[0]), -abs(res[0] - hint) if hint else -res[0]) > (
                best[2], -(best[1] - best[0]), -abs(best[0] - hint) if hint else -best[0]
            ):
                best = res
            if res[2] >= 0.999 and hint is not None and abs(res[0] - hint) <= 2:
                return best

    return best


class SyncIndex:
    def __init__(self, tex_path, synctex_path, source_root=None):
        self.tex_path = Path(tex_path)
        self.source_root = Path(source_root) if source_root else self.tex_path.parent
        self.directory = Path(synctex_path).parent
        self.files = {}
        self.by_file = defaultdict(list)
        self.by_source_line = defaultdict(lambda: defaultdict(list))
        self.by_page = defaultdict(list)
        self.tags = defaultdict(list)
        self._bib_cache = None
        self._macros_cache = {}
        try:
            with gzip.open(synctex_path, "rt", encoding="utf-8", errors="replace") as stream:
                self.parse(stream)
        except (OSError, EOFError, ValueError):
            self.by_file.clear()
            self.by_source_line.clear()
            self.by_page.clear()

    def _get_bib_map(self):
        if self._bib_cache is None:
            self._bib_cache = parse_bib_database(self.source_root, self.directory)
        return self._bib_cache

    def _get_macros(self, path, full_text):
        key = os.path.normcase(str(path))
        cached = self._macros_cache.get(key)
        if cached is not None:
            return cached
        macros = dict(_DEFAULT_MATH_MACROS)
        try:
            main_resolved = self.tex_path.resolve()
            if main_resolved != path.resolve() and main_resolved.is_file():
                main_text, _ = decode_source(main_resolved.read_bytes())
                macros.update(extract_math_macros(main_text))
        except OSError:
            pass
        macros.update(extract_math_macros(full_text))
        self._macros_cache[key] = macros
        return macros

    def parse(self, lines):
        unit, magnification, x_offset, y_offset = 1, 1000, 0, 0
        page = None
        stack = []
        node_pattern = re.compile(r"^([\[(xkg$hv])(\d+),(\d+)(?:,\d+)?:([+-]?\d+),([+-]?\d+)(?::([+-]?\d+)(?:,([+-]?\d+),([+-]?\d+))?)?")
        for raw in lines:
            row = raw.rstrip()
            if row.startswith("Input:"):
                _, tag, name = row.split(":", 2)
                if tag.isdigit():
                    file = str((self.source_root / name).resolve())
                    self.files[int(tag)] = file
                    self.tags[os.path.normcase(file)].append(int(tag))
            elif row.startswith("Unit:"):
                unit = int(row.split(":")[1])
            elif row.startswith("Magnification:"):
                magnification = int(row.split(":")[1])
            elif row.startswith("X Offset:"):
                x_offset = int(row.split(":")[1])
            elif row.startswith("Y Offset:"):
                y_offset = int(row.split(":")[1])
            elif row.startswith("{") and row[1:].isdigit():
                page = int(row[1:])
                stack.clear()
            elif row.startswith("}"):
                page = None
            elif page and row in ("]", ")"):
                if stack:
                    stack.pop()
            elif page and (match := node_pattern.match(row)):
                kind, tag, line, x, baseline, width, height, depth = match.groups()
                scale = unit / 65536 * magnification / 1000 * 72 / 72.27
                height = int(height or 0) * scale
                depth = int(depth or 0) * scale
                x = (int(x) + x_offset) * scale
                baseline = (int(baseline) + y_offset) * scale
                width = int(width or 0) * scale
                parent = next((box for box in reversed(stack) if box), None)
                if kind not in "[(" and parent and not height:
                    top, box_height = parent[1], parent[3]
                else:
                    top, box_height = baseline - (height or 12), (height + depth) if height else 12
                rect = [x + min(width, 0), top, abs(width) or 3, box_height]
                if kind in "[(":
                    stack.append(rect)
                file = self.files.get(int(tag))
                if file and int(line) > 0:
                    node = (page, file, int(line), rect, kind)
                    key = os.path.normcase(file)
                    self.by_file[key].append(node)
                    self.by_source_line[key][int(line)].append(node)
                    self.by_page[page].append(node)

    def cli(self, direction, spec):
        try:
            result = run_tool(["synctex", direction, "-d", str(self.directory), *spec],
                              cwd=self.source_root, timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        fields = {}
        for row in result.stdout.decode("utf-8", errors="replace").splitlines():
            if row.startswith("SyncTeX result end"):
                break
            key, separator, value = row.partition(":")
            if separator:
                fields.setdefault(key, value.strip())
        return fields

    def forward(self, file=None, line=None, search_text=None):
        path = normalize(file or self.tex_path, self.source_root)
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines() if search_text or line else []
        match = locate_text(lines, search_text, line) if search_text else None
        if not match and not line:
            return {"page": None, "rects_bp": [], "resolved_line_range": None, "matched_snippet": ""}
        start, end = match[:2] if match else (line, line)
        candidates = [node for node in self.by_file[path] if start <= node[2] <= end]
        if candidates:
            leaves = [node for node in candidates if node[4] not in "[("]
            selected = leaves or [node for node in candidates if node[4] == "("] or candidates
            page = selected[0][0]
            rects = list(dict.fromkeys(tuple(node[3]) for node in selected if node[0] == page))[:100]
        else:
            fields = self.cli("view", ["-i", f"{start}:1:{path}", "-o", str(self.directory / "doc.pdf")])
            page = int(fields["Page"]) if fields.get("Page", "").isdigit() else None
            rects = []
            if page:
                height = float(fields.get("H", 12))
                rects.append([float(fields.get("h", fields.get("x", 0))),
                              float(fields.get("v", fields.get("y", 12))) - height,
                              float(fields.get("W", 3)), height])
        return {"page": page, "rects_bp": [list(rect) for rect in rects], "resolved_line_range": [start, end],
                "matched_snippet": "\n".join(lines[start - 1:end])[:1200]}

    def inverse(self, page, x, y, rect=None, selected_text=""):
        def distance(node):
            left, top, width, height = node[3]
            dx = max(left - x, 0, x - left - width)
            dy = max(top - y, 0, y - top - height)
            vertical_span = abs(top + height / 2 - y)
            vbox_penalty = 1_000_000 if node[4] == "[" else (500 if node[4] == "(" else 0)
            return vbox_penalty + dx * dx + 2 * dy * dy + vertical_span**2 / 4, width * height

        all_nodes = self.by_page[page]
        tex_nodes = [
            node for node in all_nodes
            if is_content_source(node[1]) and Path(node[1]).is_file()
        ]
        existing_nodes = tex_nodes or [node for node in all_nodes if Path(node[1]).is_file()]
        sources = {}
        if existing_nodes:
            nearest = min(existing_nodes, key=distance)
            _, file, start, _, _ = nearest
            end = start
            raw_dist = distance(nearest)[0] % 500
            confidence = 0.9 if raw_dist < 144 else 0.65
            if selected_text:
                for node in existing_nodes:
                    candidate = sources.get(node[1])
                    if candidate is None or distance(node) < distance(candidate):
                        sources[node[1]] = node
            rect_hit = False
            if rect:
                left, top, width, height = rect
                hits = [
                    node[2]
                    for node in existing_nodes
                    if node[1] == file
                    and node[4] not in "[("
                    and node[3][0] + node[3][2] >= left - 2
                    and node[3][0] <= left + width + 2
                    and node[3][1] + node[3][3] >= top - 2
                    and node[3][1] <= top + height + 2
                ]
                if not hits:
                    hits = [
                        node[2]
                        for node in existing_nodes
                        if node[1] == file
                        and node[4] == "("
                        and node[3][3] < 500
                        and node[3][0] + node[3][2] >= left - 2
                        and node[3][0] <= left + width + 2
                        and node[3][1] + node[3][3] >= top - 2
                        and node[3][1] <= top + height + 2
                    ]
                if hits:
                    start, end = min(hits), max(hits)
                    rect_hit = True
                    confidence = max(confidence, 0.92)
        else:
            rect_hit = False
            fields = self.cli("edit", ["-o", f"{page}:{x}:{y}:{self.directory / 'doc.pdf'}"])
            if not fields.get("Input") or not fields.get("Line", "").isdigit():
                raise ValueError("No source location found for this page")
            file = str((self.source_root / fields["Input"]).resolve())
            start = end = int(fields["Line"])
            confidence = 0.75
        path = Path(file)
        raw = path.read_bytes()
        full_text, encoding_used = decode_source(raw)
        lines = [line.removesuffix("\r") for line in full_text.split("\n")]
        bib_map = self._get_bib_map()
        macros = self._get_macros(path, full_text)
        has_selection = bool(selected_text and selected_text.strip())
        is_tall_box = bool(rect and rect[3] > 22 and not has_selection)
        match = (
            locate_text(lines, selected_text, start, bib_map=bib_map, macros=macros)
            if (has_selection and not (rect_hit and is_tall_box))
            else None
        )
        if has_selection and path.suffix.lower() == ".bbl" and (not match or match[2] < 1):
            # Generated bibliography can overlap chapter text; disambiguate nearby source files.
            candidates = sorted(sources.values(), key=distance)
            for _, candidate, nearby_line, _, _ in candidates:
                other = Path(candidate)
                if other == path or other.suffix.lower() not in (".tex", ".ltx", ".bib"):
                    continue
                try:
                    other_raw = other.read_bytes()
                except OSError:
                    continue
                other_text, other_encoding = decode_source(other_raw)
                other_lines = [line.removesuffix("\r") for line in other_text.split("\n")]
                other_macros = self._get_macros(other, other_text)
                refined = locate_text(other_lines, selected_text, nearby_line, bib_map=bib_map, macros=other_macros)
                if refined and (not match or refined[2] > match[2]):
                    path, raw, lines, match = other, other_raw, other_lines, refined
                    full_text, encoding_used, macros = other_text, other_encoding, other_macros
                    if refined[2] == 1:
                        break
        near_maketitle = any(
            "\\maketitle" in lines[idx] or "\\begin{document}" in lines[idx]
            for idx in range(max(0, start - 3), min(len(lines), end + 2))
        )
        near_boilerplate_env = any(
            re.search(r"\\begin\s*\{(?:abstract|keywords)\}", lines[idx])
            for idx in range(max(0, start - 2), min(len(lines), end + 2))
        )
        q_norm_basic = plain_text(selected_text, strip_numbers=True) if has_selection else ""
        is_env_label_query = q_norm_basic in ("key words", "keywords", "abstract")
        accept_match = False
        if match:
            match_line_text = lines[match[0] - 1] if 1 <= match[0] <= len(lines) else ""
            is_preamble_hit = bool(_PREAMBLE_META_CMD_RE.search(match_line_text))
            far_boilerplate = near_boilerplate_env and is_env_label_query and abs(match[0] - start) > 5
            if path.suffix.lower() != Path(file).suffix.lower():
                accept_match = True
            elif not rect_hit or abs(match[0] - start) <= 8:
                accept_match = not far_boilerplate
            elif not far_boilerplate and (match[2] >= 0.80 or near_maketitle or is_preamble_hit):
                if (
                    len(q_norm_basic.split()) >= 2
                    or near_maketitle
                    or is_preamble_hit
                    or _looks_like_math_query(selected_text)
                    or bool(_query_cite_plain(selected_text))
                ):
                    accept_match = True
        if accept_match:
            start, end, confidence = match
        start, end = expand_tex_construct(lines, start, end)
        line_offsets = [0, *(m.end() for m in re.finditer("\n", full_text))]
        eff_selected = "" if (is_tall_box and end > start) else selected_text
        snippet, ctx_before, ctx_after, span_start, span_end = slice_focused_tex_span(
            full_text, line_offsets, start, end, eff_selected, bib_map=bib_map, macros=macros
        )
        rel_p_start, rel_p_end = narrow_phrase_span(
            snippet, eff_selected, bib_map=bib_map, macros=macros
        )
        phrase_start = span_start + rel_p_start
        phrase_end = span_start + rel_p_end
        phrase_tex = full_text[phrase_start:phrase_end]

        math_info = _detect_math_expression(phrase_tex, macros=macros)
        cite_info = _detect_citation_expression(phrase_tex, bib_map=bib_map) if not math_info else None
        if math_info or cite_info:
            stripped_lead = len(phrase_tex) - len(phrase_tex.lstrip())
            stripped_trail = len(phrase_tex) - len(phrase_tex.rstrip())
            if stripped_lead or stripped_trail:
                phrase_start += stripped_lead
                phrase_end -= stripped_trail
                phrase_tex = full_text[phrase_start:phrase_end]

        editable = (
            path.suffix.lower() in (".tex", ".ltx", ".bib")
            and path.resolve().is_relative_to(self.source_root.resolve())
            and is_content_source(path.resolve())
        )
        direct_editable = bool(editable)
        direct_edit_reason = ""
        if has_selection and not math_info and not cite_info:
            overlap = _lexical_overlap_score(selected_text, phrase_tex, bib_map=bib_map, macros=macros)
            if overlap < 0.48:
                direct_editable = False
                direct_edit_reason = "此处由模板自动生成（如栏目标题），无法直接替换"

        result = {
            "file": str(path), "file_uri": path.as_uri(), "line_start": start, "line_end": end,
            "selected_text": selected_text, "tex_snippet": snippet,
            "edit_span": [span_start, span_end],
            "phrase_span": [phrase_start, phrase_end],
            "phrase_tex": phrase_tex,
            "encoding_used": encoding_used,
            "editable": editable,
            "direct_editable": direct_editable,
            "direct_edit_reason": direct_edit_reason,
            "is_math": bool(math_info),
            "is_citation": bool(cite_info),
            "context_before": ctx_before,
            "context_after": ctx_after,
            "source_sha256": hashlib.sha256(raw).hexdigest(), "confidence": confidence,
        }
        if math_info:
            result.update(math_info)
        if cite_info:
            result.update(cite_info)
        return result
