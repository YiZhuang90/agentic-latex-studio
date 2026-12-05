"""Index SyncTeX nodes and resolve source text selections."""
from bisect import bisect_right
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
_REF_CMD_RE = re.compile(r"^\\((?:eq|page|auto|c|C)?ref)\*?\{([^{}]+)\}$")
_ANY_REF_RE = re.compile(r"\\((?:eq|page|auto|c|C)?ref)\*?\{([^{}]+)\}")
_LABEL_CAT_ORDER = {"fig": 0, "tab": 1, "eq": 2, "sec": 3, "other": 4}
_LABEL_CAT_WORDS = {"fig": "figure", "tab": "table", "eq": "equation", "sec": "section", "other": ""}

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
        if len(v) >= 2 and ((v[0] == "[" and v[-1] == "]") or (v[0] == "(" and v[-1] == ")")):
            add(v[1:-1])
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
    value = value.replace("§", " section ")
    value = re.sub(
        r"\\(?:begin|end|cite\w*|label|ref|eqref|pageref|autoref|cref|Cref|aff|corresp|email|documentclass|usepackage|bibliographystyle|bibliography)\*?(?:\[[^]]*\])*\{[^{}]*\}",
        " ",
        value,
    )
    value = re.sub(r"\\S(?![A-Za-z])", " section ", value)
    value = re.sub(r"\\and(?![A-Za-z])", " ", value)
    value = re.sub(r"\\[a-zA-Z@]+\*?", " ", value)
    value = re.sub(r"\bet\s+al\.?(?:\s*\(?\d{4}[a-z]?\)?)?", " ", value, flags=re.I)
    tokens = re.findall(r"[a-zA-Z]{2,}|\w+", value.replace("~", " ").casefold())
    if strip_numbers:
        tokens = [t for t in tokens if not t.isdigit()]
    return " ".join(tokens)


def _expand_refs_for_scoring(text, label_map=None):
    if not text or ("ref{" not in text and r"\S" not in text):
        return text

    def repl(match):
        cmd = match.group(1)
        keys = [k.strip() for k in match.group(2).split(",") if k.strip()]
        parts = []
        for k in keys:
            info = label_map.get(k) if label_map else None
            num = info.get("number", "") if info else ""
            cat_w = _LABEL_CAT_WORDS.get(info.get("category", "other"), "") if (info and cmd in ("autoref", "cref", "Cref")) else ""
            piece = f"{cat_w} {num}".strip() if num else k.split(":")[-1]
            if piece:
                parts.append(piece)
        return " " + " ".join(parts) + " "

    out = _ANY_REF_RE.sub(repl, text)
    out = re.sub(r"\\S(?![A-Za-z])", " section ", out)
    return out


def _clean_aux_group(text):
    cleaned = _tex_accents_to_unicode(text)
    cleaned = re.sub(r"\\(?:textup|textbf|textit|textrm|mathrm|mbox|text)\s*\{([^{}]*)\}", r"\1", cleaned)
    cleaned = re.sub(r"\\[A-Za-z@]+\*?", " ", cleaned)
    cleaned = re.sub(r"[{}]", "", cleaned)
    return " ".join(cleaned.split()).strip()


def _split_top_level_brace_groups(text):
    groups = []
    i = 0
    n = len(text)
    while i < n:
        while i < n and text[i].isspace():
            i += 1
        if i >= n:
            break
        if text[i] == "{":
            end_g = _scan_balanced_group(text, i, "{", "}")
            groups.append(text[i + 1:end_g - 1])
            i = end_g
        else:
            j = i
            while j < n and text[j] != "{":
                j += 1
            tok = text[i:j].strip()
            if tok:
                groups.append(tok)
            i = j
    return groups


def _clean_tex_title_snippet(text, max_len=120):
    s = _tex_accents_to_unicode(text)
    s = re.sub(r"\\(?:label|index|ref|eqref|cite\w*)\*?(?:\[[^\]]*\])*\{[^{}]*\}", "", s)
    s = re.sub(r"\\(?:emph|textit|textbf|textrm|texttt|mathrm|mbox|text|note)\s*\{([^{}]*)\}", r"\1", s)
    s = s.replace("~", " ").replace(r"\,", " ")
    s = re.sub(r"\\[A-Za-z@]+\*?", " ", s)
    s = re.sub(r"[{}]", "", s)
    s = " ".join(s.split()).strip()
    if len(s) > max_len:
        s = s[:max_len - 1].rstrip() + "…"
    return s


_PROJECT_SCAN_SKIP = {"node_modules", "__pycache__", "venv", "build", "builds", "dist", "target", "out"}


def _project_files(root, suffixes):
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d.lower() not in _PROJECT_SCAN_SKIP)
        for name in sorted(names):
            file = Path(directory) / name
            if not name.startswith(".") and file.suffix.lower() in suffixes and file.resolve().is_relative_to(root):
                yield file


def parse_document_labels(source_root, directory=None, *, main_tex=None, active_files=None,
                          project_tex=None, source_overrides=None):
    """Parse \\newlabel entries from .aux and \\label metadata from active project .tex files."""
    aux_info = {}
    aux_files = []
    seen_aux = set()
    for base in (directory, source_root):
        if base is None:
            continue
        try:
            p = Path(base)
            if not p.is_dir():
                continue
            candidates = []
            doc_aux = p / "doc.aux"
            if doc_aux.is_file():
                candidates.append(doc_aux)
            candidates.extend(sorted(p.rglob("*.aux") if base == directory else p.glob("*.aux")))
            for cand in candidates:
                key_p = os.path.normcase(str(cand.resolve()))
                if key_p not in seen_aux:
                    seen_aux.add(key_p)
                    aux_files.append(cand)
            if aux_files and base == directory:
                break
        except OSError:
            continue

    newlabel_re = re.compile(r"\\newlabel\s*\{([^{}]+)\}\s*\{")
    for aux_path in aux_files:
        try:
            text, _ = decode_source(aux_path.read_bytes())
        except OSError:
            continue
        pos = 0
        n = len(text)
        while pos < n:
            m = newlabel_re.search(text, pos)
            if not m:
                break
            key = m.group(1).strip()
            body_open = m.end() - 1
            body_end = _scan_balanced_group(text, body_open, "{", "}")
            pos = body_end
            if not key or key.endswith("@cref"):
                continue
            groups = _split_top_level_brace_groups(text[body_open + 1:body_end - 1])
            number = _clean_aux_group(groups[0]) if len(groups) >= 1 else ""
            page_str = _clean_aux_group(groups[1]) if len(groups) >= 2 else ""
            target_page = int(page_str) if page_str.isdigit() else None
            aux_title = _clean_aux_group(groups[2])[:120] if len(groups) >= 3 else ""
            anchor = groups[3].strip().lower() if len(groups) >= 4 else ""
            aux_info[key] = {
                "number": number,
                "target_page": target_page,
                "aux_title": aux_title,
                "anchor": anchor,
            }

    labels = {}
    tex_files = []
    seen_tex = set()
    skip_dirs = {".git", "node_modules", "__pycache__", ".venv", "venv", "build", "dist", "target", "out"}
    try:
        root = Path(source_root).resolve()
    except OSError:
        root = Path(source_root)

    def add_tex(candidate):
        try:
            resolved = Path(candidate).resolve()
            if not resolved.is_file() or resolved.suffix.lower() not in (".tex", ".ltx"):
                return
            if not is_content_source(resolved) or not resolved.is_relative_to(root):
                return
            key_p = os.path.normcase(str(resolved))
            if key_p not in seen_tex:
                seen_tex.add(key_p)
                tex_files.append(resolved)
        except OSError:
            pass

    if main_tex is not None:
        add_tex(main_tex)
    if active_files:
        for af in active_files:
            add_tex(af)
    if project_tex is not None:
        for file in project_tex:
            add_tex(file)
    # Only fall back to scanning all .tex files in source_root when no active main/SyncTeX files were provided
    if not tex_files:
        try:
            if root.is_dir():
                for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
                    if entry.name.startswith("."):
                        continue
                    if entry.is_file() and entry.suffix.lower() == ".tex":
                        add_tex(entry)
                    elif entry.is_dir() and entry.name.lower() not in skip_dirs:
                        try:
                            for sub in sorted(entry.iterdir(), key=lambda p: p.name.casefold()):
                                if sub.is_file() and not sub.name.startswith(".") and sub.suffix.lower() == ".tex":
                                    add_tex(sub)
                        except OSError:
                            continue
        except OSError:
            pass

    label_re = re.compile(r"\\label\s*\{([^{}]+)\}")
    sec_re = re.compile(r"\\(chapter|section|subsection|subsubsection)\*?(?:\[[^\]]*\])?\s*\{")
    cap_re = re.compile(r"\\caption\*?(?:\[[^\]]*\])?\s*\{")
    order_counter = 0

    for tex_path in tex_files if project_tex is not None else tex_files[:40]:
        try:
            full_text, _ = decode_source(_source_bytes(tex_path, source_overrides))
        except OSError:
            continue
        if r"\label" not in full_text:
            continue
        lines = [ln.removesuffix("\r") for ln in full_text.split("\n")]
        line_offsets = [0, *(m.end() for m in re.finditer("\n", full_text))]
        env_stack = []
        sec_counts = [0, 0, 0, 0]
        fig_count = 0
        tab_count = 0
        eq_count = 0
        last_sec_title = ""
        last_sec_line = -10
        last_sec_num = ""
        env_caption = ""
        env_start_line = 0
        try:
            rel_file = tex_path.resolve().relative_to(root).as_posix()
        except ValueError:
            rel_file = tex_path.name

        for idx, raw_line in enumerate(lines):
            lineno = idx + 1
            row = _strip_tex_comment(raw_line)
            if not row.strip():
                continue
            for bm in _ENV_BEGIN_RE.finditer(row):
                env_name = bm.group(1)
                env_stack.append(env_name)
                if env_name in ("figure", "figure*"):
                    fig_count += 1
                    env_caption = ""
                    env_start_line = lineno
                elif env_name in ("table", "table*"):
                    tab_count += 1
                    env_caption = ""
                    env_start_line = lineno
                elif env_name in _MATH_ONLY_ENVS and not env_name.endswith("*"):
                    eq_count += 1
                    env_start_line = lineno

            sm = sec_re.search(row)
            if sm:
                kind = sm.group(1)
                open_brace = line_offsets[idx] + sm.end() - 1
                close_brace = _scan_balanced_group(full_text, open_brace, "{", "}")
                last_sec_title = _clean_tex_title_snippet(full_text[open_brace + 1:close_brace - 1], 100)
                last_sec_line = lineno
                if not row[sm.start():sm.end()].startswith(f"\\{kind}*"):
                    if kind == "chapter":
                        sec_counts = [sec_counts[0] + 1, 0, 0, 0]
                        last_sec_num = str(sec_counts[0])
                    elif kind == "section":
                        sec_counts[1] += 1
                        sec_counts[2] = sec_counts[3] = 0
                        last_sec_num = str(sec_counts[1])
                    elif kind == "subsection":
                        sec_counts[2] += 1
                        sec_counts[3] = 0
                        last_sec_num = f"{sec_counts[1]}.{sec_counts[2]}"
                    elif kind == "subsubsection":
                        sec_counts[3] += 1
                        last_sec_num = f"{sec_counts[1]}.{sec_counts[2]}.{sec_counts[3]}"

            cm = cap_re.search(row)
            if cm:
                open_brace = line_offsets[idx] + cm.end() - 1
                close_brace = _scan_balanced_group(full_text, open_brace, "{", "}")
                env_caption = _clean_tex_title_snippet(full_text[open_brace + 1:close_brace - 1], 120)

            for lm in label_re.finditer(row):
                key = lm.group(1).strip()
                if not key or key in labels:
                    continue
                order_counter += 1
                aux = aux_info.get(key, {})
                low_key = key.lower()
                active_env = next((e for e in reversed(env_stack) if e in _BLOCK_ENVS), "")
                anchor = aux.get("anchor", "")

                if low_key.startswith(("fig:", "figure:")) or active_env in ("figure", "figure*"):
                    category = "fig"
                elif low_key.startswith(("tab:", "table:")) or active_env in ("table", "table*"):
                    category = "tab"
                elif low_key.startswith(("eq:", "eqn:")) or active_env in _MATH_ONLY_ENVS:
                    category = "eq"
                elif low_key.startswith(("sec:", "subsec:", "ch:", "chap:", "app:")) or (lineno - last_sec_line) <= 2:
                    category = "sec"
                elif anchor.startswith("figure."):
                    category = "fig"
                elif anchor.startswith("table."):
                    category = "tab"
                elif anchor.startswith("equation."):
                    category = "eq"
                elif anchor.startswith(("section.", "subsection.", "subsubsection.", "chapter.")):
                    category = "sec"
                else:
                    category = "other"

                title = ""
                fallback_num = ""
                if category in ("fig", "tab"):
                    title = env_caption
                    if not title and active_env:
                        # Look ahead within the same float block for \caption{...} if \label preceded \caption
                        for look in range(idx + 1, min(len(lines), idx + 20)):
                            lrow = _strip_tex_comment(lines[look])
                            if f"\\end{{{active_env}}}" in lrow:
                                break
                            lcm = cap_re.search(lrow)
                            if lcm:
                                ob = line_offsets[look] + lcm.end() - 1
                                cb = _scan_balanced_group(full_text, ob, "{", "}")
                                title = _clean_tex_title_snippet(full_text[ob + 1:cb - 1], 120)
                                break
                    fallback_num = str(fig_count if category == "fig" else tab_count)
                elif category == "sec":
                    title = last_sec_title
                    fallback_num = last_sec_num
                elif category == "eq":
                    if env_start_line and env_start_line <= lineno:
                        eq_lines = []
                        for look in range(env_start_line, min(len(lines), env_start_line + 15)):
                            lrow = _strip_tex_comment(lines[look - 1])
                            if _ENV_BEGIN_RE.search(lrow):
                                continue
                            if _ENV_END_RE.search(lrow):
                                break
                            cleaned_eq = label_re.sub("", lrow).strip()
                            if cleaned_eq:
                                eq_lines.append(cleaned_eq)
                        title = " ".join(eq_lines)[:90]
                    fallback_num = str(eq_count) if eq_count else ""
                if not title:
                    title = aux.get("aux_title", "")

                number = aux.get("number") or fallback_num
                if project_tex is not None and key in labels:
                    continue
                labels[key] = {
                    "key": key,
                    "number": number,
                    "target_page": aux.get("target_page"),
                    "category": category,
                    "title": title,
                    "file": rel_file,
                    "abs_file": str(tex_path.resolve()),
                    "line": lineno,
                    "_order": order_counter,
                }

            for em in _ENV_END_RE.finditer(row):
                end_name = em.group(1)
                for rev_i in range(len(env_stack) - 1, -1, -1):
                    if env_stack[rev_i] == end_name:
                        del env_stack[rev_i]
                        break
                if end_name in ("figure", "figure*", "table", "table*"):
                    env_caption = ""

    # Include any .aux labels not found in scanned .tex files
    for key, aux in aux_info.items():
        if key in labels:
            continue
        order_counter += 1
        low_key = key.lower()
        anchor = aux.get("anchor", "")
        if low_key.startswith(("fig:", "figure:")) or anchor.startswith("figure."):
            cat = "fig"
        elif low_key.startswith(("tab:", "table:")) or anchor.startswith("table."):
            cat = "tab"
        elif low_key.startswith(("eq:", "eqn:")) or anchor.startswith("equation."):
            cat = "eq"
        elif low_key.startswith(("sec:", "subsec:", "ch:", "chap:", "app:")) or anchor.startswith(("section.", "subsection.", "chapter.")):
            cat = "sec"
        else:
            cat = "other"
        labels[key] = {
            "key": key,
            "number": aux.get("number", ""),
            "target_page": aux.get("target_page"),
            "category": cat,
            "title": aux.get("aux_title", ""),
            "file": "",
            "abs_file": "",
            "line": None,
            "_order": order_counter,
        }
    return labels


def _format_available_labels(label_map, limit=120):
    if not label_map:
        return []
    ordered = sorted(
        label_map.values(),
        key=lambda item: (_LABEL_CAT_ORDER.get(item.get("category", "other"), 9), item.get("_order", 0)),
    )
    out = []
    for item in ordered[:limit]:
        entry = {
            "key": item["key"],
            "number": item.get("number", ""),
            "category": item.get("category", "other"),
            "title": item.get("title", ""),
        }
        if item.get("target_page") is not None:
            entry["target_page"] = item["target_page"]
        if item.get("file"):
            entry["file"] = item["file"]
        if item.get("line") is not None:
            entry["line"] = item["line"]
        out.append(entry)
    return out


def _format_available_cites(bib_map, priority_keys=(), limit=60):
    if not bib_map:
        return []
    out = []
    seen = set()
    for k in priority_keys:
        if k in bib_map and k not in seen:
            seen.add(k)
            e = bib_map[k]
            out.append({"key": e["key"], "label": e["label"], "title": e.get("title", "")})
    for k, e in bib_map.items():
        if len(out) >= limit:
            break
        if k not in seen:
            seen.add(k)
            out.append({"key": e["key"], "label": e["label"], "title": e.get("title", "")})
    return out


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


_MACRO_DEFINITION_RE = re.compile(
    r"\\(?P<kind>newcommand|renewcommand|providecommand|DeclareMathOperator|def)"
    r"(?![A-Za-z@])(?P<star>\*)?\s*"
    r"(?:\{\s*(?P<braced>\\[A-Za-z@]+)\s*\}|(?P<bare>\\[A-Za-z@]+))"
    r"|\\[^\n]"
)


def _math_group(text, pos, opening="{", closing="}"):
    pos += len(text[pos:]) - len(text[pos:].lstrip())
    if text[pos:pos + 1] != opening:
        return None
    end = _scan_balanced_group(text, pos, opening, closing)
    if text[end - 1:end] == closing:
        return text[pos + 1:end - 1], end
    return None


def extract_math_macros(full_text, *, source_path=None, source_overrides=None, inherited=None):
    """Read preamble definitions for rendering math and matching visible PDF text."""
    masked = _without_comments(full_text or "")
    document = re.search(r"\\begin\s*\{document\}", masked)
    preamble = masked[:document.start()] if document else masked
    macros = dict(inherited or {})
    if source_path is not None:
        document_class = re.search(r"\\documentclass\s*(?:\[[^\]]*\]\s*)?\{([\w.-]+)\}", preamble)
        if document_class:
            class_path = Path(source_path).with_name(document_class[1] + ".cls")
            try:
                class_text, _ = decode_source(_source_bytes(class_path, source_overrides))
            except OSError:
                class_text = ""
            # Only expose local class shorthands used by this document. Class
            # files also define internal layout commands and package machinery.
            math_regions = [masked[a:b] for a, b, kind in _top_level_atoms(masked) if kind == "math"]
            math_regions.extend(match[0] for match in _DISPLAY_MATH_RE.finditer(masked))
            used = set(re.findall(r"\\[A-Za-z@]+|\\[^\n]", "\n".join(math_regions)))
            macros.update((name, spec) for name, spec in extract_math_macros(class_text).items() if name in used)
    pos = 0
    while match := _MACRO_DEFINITION_RE.search(preamble, pos):
        pos = match.end()
        kind = match["kind"]
        if kind is None:
            continue
        name = match["braced"] or match["bare"]
        descriptor = {"args": 0}
        if kind == "def":
            parameters = re.match(r"[^{]*", preamble[pos:])[0].strip()
            pos = preamble.find("{", pos)
            if pos < 0:
                break
            args = max(map(int, re.findall(r"#([1-9])", parameters)), default=0)
            descriptor["args"] = args
            if parameters != "".join(f"#{i}" for i in range(1, args + 1)):
                descriptor["delimited"] = True
        elif kind != "DeclareMathOperator":
            arity = _math_group(preamble, pos, "[", "]")
            if arity:
                count, pos = arity
                if not re.fullmatch(r"[0-9]", count.strip()):
                    continue
                descriptor["args"] = int(count)
                default = _math_group(preamble, pos, "[", "]")
                if default:
                    descriptor["optional_default"], pos = default
        definition = _math_group(preamble, pos)
        if not definition:
            continue
        body, pos = definition
        if kind == "DeclareMathOperator":
            body = rf"\operatorname{match['star'] or ''}{{{body}}}"
        descriptor["body"] = body
        if kind == "providecommand":
            macros.setdefault(name, descriptor)
        else:
            macros[name] = descriptor
    return macros


def _math_plain(value, macros=None):
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    if macros:
        ordered = sorted(
            ((name, spec if isinstance(spec, str) else spec["body"])
             for name, spec in macros.items()
             if isinstance(spec, str) or (not spec["args"] and not spec.get("delimited"))),
            key=lambda kv: len(kv[0]), reverse=True,
        )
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


def parse_bib_database(source_root, directory=None, *, main_tex=None, project_tex=None, source_overrides=None):
    entries = {}
    bib_files = []
    try:
        root = Path(source_root).resolve()
        tex_files = list(project_tex) if project_tex is not None else list(_project_files(root, {".tex", ".ltx"}))
        if main_tex is not None:
            tex_files = [Path(main_tex), *(file for file in tex_files if file != main_tex)]
        bib_command = re.compile(r"\\(?:bibliography\s*|addbibresource\s*(?:\[[^\]]*\]\s*)?)\{([^{}]+)\}")
        for tex_file in tex_files:
            try:
                source, _ = decode_source(_source_bytes(tex_file, source_overrides))
            except OSError:
                continue
            for match in bib_command.finditer(_without_comments(source)):
                for name in match[1].split(","):
                    relative = Path(name.strip())
                    if relative.suffix.lower() != ".bib":
                        relative = Path(f"{relative}.bib")
                    for base in (tex_file.parent, Path(main_tex).parent if main_tex else root, root):
                        candidate = (base / relative).resolve()
                        if candidate.is_relative_to(root) and candidate.is_file():
                            bib_files.append(candidate)
                            break
        bib_files.extend(file.resolve() for file in _project_files(root, {".bib"}))
    except OSError:
        pass
    entry_head_re = re.compile(r"@([A-Za-z]+)\s*\{\s*([^,\s{}]+)\s*,")
    for bib_path in dict.fromkeys(bib_files):
        try:
            text, _ = decode_source(_source_bytes(bib_path, source_overrides))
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
            if entry_type in ("comment", "preamble", "string") or not key or key in entries:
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
                for aux_path in sorted(bbl_dir.glob("*.aux")):
                    try:
                        text, _ = decode_source(aux_path.read_bytes())
                    except OSError:
                        continue
                    for match in re.finditer(r"\\bibcite\{([^{}]+)\}\{\{?(\d+)\}", text):
                        key, number = match.groups()
                        entry = entries.setdefault(key, {"key": key, "label": key, "title": "", "search": _key_cite_tokens(key)})
                        entry.setdefault("number", number)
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


def utf8_byte_span(text, start, end):
    byte_start = len(text[:start].encode("utf-8"))
    return [byte_start, byte_start + len(text[start:end].encode("utf-8"))]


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
    "text", "underline", "sout", "textcolor", "note", "footnote",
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
_SINGLE_DISPLAY_ENVS = {"equation", "equation*", "displaymath", r"\[", "$$"}
_DISPLAY_ENVS = _MATH_ONLY_ENVS | {"displaymath", "alignat", "alignat*"}
_FLOAT_ENVS = {"figure", "figure*", "table", "table*", "tabular", "tabular*"}
_INLINE_STYLE_CMDS = {
    "emph", "textit", "textbf", "textrm", "textsc", "textsf", "texttt",
    "text", "underline", "sout", "textcolor",
}
_FLOAT_SKIP_CMDS = {
    "includegraphics", "renewcommand", "setlength", "hline",
    "toprule", "midrule", "bottomrule", "cline", "multicolumn", "multirow",
}
_NON_PROSE_META_CMDS = {
    "aff", "corresp", "email", "label", "color",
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
    r"(\\begin\s*\{(?P<env>" + "|".join(map(re.escape, sorted(_DISPLAY_ENVS))) +
    r")\})([\s\S]*?)(\\end\s*\{(?P=env)\})"
)
_DISPLAY_MATH_RE = re.compile(_EQUATION_ENV_RE.pattern + r"|\\\[[\s\S]*?\\\]|(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$")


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


def _context_match_score(
    before_tex: str,
    after_tex: str,
    context_before: str = "",
    context_after: str = "",
    *,
    bib_map=None,
    label_map=None,
) -> float:
    """Score how closely a candidate's surrounding .tex matches PDF context_before / context_after."""
    cb_words = plain_text(context_before, strip_numbers=False).split() if context_before else []
    ca_words = plain_text(context_after, strip_numbers=False).split() if context_after else []
    if not cb_words and not ca_words:
        return 0.0

    def _norm_side(tex_side: str) -> list[str]:
        if not tex_side:
            return []
        s = tex_side
        if label_map or "ref{" in s:
            s = _expand_refs_for_scoring(s, label_map)
        if bib_map and _ANY_CITE_RE.search(s):
            s = _expand_cites_for_scoring(s, bib_map)
        return plain_text(s, strip_numbers=False).split()

    score = 0.0
    if cb_words:
        left_words = _norm_side(before_tex[-240:])[-max(8, len(cb_words) + 4):]
        if left_words:
            max_k = min(len(cb_words), len(left_words))
            k = 0
            while k < max_k and cb_words[-1 - k] == left_words[-1 - k]:
                score += 3.0 if k == 0 else (2.2 if k == 1 else 1.5)
                k += 1
            l_set = set(left_words[-max(6, len(cb_words) + 2):])
            for idx_from_end, w in enumerate(reversed(cb_words)):
                if w in l_set:
                    score += 1.2 if idx_from_end == 0 else (0.8 if idx_from_end == 1 else 0.45)

    if ca_words:
        right_words = _norm_side(after_tex[:240])[:max(8, len(ca_words) + 4)]
        if right_words:
            max_k = min(len(ca_words), len(right_words))
            k = 0
            while k < max_k and ca_words[k] == right_words[k]:
                score += 3.0 if k == 0 else (2.2 if k == 1 else 1.5)
                k += 1
            r_set = set(right_words[:max(6, len(ca_words) + 2)])
            for idx_from_start, w in enumerate(ca_words):
                if w in r_set:
                    score += 1.2 if idx_from_start == 0 else (0.8 if idx_from_start == 1 else 0.45)

    return round(score, 4)


def _disambiguate_spans_by_context(
    spans: list[tuple[int, int]],
    snippet: str,
    context_before: str = "",
    context_after: str = "",
    *,
    full_text: str | None = None,
    snippet_offset: int = 0,
    bib_map=None,
    label_map=None,
) -> tuple[int, int] | None:
    if len(spans) <= 1 or (not context_before and not context_after):
        return None
    scored: list[tuple[float, int, tuple[int, int]]] = []
    for idx, (s, e) in enumerate(spans):
        if full_text is not None:
            abs_s = snippet_offset + s
            abs_e = snippet_offset + e
            b_tex = full_text[max(0, abs_s - 240):abs_s]
            a_tex = full_text[abs_e:abs_e + 240]
        else:
            b_tex = snippet[max(0, s - 240):s]
            a_tex = snippet[e:e + 240]
        sc = _context_match_score(
            b_tex, a_tex, context_before, context_after, bib_map=bib_map, label_map=label_map
        )
        scored.append((sc, -idx, (s, e)))
    scored.sort(reverse=True)
    best_sc, _, best_span = scored[0]
    second_sc = scored[1][0]
    if best_sc > 0.0 and best_sc > second_sc + 0.1:
        return best_span
    return None


def slice_focused_tex_span(
    full_text,
    line_offsets,
    start,
    end,
    selected_text,
    *,
    bib_map=None,
    macros=None,
    label_map=None,
    context_before="",
    context_after="",
):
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

    has_ctx = bool((context_before and context_before.strip()) or (context_after and context_after.strip()))
    ctx_re_list = []
    if has_ctx:
        for v in variants:
            vp = v.split()
            if vp:
                ctx_re_list.append(re.compile(r"(?:\s+|~)+".join(re.escape(p) for p in vp), re.I))
    cb_words_set = set(plain_text(context_before, strip_numbers=False).split()) if has_ctx and context_before else set()
    ca_words_set = set(plain_text(context_after, strip_numbers=False).split()) if has_ctx and context_after else set()

    scored = []
    covered = []
    for sent_s, sent_e, sent in sentences:
        sent_score = 0.0
        best_word_cov = 0.0
        best_raw_bigrams = 0
        sent_expanded = _expand_refs_for_scoring(sent, label_map) if (label_map or "ref{" in sent) else sent
        s_plain = plain_text(sent_expanded, strip_numbers=True)
        s_plain_nums = plain_text(sent_expanded, strip_numbers=False)
        s_words = s_plain.split()
        s_words_ge3 = [w for w in s_words if len(w) >= 3]
        s_bigrams = {f"{s_words[k]} {s_words[k + 1]}" for k in range(len(s_words) - 1)}
        for q_words in q_word_lists:
            q_set = set(q_words)
            q_bigrams = {f"{q_words[k]} {q_words[k + 1]}" for k in range(len(q_words) - 1)}
            raw_bigram_hits = len(q_bigrams & s_bigrams)
            bigram_hits = raw_bigram_hits
            word_hits = sum(1 for w in s_words if w in q_set and len(w) >= 3)
            if len(q_words) == 1 and q_words[0] in s_words:
                word_hits = max(word_hits, 2)
            if s_words:
                w_cov = (
                    word_hits / len(s_words_ge3)
                    if s_words_ge3
                    else sum(1 for w in s_words if w in q_set) / len(s_words)
                )
                if w_cov > best_word_cov or (w_cov == best_word_cov and raw_bigram_hits > best_raw_bigrams):
                    best_word_cov = w_cov
                    best_raw_bigrams = raw_bigram_hits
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

        if _ANY_REF_RE.search(sent):
            for v in variants:
                qv_nums = plain_text(v, strip_numbers=False)
                if qv_nums and len(qv_nums.split()) >= 2 and (" " + qv_nums + " " in " " + s_plain_nums + " "):
                    sent_score = max(sent_score, 4.5)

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
        if has_ctx and sent_score >= 1.1:
            ctx_bonus = 0.0
            for pat in ctx_re_list:
                for m in pat.finditer(sent):
                    abs_s = work_offset + sent_s + m.start()
                    abs_e = work_offset + sent_s + m.end()
                    c_sc = _context_match_score(
                        full_text[max(0, abs_s - 240):abs_s],
                        full_text[abs_e:abs_e + 240],
                        context_before,
                        context_after,
                        bib_map=bib_map,
                        label_map=label_map,
                    )
                    if c_sc > ctx_bonus:
                        ctx_bonus = c_sc
            if ctx_bonus == 0.0 and (cb_words_set or ca_words_set):
                win_plain = set(
                    plain_text(
                        full_text[max(0, work_offset + sent_s - 120):work_offset + sent_e + 120],
                        strip_numbers=False,
                    ).split()
                )
                ctx_bonus = (len(cb_words_set & win_plain) + len(ca_words_set & win_plain)) * 1.2
            sent_score += ctx_bonus
        scored.append(sent_score)
        is_covered = (
            len(s_words) >= 3
            and best_word_cov >= 0.60
            and (len(s_words) < 4 or best_raw_bigrams >= 1)
        )
        covered.append(is_covered)

    best_idx = max(range(len(scored)), key=lambda k: scored[k])
    if scored[best_idx] < 1.1:
        return whole

    threshold = max(1.2, scored[best_idx] * 0.55 if scored[best_idx] >= 3.0 else scored[best_idx] * 0.28)
    hit_indices = [k for k, sc in enumerate(scored) if sc >= threshold or covered[k]]
    s_first, s_last = min(hit_indices), max(hit_indices)
    max_q_len = max((len(qw) for qw in q_word_lists), default=len(q_cite_words))
    # Prevent accidental span across distant coincidental words unless selection itself is long
    if s_last - s_first > max(2, max_q_len // 10 + 1):
        s_first = s_last = best_idx
        while s_first > 0 and (scored[s_first - 1] >= threshold or covered[s_first - 1]):
            s_first -= 1
        while s_last + 1 < len(scored) and (scored[s_last + 1] >= threshold or covered[s_last + 1]):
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
        if open_ch == "[" and ch == "{":
            i = _scan_balanced_group(text, i)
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
    if cmd_name == "textcolor":
        if j < n and piece[j] == "{":
            j = _scan_balanced_group(piece, j, "{", "}")
            while j < n and piece[j] in " \t\r\n":
                j += 1
        else:
            return None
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


def _atom_plain(piece, kind, bib_map=None, macros=None, label_map=None):
    if kind == "math":
        return plain_text(piece, strip_numbers=False)
    if kind == "cmd":
        if piece == r"\S":
            return "section"
        rm = _REF_CMD_RE.match(piece)
        if rm:
            cmd = rm.group(1)
            keys = [k.strip() for k in rm.group(2).split(",") if k.strip()]
            parts = []
            for k in keys:
                info = label_map.get(k) if label_map else None
                num = info.get("number", "") if info else ""
                if info and cmd in ("autoref", "cref", "Cref"):
                    cat_w = _LABEL_CAT_WORDS.get(info.get("category", "other"), "")
                    tok = f"{cat_w} {num}".strip()
                else:
                    tok = num
                if tok:
                    parts.append(plain_text(tok, strip_numbers=False))
            return " ".join(p for p in parts if p)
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


def _match_single_math(
    snippet,
    atoms,
    selected_text,
    macros=None,
    *,
    context_before="",
    context_after="",
    full_text=None,
    snippet_offset=0,
    bib_map=None,
    label_map=None,
):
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
        tied = [(s, e) for r, s, e in scored if r >= best_r - 0.015]
        return _disambiguate_spans_by_context(
            tied, snippet, context_before, context_after,
            full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
        )
    return bs, be


def _match_single_citation(
    snippet,
    atoms,
    selected_text,
    bib_map=None,
    *,
    context_before="",
    context_after="",
    full_text=None,
    snippet_offset=0,
    label_map=None,
    full_field=False,
):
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
    numeric_groups = re.split(r"\s*[,;]\s*", selected_text.strip()[1:-1]) if full_field and selected_text.startswith("[") else []
    if not numeric_groups and (not q_cite or (not full_field and len(q_cite.split()) > 6)):
        return None
    scored = []
    for s, e, keys in cite_atoms:
        if numeric_groups:
            numbers = {(bib_map or {}).get(key, {}).get("number", "") for key in keys}
            if "" not in numbers and all(part.isdigit() for part in numbers):
                # Compare ranges without expanding unbounded numbers from the PDF.
                values = set(map(int, numbers))
                count = 0
                for group in numeric_groups:
                    bounds = list(map(int, re.split(r"\s*[–-]\s*", group)))
                    lo, hi = bounds[0], bounds[-1]
                    if sum(lo <= n <= hi for n in values) != hi - lo + 1:
                        break
                    count += hi - lo + 1
                else:
                    if count == len(values):
                        scored.append((1.0, -len(keys), s, e))
            continue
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
        tied = [(s, e) for r, nk, s, e in scored if r >= best_r - 0.015 and nk == best_nk]
        return _disambiguate_spans_by_context(
            tied, snippet, context_before, context_after,
            full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
        )
    return bs, be


def narrow_phrase_span(
    snippet,
    selected_text,
    *,
    bib_map=None,
    macros=None,
    label_map=None,
    context_before="",
    context_after="",
    full_text=None,
    snippet_offset=0,
    _depth=0,
):
    if not snippet or not selected_text or not selected_text.strip() or _has_math_only_env(snippet) or _depth > 6:
        return 0, len(snippet)

    # 1. Unwrap outer prose environment (\begin{keywords}...\end{keywords}, \begin{abstract}...\end{abstract})
    env_m = _PROSE_ENV_WRAP_RE.match(snippet)
    if env_m and env_m.group(1) in _PROSE_ENVS:
        inner_s, inner_e = env_m.start(2), env_m.end(2)
        sub_s, sub_e = narrow_phrase_span(
            snippet[inner_s:inner_e], selected_text,
            bib_map=bib_map, macros=macros, label_map=label_map,
            context_before=context_before, context_after=context_after,
            full_text=full_text, snippet_offset=snippet_offset + inner_s,
            _depth=_depth + 1,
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
                inner_text, adj_query,
                bib_map=bib_map, macros=macros, label_map=label_map,
                context_before=context_before, context_after=context_after,
                full_text=full_text, snippet_offset=snippet_offset + inner_s,
                _depth=_depth + 1,
            )
            return inner_s + sub_s, inner_s + sub_e

    # Collect recursive offset-preserving flat atoms across \note{...}, \caption{...}, \emph{...}, floats, and tables
    flat_atoms = _collect_flat_atoms(snippet)
    if not flat_atoms:
        return 0, len(snippet)

    # 3. Direct single-math or single-citation atom match before general prose matching
    if _looks_like_math_query(selected_text):
        math_hit = _match_single_math(
            snippet, flat_atoms, selected_text, macros=macros,
            context_before=context_before, context_after=context_after,
            full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
        )
        if math_hit is not None:
            return math_hit

    cite_hit = _match_single_citation(
        snippet, flat_atoms, selected_text, bib_map=bib_map,
        context_before=context_before, context_after=context_after,
        full_text=full_text, snippet_offset=snippet_offset, label_map=label_map,
    )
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
        if len(exact) > 1:
            disamb = _disambiguate_spans_by_context(
                exact, snippet, context_before, context_after,
                full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
            )
            if disamb is not None:
                return disamb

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
        if len(snapped) > 1:
            disamb = _disambiguate_spans_by_context(
                snapped, snippet, context_before, context_after,
                full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
            )
            if disamb is not None:
                return disamb

    # 5. Also try single math atom even when query lacked obvious Unicode symbols (e.g. "20d" or "Re = 2040")
    math_hit = _match_single_math(
        snippet, flat_atoms, selected_text, macros=macros,
        context_before=context_before, context_after=context_after,
        full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
    )
    if math_hit is not None:
        return math_hit

    # 6. Flat atom-sequence fuzzy matcher (respects cell barriers & brace balance, supports partial edge words)
    content = [
        (s, e, k, _atom_plain(snippet[s:e], k, bib_map=bib_map, macros=macros, label_map=label_map), cid, inl)
        for s, e, k, cid, inl in flat_atoms
    ]
    if len(content) <= 1:
        if len(content) == 1 and _is_brace_balanced(snippet[content[0][0]:content[0][1]]):
            if _lexical_overlap_score(
                selected_text, snippet[content[0][0]:content[0][1]],
                bib_map=bib_map, macros=macros, label_map=label_map,
            ) >= 0.80:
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
    # Disambiguate disjoint tied/near-tied candidates using PDF surrounding context before rejecting
    tied_disjoint = [(b_start, b_end)]
    for sc, nl, cs, ce in candidates[1:]:
        if sc >= best_score - 0.015 and nl == best_neg_len:
            if all(cs >= pe or ce <= ps for ps, pe in tied_disjoint):
                tied_disjoint.append((cs, ce))
    if len(tied_disjoint) > 1:
        disamb = _disambiguate_spans_by_context(
            tied_disjoint, snippet, context_before, context_after,
            full_text=full_text, snippet_offset=snippet_offset, bib_map=bib_map, label_map=label_map,
        )
        if disamb is not None:
            b_start, b_end = disamb
        else:
            return 0, len(snippet)

    # Balance trailing ')' for constructs like equation~(\ref{eq:dean}), trailing punctuation
    # matched by selected_text (e.g. "." at end of \note{... trigger.}), and leading \S for §3.1
    chosen_preview = snippet[b_start:b_end]
    if chosen_preview.count("(") > chosen_preview.count(")") and b_end < len(snippet) and snippet[b_end] == ")":
        b_end += 1
    sel_trim_punct = selected_text.strip().rstrip("])")
    if sel_trim_punct and sel_trim_punct[-1] in ".!?;:" and b_end < len(snippet) and snippet[b_end] == sel_trim_punct[-1]:
        if _is_brace_balanced(snippet[b_start:b_end + 1]):
            b_end += 1
    if snippet[b_start:b_end].startswith(r"\ref{") and b_start >= 2 and snippet[b_start - 2:b_start] == r"\S":
        if "§" in selected_text:
            b_start -= 2

    # 7. If the narrowed span is itself a single text-bearing command (e.g. \emph{laminar flow}),
    #    recursively unwrap it so formatting commands stay intact!
    chosen = snippet[b_start:b_end]
    parsed_chosen = _parse_unwrap_cmd(chosen)
    if parsed_chosen:
        _, rel_in_s, rel_in_e = parsed_chosen
        sub_s, sub_e = narrow_phrase_span(
            chosen[rel_in_s:rel_in_e], selected_text,
            bib_map=bib_map, macros=macros, label_map=label_map,
            context_before=context_before, context_after=context_after,
            full_text=full_text, snippet_offset=snippet_offset + b_start + rel_in_s,
            _depth=_depth + 1,
        )
        return b_start + rel_in_s + sub_s, b_start + rel_in_s + sub_e
    return b_start, b_end


def _display_math_metadata(env, inner):
    fields = {"math_env": env, "math_numbered": env not in {r"\[", "$$", "displaymath"} and not env.endswith("*"),
              "math_label": None}
    if env in _SINGLE_DISPLAY_ENVS:
        masked = _without_comments(inner)
        tokens = re.compile(r"\\(?:begin|end)\s*\{[^{}]+\}|\\(?:label|tag\*?)(?![A-Za-z@])|\\[^\n]|[{}]")
        blocks = depth = pos = 0
        candidates = defaultdict(list)
        while match := tokens.search(masked, pos):
            token = match[0]
            pos = match.end()
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
            elif token.startswith(r"\begin"):
                blocks += 1
            elif token.startswith(r"\end"):
                blocks -= 1
            elif not (depth or blocks) and (token == r"\label" or token.startswith(r"\tag")):
                group = _math_group(masked, pos)
                if group:
                    value, pos = group
                    # Keep commands with an internal comment in the raw surface.
                    raw = inner[match.start():pos]
                    if raw == masked[match.start():pos]:
                        kind = "label" if token == r"\label" else "tag"
                        candidates[kind].append((value, raw, [match.start(), pos]))
        metadata = {kind: values[0] for kind, values in candidates.items() if len(values) == 1}
        if "label" in metadata:
            fields["math_label"] = metadata["label"][0].strip()
        if "tag" in metadata:
            fields["math_tag"] = metadata["tag"][1]
        fields["math_meta_spans"] = {kind: value[2] for kind, value in metadata.items()}
        for start, end in sorted(fields["math_meta_spans"].values(), reverse=True):
            inner = inner[:start] + inner[end:]
    fields["math_inner"] = inner.strip()
    return fields


def _detect_math_expression(phrase_tex, macros=None):
    trimmed = (phrase_tex or "").strip()
    if not trimmed:
        return None
    eq_m = _EQUATION_ENV_RE.fullmatch(trimmed)
    if eq_m:
        return {
            "is_math": True,
            "math_delim": [eq_m.group(1), eq_m.group(4)],
            "math_macros": dict(macros or {}),
            **_display_math_metadata(eq_m["env"], eq_m.group(3)),
        }
    atoms = _top_level_atoms(trimmed)
    if len(atoms) == 1 and atoms[0] == (0, len(trimmed), "math"):
        for open_d, close_d in (("$$", "$$"), (r"\[", r"\]"), (r"\(", r"\)"), ("$", "$")):
            if trimmed.startswith(open_d) and trimmed.endswith(close_d) and len(trimmed) > len(open_d) + len(close_d):
                inner = trimmed[len(open_d):-len(close_d)]
                return {
                    "is_math": True,
                    "math_delim": [open_d, close_d],
                    "math_inner": inner,
                    "math_macros": dict(macros or {}),
                    **(_display_math_metadata(open_d, inner) if open_d in _SINGLE_DISPLAY_ENVS else {}),
                }
    return None


def _detect_citation_expression(phrase_tex, bib_map=None, *, full_candidates=False):
    trimmed = (phrase_tex or "").strip()
    cm = _CITE_CMD_RE.match(trimmed)
    if not cm:
        return None
    cmd_name = cm.group(1)
    cite_keys = [k.strip() for k in cm.group(2).split(",") if k.strip()]
    return {
        "is_citation": True,
        "cite_cmd": cmd_name,
        "cite_keys": cite_keys,
        "available_cites": _format_available_cites(bib_map, priority_keys=cite_keys,
                                                  limit=len(bib_map or {}) if full_candidates else 60),
    }


_REF_PREFIX_PATTERN = (
    r"(?:(?:figures?|figs?\.?|tables?|tabs?\.?|equations?|eqs?\.?|sections?|secs?\.?|"
    r"appendices|appendix|chap(?:ter)?s?\.?)(?:\s+|~|\\,)*\(?|"
    r"\\S(?:\s+|~|\\,)*|\()?"
)
_REF_ITEM_RE = re.compile(
    r"(" + _REF_PREFIX_PATTERN + r")\\((?:eq|page|auto|c|C)?ref)\*?\{([^{}]+)\}(\)?)",
    re.I,
)
_REF_CONNECTOR_RE = re.compile(r"^(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*;\s*|\s*--\s*|\s*-\s*|\s+to\s+)$", re.I)


def _detect_cross_ref_expression(phrase_tex, label_map=None, *, full_candidates=False):
    if not phrase_tex or "ref{" not in phrase_tex:
        return None
    lead_ws = len(phrase_tex) - len(phrase_tex.lstrip())
    trimmed = phrase_tex.strip()
    if not trimmed:
        return None
    work = trimmed
    work_offset = lead_ws
    if work.startswith("(") and work.endswith(")") and work[1:-1].count("(") == work[1:-1].count(")"):
        work = work[1:-1]
        work_offset += 1

    matches = list(_REF_ITEM_RE.finditer(work))
    if not matches:
        return None

    # Verify the entire expression consists ONLY of ref items separated by clean connectors
    pos = 0
    items = []
    for idx, m in enumerate(matches):
        gap = work[pos:m.start()]
        if pos == 0:
            if gap.strip():
                return None
        else:
            if not _REF_CONNECTOR_RE.match(gap):
                return None
        prefix = m.group(1) or ""
        cmd = m.group(2)
        raw_keys = m.group(3)
        close_p = m.group(4) or ""
        # Only keep trailing ')' if '(' was opened in prefix
        if close_p and "(" not in prefix:
            item_end = m.end() - len(close_p)
        else:
            item_end = m.end()
        pos = item_end
        key_list = [k.strip() for k in raw_keys.split(",") if k.strip()]
        primary_key = key_list[0] if key_list else raw_keys.strip()
        info = label_map.get(primary_key) if label_map else None
        if info is None:
            low_k = primary_key.lower()
            cat = (
                "fig" if low_k.startswith(("fig:", "figure:")) else
                "tab" if low_k.startswith(("tab:", "table:")) else
                "eq" if low_k.startswith(("eq:", "eqn:")) else
                "sec" if low_k.startswith(("sec:", "subsec:", "ch:", "app:")) else
                "other"
            )
            info = {"number": "", "target_page": None, "category": cat, "title": "", "file": "", "line": None}
        entry = {
            "index": idx,
            "span_in_phrase": [work_offset + m.start(), work_offset + item_end],
            "prefix": prefix,
            "cmd": cmd,
            "key": primary_key,
            "number": info.get("number", ""),
            "category": info.get("category", "other"),
            "title": info.get("title", ""),
        }
        if info.get("target_page") is not None:
            entry["target_page"] = info["target_page"]
        if info.get("file"):
            entry["file"] = info["file"]
        if info.get("line") is not None:
            entry["line"] = info["line"]
        items.append(entry)

    if work[pos:].strip():
        return None
    return {
        "is_cross_ref": True,
        "ref_items": items,
        "available_labels": _format_available_labels(label_map, limit=len(label_map or {}) if full_candidates else 120),
    }


_STYLE_CMD_WRAP_RE = re.compile(r"\\(textbf|emph|textit|underline|sout|note)\s*\{$")
_TEXTCOLOR_WRAP_RE = re.compile(r"\\textcolor\s*\{([^{}]+)\}\s*\{$")
_COLOR_GROUP_WRAP_RE = re.compile(r"\{\s*\\color\s*\{([^{}]+)\}\s*$")


def _detect_style_context(full_text, phrase_start, phrase_end):
    outer_s, outer_e = phrase_start, phrase_end
    bold = False
    italic = False
    italic_cmd = "emph"
    underline = False
    strike = False
    color = ""
    color_syntax = "textcolor"
    is_note = False

    n = len(full_text)
    for _ in range(6):
        # Match closing brace immediately after outer_e (skipping only spaces/tabs inside braces)
        r_idx = outer_e
        while r_idx < n and full_text[r_idx] in " \t":
            r_idx += 1
        if r_idx >= n or full_text[r_idx] != "}":
            break
        left_slice = full_text[:outer_s]
        left_rstripped = left_slice.rstrip(" \t")

        m_tc = _TEXTCOLOR_WRAP_RE.search(left_rstripped)
        if m_tc:
            if not color:
                color = m_tc.group(1).strip()
                color_syntax = "textcolor"
            outer_s = m_tc.start()
            outer_e = r_idx + 1
            continue

        m_cg = _COLOR_GROUP_WRAP_RE.search(left_slice)
        if m_cg:
            if not color:
                color = m_cg.group(1).strip()
                color_syntax = "color_group"
            outer_s = m_cg.start()
            outer_e = r_idx + 1
            continue

        m_cmd = _STYLE_CMD_WRAP_RE.search(left_rstripped)
        if m_cmd:
            cmd = m_cmd.group(1)
            if cmd == "textbf":
                bold = True
            elif cmd in ("emph", "textit"):
                italic = True
                italic_cmd = cmd
            elif cmd == "underline":
                underline = True
            elif cmd == "sout":
                strike = True
            elif cmd == "note":
                is_note = True
            outer_s = m_cmd.start()
            outer_e = r_idx + 1
            continue
        break

    return {
        "outer_span": [outer_s, outer_e],
        "outer_tex": full_text[outer_s:outer_e],
        "bold": bold,
        "italic": italic,
        "italic_cmd": italic_cmd,
        "underline": underline,
        "strike": strike,
        "color": color,
        "color_syntax": color_syntax,
        "is_note": is_note,
    }


def _lexical_overlap_score(selected_text, phrase_tex, *, bib_map=None, macros=None, label_map=None):
    if not selected_text or not selected_text.strip() or not phrase_tex:
        return 0.0
    # Build normalized prose + cite + ref + math representations for phrase_tex
    expanded = _expand_refs_for_scoring(_expand_cites_for_scoring(phrase_tex, bib_map), label_map)
    t_plain = plain_text(expanded, strip_numbers=False)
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


def locate_text(lines, query, hint=None, *, bib_map=None, macros=None, label_map=None, context_before="", context_after=""):
    variants = _query_variants(query)
    if not variants:
        return None
    best = None

    # Context-assisted line disambiguation when surrounding PDF words are supplied
    if (context_before and context_before.strip()) or (context_after and context_after.strip()):
        ctx_parts = [p.strip() for p in (context_before, variants[0], context_after) if p and p.strip()]
        ctx_wanted = plain_text(" ".join(ctx_parts), strip_numbers=False)
        if ctx_wanted and len(ctx_wanted.split()) >= 3:
            ctx_norm = [plain_text(line, strip_numbers=False) for line in lines]
            ctx_res = _locate_text_single(lines, ctx_wanted, False, hint, normalized=ctx_norm)
            if ctx_res and ctx_res[2] >= 0.85 and (hint is None or abs(ctx_res[0] - hint) <= 30):
                return ctx_res

    # Cross-reference priority path: when query looks like "(figure 1, table 2)" or "eq. (2.1)"
    if label_map and re.search(r"\b(?:figures?|figs?\.?|tables?|tabs?\.?|equations?|eqs?\.?|sections?|secs?\.?)\s*\(?\d+|§\s*\d+", query, re.I):
        q_ref = plain_text(variants[0], strip_numbers=False)
        if q_ref and len(q_ref.split()) <= 10:
            ref_norm = [
                plain_text(_expand_refs_for_scoring(line, label_map), strip_numbers=False)
                for line in lines
            ]
            r_res = _locate_text_single(lines, q_ref, False, hint, normalized=ref_norm)
            if r_res and r_res[2] >= 0.85:
                return r_res
            if r_res:
                best = r_res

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
        self._label_cache = None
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
            self._bib_cache = parse_bib_database(self.source_root, self.directory, main_tex=self.tex_path)
        return self._bib_cache

    def _get_label_map(self):
        if self._label_cache is None:
            labels = parse_document_labels(
                self.source_root, self.directory,
                main_tex=self.tex_path, active_files=list(self.files.values()),
            )
            # Backfill target_page from SyncTeX nodes when .aux did not supply a page number
            for info in labels.values():
                if info.get("target_page") is not None:
                    continue
                abs_file = info.get("abs_file")
                lineno = info.get("line")
                if abs_file and lineno:
                    line_map = self.by_source_line.get(os.path.normcase(abs_file))
                    if line_map:
                        for delta in (0, -1, 1, -2, 2):
                            nodes = line_map.get(lineno + delta)
                            if nodes:
                                info["target_page"] = nodes[0][0]
                                break
            self._label_cache = labels
        return self._label_cache

    def _get_macros(self, path, full_text, source_overrides=None):
        key = os.path.normcase(str(path))
        cached = self._macros_cache.get(key) if not source_overrides else None
        if cached is not None:
            return cached
        macros = {}
        try:
            main_resolved = self.tex_path.resolve()
            if main_resolved != path.resolve() and main_resolved.is_file():
                main_text, _ = decode_source(_source_bytes(main_resolved, source_overrides))
                macros = extract_math_macros(main_text, source_path=main_resolved, source_overrides=source_overrides)
        except OSError:
            pass
        macros = extract_math_macros(full_text, source_path=path, source_overrides=source_overrides, inherited=macros)
        if not source_overrides:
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

    def forward(self, file=None, line=None, search_text=None, *, source_overrides=None):
        path = normalize(file or self.tex_path, self.source_root)
        lines = (_source_bytes(Path(path), source_overrides).decode("utf-8", errors="replace").splitlines()
                 if search_text or line else [])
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

    def inverse(self, page, x, y, rect=None, selected_text="", context_before="", context_after="",
                *, source_overrides=None, live_layout=False):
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
        raw = _source_bytes(path, source_overrides)
        full_text, encoding_used = decode_source(raw)
        lines = [line.removesuffix("\r") for line in full_text.split("\n")]
        bib_map = self._get_bib_map()
        label_map = self._get_label_map()
        macros = self._get_macros(path, full_text, source_overrides)
        has_selection = bool(selected_text and selected_text.strip())
        is_tall_box = bool(rect and rect[3] > 22 and not has_selection)
        match = (
            locate_text(
                lines, selected_text, start,
                bib_map=bib_map, macros=macros, label_map=label_map,
                context_before=context_before, context_after=context_after,
            )
            if (has_selection and not (rect_hit and is_tall_box))
            else None
        )
        if has_selection and (live_layout or path.suffix.lower() == ".bbl") and (not match or match[2] < 1):
            # Reflow and generated bibliography can put the rendered text over another file's old nodes.
            candidates = sorted(sources.values(), key=distance)
            for _, candidate, nearby_line, _, _ in candidates:
                other = Path(candidate)
                if other == path or other.suffix.lower() not in (".tex", ".ltx", ".bib"):
                    continue
                try:
                    other_raw = _source_bytes(other, source_overrides)
                except OSError:
                    continue
                other_text, other_encoding = decode_source(other_raw)
                other_lines = [line.removesuffix("\r") for line in other_text.split("\n")]
                other_macros = self._get_macros(other, other_text, source_overrides)
                refined = locate_text(
                    other_lines, selected_text, nearby_line,
                    bib_map=bib_map, macros=other_macros, label_map=label_map,
                )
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
            if path != Path(file) or live_layout:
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
            full_text, line_offsets, start, end, eff_selected,
            bib_map=bib_map, macros=macros, label_map=label_map,
            context_before=context_before, context_after=context_after,
        )
        rel_p_start, rel_p_end = narrow_phrase_span(
            snippet, eff_selected,
            bib_map=bib_map, macros=macros, label_map=label_map,
            context_before=context_before, context_after=context_after,
            full_text=full_text, snippet_offset=span_start,
        )
        phrase_start = span_start + rel_p_start
        phrase_end = span_start + rel_p_end
        hierarchy = _heading_context(full_text, phrase_start, phrase_end, eff_selected)
        heading = hierarchy.get("heading")
        if heading and has_selection:
            body_end = heading["span"][1] - 1
            body_start = body_end - len(heading["body"])
            if phrase_start < body_start or phrase_end > body_end:
                a, b = narrow_phrase_span(
                    heading["body"], eff_selected, bib_map=bib_map, macros=macros, label_map=label_map,
                    full_text=full_text, snippet_offset=body_start,
                )
                phrase_start, phrase_end = body_start + a, body_start + b
        phrase_tex = full_text[phrase_start:phrase_end]

        math_info = _detect_math_expression(phrase_tex, macros=macros)
        cite_info = _detect_citation_expression(phrase_tex, bib_map=bib_map) if not math_info else None
        ref_info = _detect_cross_ref_expression(phrase_tex, label_map=label_map) if (not math_info and not cite_info) else None
        if math_info or cite_info or ref_info:
            stripped_lead = len(phrase_tex) - len(phrase_tex.lstrip())
            stripped_trail = len(phrase_tex) - len(phrase_tex.rstrip())
            if stripped_lead or stripped_trail:
                phrase_start += stripped_lead
                phrase_end -= stripped_trail
                phrase_tex = full_text[phrase_start:phrase_end]
                if ref_info:
                    ref_info = _detect_cross_ref_expression(phrase_tex, label_map=label_map)

        style_ctx = _detect_style_context(full_text, phrase_start, phrase_end)

        editable = (
            path.suffix.lower() in (".tex", ".ltx", ".bib")
            and path.resolve().is_relative_to(self.source_root.resolve())
            and is_content_source(path.resolve())
        )
        direct_editable = bool(editable)
        direct_edit_reason = ""
        if has_selection and not math_info and not cite_info and not ref_info:
            overlap = _lexical_overlap_score(
                selected_text, phrase_tex, bib_map=bib_map, macros=macros, label_map=label_map,
            )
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
            "is_cross_ref": bool(ref_info),
            "style_context": style_ctx,
            "context_before": ctx_before,
            "context_after": ctx_after,
            "source_sha256": hashlib.sha256(raw).hexdigest(), "confidence": confidence,
            **hierarchy,
        }
        if math_info:
            result.update(math_info)
        if encoding_used == "utf-8":
            result["phrase_byte_span"] = utf8_byte_span(full_text, phrase_start, phrase_end)
            if style_ctx and "outer_span" in style_ctx:
                result["outer_byte_span"] = utf8_byte_span(full_text, *style_ctx["outer_span"])
        if cite_info:
            result.update(cite_info)
        if ref_info:
            result.update(ref_info)
        # Always expose inline rich-chip metadata on editable anchors for +公式 / +引用
        if editable:
            result.setdefault("math_macros", dict(macros))
            result.setdefault("available_cites", _format_available_cites(bib_map))
            result.setdefault("available_labels", _format_available_labels(label_map))
        return result


_SCOPED_TEXT_CMD_RE = re.compile(
    r"\\(?P<cmd>caption|title|shorttitle|section|subsection|subsubsection|paragraph|subparagraph|chapter)\*?"
    r"\s*(?:\[[^\]]*\]\s*)?\{"
)

_HEADING_RE = re.compile(r"(?<!\\)\\(section|subsection|subsubsection)(?![a-zA-Z@])\*?\s*")
_HEADING_LEVELS = {"section": 1, "subsection": 2, "subsubsection": 3}
_HEADING_LABELS_RE = re.compile(r"\s*(?:\\label\s*\{[^{}]*\}\s*)*")


_LABEL_RUN_RE = re.compile(r"(?:[ \t]*\\label\s*\{[^{}]*\})+")
_LABEL_TAIL_RE = re.compile(r"(?:[ \t]*\\label\s*\{[^{}]*\})+[ \t]*$")


def _scoped_paragraph_break_tail(source, body_end):
    """Return the source between the trimmed command body and a safe break after its labels."""
    closing = re.match(r"[ \t\r\n]*\}", source[body_end:])
    if closing is None:
        return None
    end = body_end + closing.end()
    labels = re.match(r"(?:[ \t]*(?:(?:%[^\r\n]*)?\r?\n[ \t]*)?\\label[ \t]*\{[^{}\r\n]*\})+",
                      source[end:])
    if labels:
        end += labels.end()
    comment = re.match(r"[ \t]*%[^\r\n]*", source[end:])
    if comment:
        end += comment.end()
    return source[body_end:end]


def _attached_label(source, start, end, heading_last=None):
    """Return the \\label{...} run attached to a heading or a plain-prose heading candidate.

    So Facility\\label{sec:facility} (a demoted \\subsection) exposes the clean editable text and
    its label, letting a promote wrap only "Facility" and keep the label outside the braces.
    """
    if heading_last is not None:
        match = _LABEL_RUN_RE.match(source, heading_last)
    else:
        tail = _LABEL_TAIL_RE.search(source, start, end)
        match = tail if tail and tail.start() > start else _LABEL_RUN_RE.match(source, end)
    if not match or match.end() <= match.start():
        return None
    first = match.start() + (len(match.group(0)) - len(match.group(0).lstrip()))
    text = source[first:match.end()].rstrip()
    keys = re.findall(r"\\label\s*\{([^{}]*)\}", text)
    return {"tex": text, "span": [first, first + len(text)], "keys": keys} if keys else None


def _heading_context(source, start, end, selected_text=""):
    masked = _without_comments(source)
    start += len(masked[start:end]) - len(masked[start:end].lstrip())
    preceding = 0
    current = None
    children = False
    for match in _HEADING_RE.finditer(masked):
        first, opening = match.span()
        if current and first < current[2]:
            continue
        if not current and first >= end:
            break
        if masked[opening:opening + 1] == "[":
            opening = _scan_balanced_group(masked, opening, "[", "]")
            while opening < len(masked) and masked[opening].isspace():
                opening += 1
        if masked[opening:opening + 1] != "{":
            continue
        last = _scan_balanced_group(masked, opening)
        if masked[last - 1:last] != "}":
            continue
        level = _HEADING_LEVELS[match[1]]
        if current:
            children = level > current[0]
            break
        body = source[opening + 1:last - 1]
        # A line-based anchor can also include the heading's attached label.
        if first <= start < last and (end <= last or _HEADING_LABELS_RE.fullmatch(masked, last, end) or not selected_text or
                                      plain_text(selected_text, strip_numbers=True) == plain_text(body, strip_numbers=True)):
            current = (level, first, last, body, match[1])
        elif last <= start and (level == 1 or preceding >= level - 1):
            preceding = level
    out = {"heading_level": 0, "preceding_heading_level": preceding, "has_child_headings": children}
    if current:
        level, first, last, body, command = current
        out.update(heading_level=level,
                   heading={"command": command, "span": [first, last], "tex": source[first:last], "body": body})
        label = _attached_label(masked, first, end, last)
    else:
        label = _attached_label(masked, start, end)
    if label:
        out["attached_label"] = label
    return out


_METADATA_CMD_RE = re.compile(
    r"\\(?P<cmd>author|affiliation|affil|institute|address|date|thanks|corresp|email|shortauthor|dedicatory|preprint)\*?"
    r"\s*(?:\[[^\]]*\]\s*)?\{"
)
_TABLE_ENV_RE = re.compile(r"\\begin\s*\{(tabular\*?|tabularx|array)\}([\s\S]*?)\\end\s*\{\1\}")
_TABLE_RULE_RE = re.compile(r"(?:\s|\\(?:hline|toprule|midrule|bottomrule)(?![a-zA-Z])|\\cline\s*\{[^{}]*\})*")
_ALIGNMENT_TOKEN = re.compile(r"\\(?:\\\*?(?:\[[^\]]*\])?|[a-zA-Z]+|[^\n])|[{}&%]")
_NON_PROSE_ENVS = {
    "equation", "equation*", "align", "align*", "gather", "gather*",
    "multline", "multline*", "flalign", "flalign*", "eqnarray", "eqnarray*",
    "tabular", "tabular*", "tabularx", "array", "tikzpicture", "pgfpicture",
    "verbatim", "verbatim*", "lstlisting", "minted", "thebibliography",
}
_PARA_BOUNDARY_CMD_RE = re.compile(
    r"^\s*\\(?:section|subsection|subsubsection|chapter|paragraph|subparagraph|title|caption|"
    r"author|affiliation|affil|institute|address|date|thanks|corresp|email|shorttitle|shortauthor|dedicatory|preprint|"
    r"maketitle|tableofcontents|label|centering|includegraphics|bibliography|bibliographystyle|"
    r"begin\{|end\{|newpage|clearpage|vspace|hspace|noindent\s*$|\[|\]|\$\$)"
)
_BOILERPLATE_LABELS = {"key words", "key words:", "keywords", "keywords:", "abstract", "references"}


def _median_float(values: list[float], default: float) -> float:
    if not values:
        return default
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 == 1 else (s[mid - 1] + s[mid]) * 0.5


def _build_char_xs_bp(line_info: dict) -> list[float]:
    """Build monotonic per-character x-edges (len == len(text) + 1) rounded to 0.01 bp."""
    txt = line_info.get("text") or ""
    n = len(txt)
    lx0 = round(float(line_info["bbox"][0]), 2)
    lx1 = round(float(line_info["bbox"][2]), 2)
    if n == 0:
        return [lx0]
    cboxes = line_info.get("char_boxes") or []
    if len(cboxes) == n and all(char == box[0] for char, box in zip(txt, cboxes)):
        cur = round(float(cboxes[0][1]), 2)
        xs = [cur]
        for i in range(1, n):
            nx = round(float(cboxes[i][1]), 2)
            if nx < cur:
                nx = cur
            xs.append(nx)
            cur = nx
        end_x = round(max(float(box[2]) for box in cboxes), 2)
        if end_x < cur:
            end_x = cur
        xs.append(end_x)
        return xs
    step = (lx1 - lx0) / max(1, n)
    return [round(lx0 + step * i, 2) for i in range(n + 1)]


def _source_bytes(path, overrides):
    if overrides and (resolved := path.resolve()) in overrides:
        return overrides[resolved]
    return path.read_bytes()


def pdf_line_metric(line, *, semantic=False):
    if "metric" in line:
        return line["metric"]
    x0, y0, x1, y1 = line["bbox"]
    metric = {
        "text": line["text"], "x0_bp": round(x0, 2), "x1_bp": round(x1, 2),
        "y0_bp": round(y0, 2), "y1_bp": round(y1, 2),
        "baseline_y_bp": round(line["baseline_y"], 2), "width_bp": round(max(0.0, x1 - x0), 2),
        "char_xs_bp": _build_char_xs_bp(line),
    }
    boxes = line.get("char_boxes", ())
    if semantic and len(boxes) == len(metric["text"]) and all(c == box[0] for c, box in zip(metric["text"], boxes)):
        metric["char_rights_bp"] = [round(box[2], 2) for box in boxes]
    # Weight running prose more heavily than short math spans that contain letters.
    prose = [(span, sum(len(word) for word in _PROSE_WORD.findall(span["text"])))
             for span in line.get("spans", ()) if "origin" in span]
    if prose and max(weight for _, weight in prose) > 0:
        reference = max(prose, key=lambda item: item[1])[0]["origin"][1]
        line_band = [span["bbox"] for span, weight in prose if abs(span["origin"][1] - reference) <= 1
                     for _ in range(weight)]
        metric["baseline_y_bp"] = round(reference, 2)
        metric["text_band_bp"] = [round(_median_float([box[i] for box in line_band], metric[key]), 2)
                                  for i, key in ((1, "y0_bp"), (3, "y1_bp"))]
    elif "text_band_bp" in line:
        metric["text_band_bp"] = line["text_band_bp"]
    return metric


_PROSE_WORD = re.compile(r"[^\W\d_]{2,}")


def _page_prose_band(rows):
    bands = [(row, row["text_band_bp"]) for row in rows if "text_band_bp" in row]
    if not bands:
        bands = [(row, (row["y0_bp"], row["y1_bp"])) for row in rows
                 if _PROSE_WORD.search(row["text"]) and 0 < row["y1_bp"] - row["y0_bp"] <= 18]
    if not bands:
        bands = [(row, (row["y0_bp"], row["y1_bp"])) for row in rows if 0 < row["y1_bp"] - row["y0_bp"] <= 18]
    height = _median_float([bottom - top for _, (top, bottom) in bands if top < bottom], 11.0)
    below = _median_float([bottom - row["baseline_y_bp"] for row, (top, bottom) in bands
                           if 0 < bottom - top <= 1.15 * height], height * 0.24)
    return height, max(0.0, min(below, height * 0.5))


def _prose_band(row, page_band):
    height, below = page_band
    top, bottom = row.get("text_band_bp", (row["y0_bp"], row["y1_bp"]))
    base = row["baseline_y_bp"]
    desc = max(below, min(height * 0.14, 1.35))
    if height * 0.85 <= bottom - top <= height * 1.15:
        if bottom < base + 1.0:
            pad = (base + desc) - bottom
            return top + min(pad * 0.5, 0.8), base + desc
        return top, bottom
    if "text_band_bp" in row:
        center = (top + bottom) / 2
        if center + height / 2 < base + 1.0:
            return base + desc - height, base + desc
        return center - height / 2, center + height / 2
    bottom = base + desc
    return bottom - height, bottom


def _field_band(row, following, page_band):
    top, bottom = _prose_band(row, page_band)
    for next_row in following:
        next_top = _prose_band(next_row, page_band)[0]
        if next_top > top and next_row["baseline_y_bp"] - row["baseline_y_bp"] > 5:
            bottom = min(bottom, next_top - 0.5)
    return top, max(top, bottom)


def _semantic_page_rows(metrics):
    """Remove margin numbers before hit testing or building any searchable text."""
    rows = [row for row in metrics if row["text"].strip() and len(row["char_xs_bp"]) == len(row["text"]) + 1]
    edges = {}
    for row in rows:
        tokens = list(re.finditer(r"\S+", row["text"]))
        rights = row.get("char_rights_bp")
        if len(tokens) < 2 or not rights:
            edges[id(row)] = (0, len(row["text"]))
            continue
        first, last = tokens[0], tokens[-1]
        xs = row["char_xs_bp"]
        # A line number joined by extraction still has a gutter between it and the prose.
        a = tokens[1].start() if first[0].isdecimal() and xs[tokens[1].start()] - rights[first.end() - 1] >= 8 else 0
        b = tokens[-2].end() if last[0].isdecimal() and xs[last.start()] - rights[tokens[-2].end() - 1] >= 8 else len(row["text"])
        edges[id(row)] = (a, b) if a < b else (0, len(row["text"]))
    body = [row for row in rows if len(_PROSE_WORD.findall(row["text"])) >= 3]
    if not body:
        return rows
    left = min(row["char_xs_bp"][edges[id(row)][0]] for row in body)
    right = max(row["char_xs_bp"][edges[id(row)][1]] for row in body)
    prose = []
    for row in rows:
        if (row["text"].strip().isdecimal() and (row["x1_bp"] <= left - 2 or row["x0_bp"] >= right + 2)
                and any(abs(row["baseline_y_bp"] - line["baseline_y_bp"]) <= 2.5 for line in body)):
            continue
        a, b = edges.get(id(row), (0, len(row["text"])))
        xs = row["char_xs_bp"]
        if a and row["char_rights_bp"][len(row["text"][:a].rstrip()) - 1] >= left - 2:
            a = 0
        margin_start = b + len(row["text"][b:]) - len(row["text"][b:].lstrip())
        if b < len(row["text"]) and xs[margin_start] <= right + 2:
            b = len(row["text"])
        if a or b < len(row["text"]):
            rights = row["char_rights_bp"][a:b]
            end = min(xs[b], max(rights))
            row = {**row, "text": row["text"][a:b], "char_xs_bp": [*xs[a:b], end],
                   "char_rights_bp": rights, "x0_bp": xs[a], "x1_bp": end, "width_bp": end - xs[a]}
        prose.append(row)
    return prose


_PDF_CITATION = re.compile(
    r"\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]|\((?=[^()]*[^\W\d_])[^()]*\b\d{4}[a-z]?[^()]*\)"
    r"|\b[^\W\d_][\w’'-]+(?:\s+(?:et\s+al\.|(?:and|&)\s+[^\W\d_][\w’'-]+))?\s*\(\d{4}[a-z]?\)"
)
_PDF_REFERENCE = re.compile(
    r"(?:§\s*|\b(?:fig(?:ure)?s?\.?|tabs?\.?|tables?|eq(?:uation)?s?\.?|sec(?:tion)?s?\.?|appendix|chapters?)\s+)"
    r"(?:\(\d+(?:\.\d+)*\)|\d+(?:\.\d+)*)(?!\w|\.\d)", re.I,
)


def _radical_gap(row, radical):
    if 0 < row["baseline_y_bp"] - radical["baseline_y_bp"] <= 12 and radical["y1_bp"] >= row["y0_bp"]:
        center = (radical["x0_bp"] + radical["x1_bp"]) / 2
        i = bisect_right(row["char_xs_bp"], center) - 1
        if 0 <= i < len(row["text"]) and row["text"][i].isspace():
            return i
    return None


def _is_radical_row(row):
    return re.fullmatch(r"√[\ufe00-\ufe0f]*", row["text"]) is not None


def _semantic_rows(metrics, hit, page_band, *, live=False):
    """Read contiguous PDF spans in visual order, including nearby wrapped lines in the same column."""
    near = [row for row in metrics if abs(row["baseline_y_bp"] - hit["baseline_y_bp"]) <= 72]
    # A radical can be overlaid on a space in a text span or be a separate span
    # in the gap between the prose and radicand (sometimes with a variation selector).
    overlaid = {}
    radicals_by_row = defaultdict(dict)
    for radical in (row for row in near if _is_radical_row(row)):
        for row in near:
            if (i := _radical_gap(row, radical)) is not None:
                overlaid[id(radical)] = row
                radicals_by_row[id(row)][i] = radical["x0_bp"]
                break
    hit = overlaid.get(id(hit), hit)
    lines = []
    for row in sorted((row for row in near if id(row) not in overlaid), key=lambda row: row["x0_bp"]):
        for line in lines:
            prev = line[-1]
            gap = row["x0_bp"] - prev["x1_bp"]
            dy = abs(row["baseline_y_bp"] - prev["baseline_y_bp"])
            overlaps = min(row["y1_bp"], prev["y1_bp"]) > max(row["y0_bp"], prev["y0_bp"])
            radical = (_is_radical_row(row) or _is_radical_row(prev) or
                       live and "\ufffd" in (row["text"], prev["text"]))
            if -2 <= gap <= 12 and (dy <= 2.5 or
                    (overlaps and (dy <= 12 if radical else gap <= 4 and dy <= 8))):
                line.append(row)
                break
        else:
            lines.append([row])
    clicked = next(line for line in lines if hit in line)
    left, right = clicked[0]["x0_bp"], clicked[-1]["x1_bp"]
    baseline = clicked[0]["baseline_y_bp"]
    aligned = [line[0]["baseline_y_bp"] for line in lines if line[0]["x0_bp"] < right and line[-1]["x1_bp"] > left]
    visual_lines = []
    for line in sorted(lines, key=lambda line: line[0]["baseline_y_bp"]):
        line_y = line[0]["baseline_y_bp"]
        if line[0]["x0_bp"] >= right or line[-1]["x1_bp"] <= left:
            # A citation can end at the right margin and continue on a short, left-aligned line.
            wraps = (6 < line_y - baseline <= 22 and line[-1]["x1_bp"] <= left or
                     6 < baseline - line_y <= 22 and line[0]["x0_bp"] >= right)
            if not wraps or any(abs(line_y - other_y) <= 2.5 for other_y in aligned):
                continue
        visual_lines.append(line)
    offsets = []
    rendered = ""
    main_rows = []
    for line in visual_lines:
        main = max(line, key=lambda row: ("text_band_bp" in row, row["width_bp"]))
        main_rows.append(main)
    for line, main in zip(visual_lines, main_rows):
        rendered += "\n" if rendered else ""
        band = _field_band(main, main_rows, page_band)
        for i, row in enumerate(line):
            if i and row["x0_bp"] - line[i - 1]["x1_bp"] > 1:
                rendered += " "
            radicals = radicals_by_row.get(id(row), {})
            offsets.append((row, len(rendered), band, radicals))
            rendered += "".join("√" if j in radicals else ch for j, ch in enumerate(row["text"]))
    hit_band = next((band for row, _, band, _ in offsets if row is hit), None)
    return rendered, offsets, hit_band


def _semantic_edge_tokens(text):
    """Keep punctuation as a boundary, e.g. a comma or the opening of a citation."""
    return list(re.finditer(r"\w+|[^\w\s]", text))


def _inline_source_context(text, bib, labels):
    def citation(match):
        keys = match[2].split(",")
        names = _cite_keys_plain(keys, bib)
        return f" ({names}) " if match[1].lower() == "citep" else f" {names} "

    expanded = _ANY_CITE_RE.sub(citation, _expand_refs_for_scoring(text, labels))
    expanded = _fold_tex_accents(expanded)
    return re.sub(r"\\[a-zA-Z@]+\*?|[${}]", "", expanded).replace("~", " ")


def _inline_math_bounds(rendered, left, right, prefix, suffix, root_prefix, source_before, source_after):
    # First account for math punctuation omitted by glyph normalization.
    if prefix and rendered[:left].endswith(prefix[0]):
        left -= len(prefix[0])
    if suffix and rendered[right:].startswith(suffix[0]):
        right += len(suffix[0])
    if root_prefix and (radical := re.search(root_prefix, rendered[:left])):
        left = radical.start()

    line_start = rendered.rfind("\n", 0, left) + 1
    line_end = rendered.find("\n", right)
    if line_end < 0:
        line_end = len(rendered)
    # No prose on one side of a paragraph edge. Use the first/last glyph on
    # the visual line as that bound and never borrow prose from another row.
    if not source_before and rendered[line_start:left].strip():
        return None
    if not source_after and rendered[right:line_end].strip():
        return None
    if (not source_before or not source_after) and "\n" in rendered[left:right]:
        return None

    # The neighboring source tokens bound the field on the page. Trim the layout spaces
    # inside those bounds before intersecting with the glyphs in each PDF row.
    before_start = max(0, left - 120)
    before = _semantic_edge_tokens(rendered[before_start:left])
    after = _semantic_edge_tokens(rendered[right:right + 120])
    def key(token):
        return "".join(ch for ch in unicodedata.normalize("NFKD", token[0].casefold()) if not unicodedata.combining(ch))

    left_matches = bool(source_before and before and key(source_before[-1]) == key(before[-1]))
    right_matches = bool(source_after and after and key(source_after[0]) == key(after[0]))
    if left_matches:
        left = before_start + before[-1].end()
    elif not source_before:
        left = line_start
    if right_matches:
        right += after[0].start()
    elif not source_after:
        right = line_end
    interior = rendered[left:right]
    return (left + len(interior) - len(interior.lstrip()), left + len(interior.rstrip()), left_matches + right_matches)


def semantic_pdf_field(index, anchor, page, x, y, metrics, source_overrides=None, *, live=False):
    """Find a field containing the PDF point and return its rendered rects and exact TeX span."""
    metrics = _semantic_page_rows(metrics)
    page_band = _page_prose_band(metrics)
    hit = min((row for row in metrics if row["x0_bp"] - 2 <= x <= row["x1_bp"] + 2
               and row["y0_bp"] - 2 <= y <= row["y1_bp"] + 2),
              key=lambda row: abs(sum(_prose_band(row, page_band)) / 2 - y), default=None)
    if hit is None:
        # An unencoded radical can occupy the gap between two PDF text spans.
        hit = min((row for row in metrics if row["x0_bp"] - 12 <= x <= row["x1_bp"] + 12
                   and row["y0_bp"] <= y <= row["y1_bp"]),
                  key=lambda row: max(row["x0_bp"] - x, x - row["x1_bp"], 0)
                  + abs(sum(_prose_band(row, page_band)) / 2 - y), default=None)
    if hit is None:
        return None
    path = Path(anchor["file"])
    try:
        source, encoding = decode_source(_source_bytes(path, source_overrides))
    except OSError:
        return None
    offsets = [0, *(m.end() for m in re.finditer("\n", source)), len(source)]
    first = anchor["line_start"]
    last = anchor.get("line_end", first)
    start = offsets[max(0, first - 1)]
    stop = offsets[min(last, len(offsets) - 1)]
    macros = anchor.get("math_macros") or extract_math_macros(source, source_path=path, source_overrides=source_overrides)
    labels = index._get_label_map()
    bib = index._get_bib_map()

    def rect(row, a=0, b=None, band=None, left_edge=None):
        xs = row["char_xs_bp"]
        if b is None:
            left, right = row["x0_bp"], row["x1_bp"]
        else:
            rights = row.get("char_rights_bp")
            left, right = xs[a], min(xs[b], max(rights[a:b])) if rights else xs[b]
            if left_edge is not None:
                left = left_edge
        top, bottom = band or (row["y0_bp"], row["y1_bp"])
        return [left, top, right - left, bottom - top]

    def result(kind, text, rects, span=None):
        out = {"selected_text": text, "rects_bp": rects, "semantic_kind": kind}
        if span:
            raw = source[slice(*span)]
            info = (_detect_math_expression(raw, macros) if kind == "math" else
                    _detect_citation_expression(raw, bib, full_candidates=True) if kind == "cite" else
                    _detect_cross_ref_expression(raw, labels, full_candidates=True))
            out.update(phrase_span=list(span), phrase_tex=raw, style_context=None,
                       direct_editable=bool(anchor.get("editable")), is_math=False, is_citation=False, is_cross_ref=False)
            if encoding == "utf-8":
                out["phrase_byte_span"] = utf8_byte_span(source, *span)
            out.update(info or {})
        else:
            out.update(direct_editable=False, is_math=False, is_citation=False, is_cross_ref=False)
        return out

    # The same environment can own several separated PDF fragments and equation numbers.
    for block in _DISPLAY_MATH_RE.finditer(_without_comments(source)):
        if block.start() >= stop:
            break
        if block.end() <= start:
            continue
        lo = source.count("\n", 0, block.start()) + 1
        hi = lo + block[0].count("\n")
        boxes = [box for _, file, line, box, kind in index.by_page[page]
                 if file == str(path) and lo <= line <= hi and kind not in "[(" and box[3] < 45]

        def in_block(row):
            return any(row["x0_bp"] <= bx + bw + 8 and row["x1_bp"] >= bx - 8 and
                       row["y0_bp"] - 2 <= by + bh and row["y1_bp"] + 2 >= by for bx, by, bw, bh in boxes)

        rows = [row for row in metrics if in_block(row)] if not live else []
        if not rows and not source[start:block.start()].strip() and not source[block.end():stop].strip():
            # Live source may have moved since SyncTeX. Match the displayed rows by their math content.
            inner = (_detect_math_expression(block[0], macros) or {}).get("math_inner", "")
            inner = re.sub(r"\\(?:label|tag\*?|begin|end)\{[^{}]*\}", "", inner)
            pieces = re.split(r"\\\\", inner)
            math_rows = {_math_plain(piece, macros).replace(" ", "") for piece in pieces}
            math_rows.discard("")
            rows = [row for row in metrics if abs(row["baseline_y_bp"] - hit["baseline_y_bp"]) <= 24 * len(pieces) and
                    _math_plain(re.sub(r"\s+\(\d+(?:\.\d+)*\)\s*$", "", row["text"])).replace(" ", "") in math_rows]
        if rows:
            rows += [row for row in metrics if row not in rows and re.fullmatch(r"\(\d+(?:\.\d+)*\)", row["text"]) and
                     any(abs(row["baseline_y_bp"] - math_row["baseline_y_bp"]) <= 2.5 for math_row in rows)]
        if hit in rows:
            rows.sort(key=lambda row: (round(row["baseline_y_bp"] / 3), row["x0_bp"]))
            rects = [rect(row, band=_field_band(row, (other for other in metrics
                           if row["x0_bp"] < other["x1_bp"] and other["x0_bp"] < row["x1_bp"]), page_band))
                     for row in rows]
            return result("math", "\n".join(row["text"] for row in rows), rects, block.span())

    # Include nearby lines in the same column so wrapped citations keep both fragments.
    rendered, offsets_in_pdf, hit_band = _semantic_rows(metrics, hit, page_band, live=live)

    def fragments(a, b, *, vector_root=False, merge_lines=False, clicked_line=False):
        rects = []
        for i, (row, off, band, radicals) in enumerate(offsets_in_pdf):
            if clicked_line and band is not hit_band:
                continue
            part = rendered[max(a, off):min(b, off + len(row["text"]))]
            if not part.strip():
                continue
            left = max(a - off, 0) + len(part) - len(part.lstrip())
            right = max(a - off, 0) + len(part.rstrip())
            root_x = radicals.get(left)
            if vector_root and off + left == a:
                previous, stop = row, left
                if not row["text"][:left].strip() and i and offsets_in_pdf[i - 1][2] is band:
                    previous = offsets_in_pdf[i - 1][0]
                    stop = len(previous["text"])
                preceding = len(previous["text"][:stop].rstrip()) - 1
                if preceding >= 0:
                    rights = previous.get("char_rights_bp")
                    edge = rights[preceding] if rights else previous["char_xs_bp"][preceding + 1]
                    xs = row["char_xs_bp"]
                    spaces = [xs[j + 1] - xs[j] for j, char in enumerate(row["text"])
                              if char.isspace() and (previous is not row or not preceding < j < stop) and xs[j + 1] > xs[j]]
                    space = _median_float(spaces, page_band[0] * 0.22)
                    root_x = min(xs[left], edge + space)
            box = rect(row, left, right, band, root_x)
            if merge_lines and rects and rects[-1][1::2] == box[1::2]:
                rects[-1][2] = box[0] + box[2] - rects[-1][0]
            else:
                rects.append(box)
        return rects

    def contains(a, b, *, vector_root=False):
        # Use the raw glyph row for hit testing, including exponent clicks outside the prose band.
        for row, off, band, radicals in offsets_in_pdf:
            if (band is hit_band and a < off + len(row["text"]) and b > off
                    and row["y0_bp"] - 1 <= y <= row["y1_bp"] + 1):
                left = max(0, a - off)
                rx, _, rw, _ = rect(row, left, min(len(row["text"]), b - off), band, radicals.get(left))
                if rx <= x < rx + rw:
                    return True
        return vector_root and any(rx <= x <= rx + rw and ry - 1 <= y <= ry + rh + 1
                                   for rx, ry, rw, rh in fragments(a, b, vector_root=True, clicked_line=True))

    # SyncTeX can report an adjacent source line when PDF prose wraps or joins source lines.
    start = offsets[max(0, first - 2)]
    snippet = source[start:offsets[min(last + 1, len(offsets) - 1)]]
    masked = _without_comments(snippet)
    atoms = _collect_flat_atoms(masked)
    cites = [(a, b) for a, b, kind, *_ in atoms if kind == "cmd" and _CITE_CMD_RE.match(snippet[a:b])]
    refs = list(_REF_ITEM_RE.finditer(masked))

    def ref_span(ref):
        return ref.start(), ref.end(3) + 1 if "(" not in ref[1] else ref.end()

    def context(a, b, left, right):
        return _context_match_score(masked[max(0, a - 240):a], masked[b:b + 240],
                                    rendered[max(0, left - 120):left], rendered[right:right + 120],
                                    bib_map=bib, label_map=labels)

    def choose_span(spans, left, right):
        if not spans:
            return None
        if len(spans) == 1:
            return spans[0]
        ranked = sorted(((context(a, b, left, right), (a, b)) for a, b in spans), reverse=True)
        return ranked[0][1] if ranked[0][0] > ranked[1][0] else None

    for kind, pattern in (("cite", _PDF_CITATION), ("ref", _PDF_REFERENCE)):
        for match in pattern.finditer(rendered):
            if not contains(*match.span()):
                continue
            span = None
            if kind == "cite":
                span = _match_single_citation(snippet, atoms, match[0], bib,
                                              context_before=rendered[:match.start()], context_after=rendered[match.end():],
                                              label_map=labels, full_field=True)
                if span is None and len(cites) == 1:
                    span = cites[0]
            else:
                matching = [ref for ref in refs if plain_text(_expand_refs_for_scoring(ref[0], labels), strip_numbers=False)
                            == plain_text(match[0], strip_numbers=False)]
                span = choose_span([ref_span(ref) for ref in matching], *match.span())
            if span is None:
                literal = list(re.finditer(re.escape(" ".join(match[0].split())).replace(r"\ ", r"[\s~]+"), snippet, re.I))
                if len(literal) == 1:
                    span = literal[0].span()
            absolute = tuple(start + pos for pos in span) if span else None
            return result(kind, " ".join(match[0].split()),
                          fragments(*match.span(), merge_lines=kind == "cite" and "\n" in match[0]), absolute)

    bare_refs = defaultdict(list)
    for ref in refs:
        label = labels.get(ref[3], {})
        number = label.get("number")
        if not number or ref[1].strip():
            continue
        printed = f"({number})" if ref[2].lower() == "eqref" else number
        bare_refs[printed].append(ref_span(ref))
    for printed, spans in bare_refs.items():
        for match in re.finditer(r"(?<![\w.])" + re.escape(printed) + r"(?!\w|\.\d)", rendered):
            if contains(*match.span()):
                span = choose_span(spans, *match.span())
                return result("ref", match[0], fragments(*match.span()), tuple(start + pos for pos in span) if span else None)

    # Normalize glyph by glyph so the matched PDF range still has exact display offsets.
    # Radical placement varies across PDF text layers; match the radicand with its surrounding formula.
    folded = [(i, token) for i, ch in enumerate(rendered) if (token := "." if ch == "." else _math_plain(ch))]
    compact = "".join(token for _, token in folded)
    positions = [i for i, token in folded for _ in token]
    candidates = []
    root_marker = r"[√\ufffd]" if live else "√"
    paragraph_break = r"\n[ \t\r]*\n"
    for a, b, kind, *_ in atoms:
        raw = snippet[a:b]
        math = _detect_math_expression(raw, macros) if kind == "math" else None
        if not math:
            continue
        tokens = _math_plain(raw, macros).split()
        if not tokens:
            continue
        optional_root = r"\sqrt" in raw and any(token != "sqrt" for token in tokens)
        pattern = "".join("(?:sqrt)?" if optional_root and token == "sqrt" else re.escape(token) for token in tokens)
        inner = re.sub(r"\\(?:left|right)(?![a-zA-Z])\s*", "", math["math_inner"].strip())
        prefix = re.match(r"[([{,;|!]+", inner)
        suffix = re.search(r"[)\]},;|!]+$", inner)
        # TeXpresso exposes some radicals as a missing glyph beside the radicand.
        root_prefix = root_marker + r"[\ufe00-\ufe0f]*[ \t]*\Z" if inner.startswith(r"\sqrt") else None
        before = re.split(paragraph_break, masked[max(0, a - 120):a])[-1]
        after = re.split(paragraph_break, masked[b:b + 120], maxsplit=1)[0]
        source_before = _semantic_edge_tokens(_inline_source_context(before, bib, labels))
        source_after = _semantic_edge_tokens(_inline_source_context(after, bib, labels))
        for match in re.finditer(pattern, compact):
            if ((match.start() and positions[match.start() - 1] == positions[match.start()]) or
                    (match.end() < len(positions) and positions[match.end()] == positions[match.end() - 1])):
                continue  # A token such as "approx" represents one glyph and cannot be split.
            left, right = positions[match.start()], positions[match.end() - 1] + 1
            if rendered[left:left + 1].isalnum() and left and rendered[left - 1].isalnum():
                continue
            if rendered[right - 1:right].isalnum() and rendered[right:right + 1].isalnum():
                continue
            bounds = _inline_math_bounds(rendered, left, right, prefix, suffix, root_prefix,
                                         source_before, source_after)
            if bounds is None:
                continue
            left, right, anchors = bounds
            vector_root = root_prefix is not None and rendered[left:left + 1] not in ("√", "\ufffd")
            if contains(left, right, vector_root=vector_root):
                candidates.append((context(a, b, left, right) + 3 * anchors, len(match[0]), left, right, a, b,
                                   vector_root))
    if candidates:
        best = max(candidates)
        _, _, left, right, a, b, vector_root = best
        span = None if any(candidate[:4] == best[:4] and candidate != best for candidate in candidates) else (start + a, start + b)
        selected = rendered[left:right]
        if live and span and r"\sqrt" in snippet[a:b]:
            selected = selected.replace("\ufffd", "√", snippet[a:b].count(r"\sqrt"))
        return result("math", selected, fragments(left, right, vector_root=vector_root), span)
    return None


def lookup_semantic_pdf_field(index, page, x, y, metrics, *, source_overrides=None, live_word=None,
                              sync_point=None, context_before="", context_after=""):
    live = live_word is not None
    sync_x, sync_y = sync_point if sync_point is not None else (x, y)

    def lookup(hint):
        anchor = index.inverse(page, sync_x, sync_y, None, hint, source_overrides=source_overrides,
                               context_before=context_before, context_after=context_after, live_layout=live)
        field = semantic_pdf_field(index, anchor, page, x, y, metrics, source_overrides, live=live)
        return anchor, field

    anchor, field = lookup("")
    if not field or "phrase_span" not in field:
        # A nearby word can recover an anchor after live reflow. When a field is visible,
        # use its complete text so a citation year cannot lead to the bibliography.
        hint = field["selected_text"] if field else live_word
        if hint:
            anchored, refined = lookup(hint)
            if refined and "phrase_span" in refined:
                anchor, field = anchored, refined
    return {**anchor, **field} if field else None


def _split_margin_lines(lines, pw, ph, body_x0, body_x1):
    prose_lines, margin_lines = [], []
    for ln in lines:
        x0, y0, x1, y1 = ln["bbox"]
        txt = ln["text"]
        is_digits = bool(re.fullmatch(r"\d{1,4}", txt))
        is_lineno = is_digits and (x1 <= body_x0 + 4.0 or x0 >= body_x1 - 4.0)
        is_top_pagenum = is_digits and y1 < 56.0
        is_bot_pagenum = is_digits and y0 > ph - 115.0 and abs((x0 + x1) * 0.5 - pw * 0.5) < 40.0
        is_running_hdr = is_top_pagenum or is_bot_pagenum or (
            (y1 < 50.0 or y0 > ph - 38.0)
            and len(txt) < 60
            and (x1 - x0) < pw * 0.65
            and not re.match(r"^(?:fig|table)\b", txt, re.I)
        )
        (margin_lines if is_lineno or is_running_hdr else prose_lines).append(ln)
    prose_lines.sort(key=lambda item: (round(item["baseline_y"], 1), item["bbox"][0]))
    return prose_lines, margin_lines


def _extract_pdf_lines_fast(pdf_bytes: bytes, page_num: int, *, keep_math_glyphs=False) -> tuple[list[dict], list[dict], float, float, float, float]:
    """Extract prose lines + exact char boxes + lineno margin stubs using rawdict flags=0 (ZERO image decoding)."""
    import pymupdf as fitz

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        if not 1 <= page_num <= len(doc):
            return [], [], 612.0, 792.0, 61.2, 550.8
        page = doc[page_num - 1]
        pw, ph = float(page.rect.width), float(page.rect.height)
        data = page.get_text("rawdict", flags=0)

    raw_lines: list[dict] = []
    wide_x0s: list[float] = []
    wide_x1s: list[float] = []
    for b_idx, blk in enumerate(data.get("blocks", ())):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", ()):
            spans = ln.get("spans") or []
            raw_cboxes: list[tuple[str, float, float]] = []
            for sp in spans:
                chars = sp.get("chars")
                if chars is not None:
                    sp_parts: list[str] = []
                    sp_bb = sp.get("bbox") or ln["bbox"]
                    for ch in chars:
                        c = ch.get("c") or ""
                        if not c:
                            continue
                        sp_parts.append(c)
                        cb = ch.get("bbox") or sp_bb
                        cx0, cx1 = float(cb[0]), float(cb[2])
                        if len(c) == 1:
                            raw_cboxes.append((c, cx0, cx1))
                        else:
                            step = (cx1 - cx0) / len(c)
                            for k, ch_u in enumerate(c):
                                raw_cboxes.append((ch_u, cx0 + step * k, cx0 + step * (k + 1)))
                    sp["text"] = "".join(sp_parts)
                else:
                    st = sp.get("text", "")
                    if st:
                        sb = sp.get("bbox") or ln["bbox"]
                        sx0, sx1 = float(sb[0]), float(sb[2])
                        step = (sx1 - sx0) / len(st)
                        for k, ch_u in enumerate(st):
                            raw_cboxes.append((ch_u, sx0 + step * k, sx0 + step * (k + 1)))

            raw_txt = "".join(item[0] for item in raw_cboxes)
            if not raw_txt.strip():
                continue
            lead = 0
            while lead < len(raw_cboxes) and raw_cboxes[lead][0].isspace():
                lead += 1
            trail = len(raw_cboxes)
            while trail > lead and raw_cboxes[trail - 1][0].isspace():
                trail -= 1
            cboxes = raw_cboxes[lead:trail]
            txt = "".join(item[0] for item in cboxes)
            bbox = [float(v) for v in ln["bbox"]]
            w = bbox[2] - bbox[0]
            if w >= pw * 0.35 and len(txt) >= 20:
                wide_x0s.append(bbox[0])
                wide_x1s.append(bbox[2])
            sizes = [float(s.get("size", 10.0)) for s in spans if s.get("text", "").strip() and float(s.get("size", 0)) >= 6.5]
            all_sizes = [float(s.get("size", 10.0)) for s in spans if s.get("text", "").strip()]
            fsize = _median_float(sizes or all_sizes, 10.0)
            norm_origin_ys = [
                float(s["origin"][1])
                for s in spans
                if s.get("text", "").strip()
                and float(s.get("size", 0)) >= fsize * 0.82
                and isinstance(s.get("origin"), (list, tuple))
                and len(s["origin"]) == 2
            ]
            all_origin_ys = [
                float(s["origin"][1])
                for s in spans
                if isinstance(s.get("origin"), (list, tuple)) and len(s["origin"]) == 2
            ]
            baseline_y = _median_float(norm_origin_ys or all_origin_ys, bbox[3])
            raw_lines.append({
                "bbox": bbox,
                "text": txt,
                "char_boxes": cboxes,
                "spans": spans,
                "block_idx": b_idx,
                "font_size": fsize,
                "baseline_y": baseline_y,
            })

    body_x0 = min(wide_x0s) if wide_x0s else pw * 0.10
    body_x1 = max(wide_x1s) if wide_x1s else pw * 0.90

    prose_lines, margin_lines = _split_margin_lines(raw_lines, pw, ph, body_x0, body_x1)

    # Merge same-baseline horizontal segments split by \quad / \enspace (e.g. "1" + "Introduction" in article)
    merged: list[dict] = []
    for ln in prose_lines:
        if merged:
            prev = merged[-1]
            prev_x1 = prev["bbox"][2]
            dx = ln["bbox"][0] - prev_x1
            same_base = abs(ln["baseline_y"] - prev["baseline_y"]) <= 2.5
            same_size = abs(ln["font_size"] - prev["font_size"]) <= 2.5
            is_short_prefix = len(prev["text"]) <= 18 and (prev_x1 - prev["bbox"][0]) <= 95.0
            max_gap = max(24.0, prev["font_size"] * 1.8) if is_short_prefix else 10.0
            if same_base and same_size and -2.0 <= dx <= max_gap:
                sep = " " if (dx > 1.0 and not prev["text"].endswith(" ") and not ln["text"].startswith(" ")) else ""
                prev["text"] = prev["text"] + sep + ln["text"]
                sep_cbox = [(" ", prev_x1, ln["bbox"][0])] if sep else []
                prev["char_boxes"] = list(prev["char_boxes"]) + sep_cbox + list(ln["char_boxes"])
                prev["bbox"] = [
                    min(prev["bbox"][0], ln["bbox"][0]),
                    min(prev["bbox"][1], ln["bbox"][1]),
                    max(prev_x1, ln["bbox"][2]),
                    max(prev["bbox"][3], ln["bbox"][3]),
                ]
                spacer = [{
                    "text": sep,
                    "size": prev["font_size"],
                    "font": "",
                    "flags": 0,
                    "bbox": [prev_x1, prev["bbox"][1], ln["bbox"][0], prev["bbox"][3]],
                }] if sep else []
                prev["spans"] = list(prev["spans"]) + spacer + list(ln["spans"])
                continue
        merged.append(ln)

    return (merged if keep_math_glyphs else _without_math_stubs(merged)), margin_lines, pw, ph, body_x0, body_x1


def _without_math_stubs(merged):
    # The prose editor skips tiny inline math stubs (such as a separate radical above its host line).
    cleaned: list[dict] = []
    n_merged = len(merged)
    for idx, ln in enumerate(merged):
        lx0, ly0, lx1, ly1 = ln["bbox"]
        lw = lx1 - lx0
        txt = ln["text"]
        if lw <= 20.0 and len(txt) <= 3:
            has_letters = bool(re.search(r"[A-Za-z]", txt))
            is_math_stub = False
            for j in range(max(0, idx - 3), min(n_merged, idx + 4)):
                if j == idx:
                    continue
                other = merged[j]
                ox0, oy0, ox1, oy1 = other["bbox"]
                if (ox1 - ox0) < 80.0 or len(other["text"]) < 12:
                    continue
                if lx0 < (ox0 - 2.0) or lx1 > (ox1 + 2.0):
                    continue
                if has_letters and (lx0 - ox0) <= 14.0:
                    continue
                ofs = other["font_size"]
                v_near = (ly0 <= oy1 + ofs * 0.45) and (ly1 >= oy0 - ofs * 0.45)
                b_near = abs(ln["baseline_y"] - other["baseline_y"]) <= max(10.0, ofs * 0.95)
                if v_near and b_near:
                    is_math_stub = True
                    break
            if is_math_stub:
                continue
        cleaned.append(ln)

    return cleaned


def _find_enclosing_scoped_command(full_text: str, line_start_off: int, line_end_off: int, word: str,
                                   pattern=_SCOPED_TEXT_CMD_RE) -> tuple[int, int, str] | None:
    """If line lies inside \\caption{...}, \\title{...}, or \\section*{...}, return (start, end, block_kind)."""
    matches = []
    for m in pattern.finditer(full_text, 0, line_end_off):
        open_b = m.end() - 1
        line_s = full_text.rfind("\n", 0, m.start()) + 1
        if _find_inline_percent_offset(full_text[line_s:m.start()]) < 0:
            close_b = _scan_balanced_group(full_text, open_b, "{", "}")
            if close_b > max(open_b + 1, line_start_off) and full_text[close_b - 1] == "}":
                cmd = m.group("cmd").lower()
                kind = ("metadata" if pattern is _METADATA_CMD_RE else "caption" if cmd == "caption"
                        else "title" if cmd in ("title", "shorttitle") else "heading")
                matches.append((open_b + 1, close_b - 1, kind))
    return max(matches, key=lambda hit: (_lexical_overlap_score(word, full_text[hit[0]:hit[1]]),
                                         hit[0] - hit[1]), default=None)


def _find_title_command(full_text: str, command="title") -> tuple[int, int] | None:
    """Locate a title declaration outside comments."""
    head = full_text[:8000]
    for m in re.finditer(r"\\" + command + r"\*?\s*(?:\[[^\]]*\]\s*)?\{", head):
        line_s = head.rfind("\n", 0, m.start()) + 1
        if re.search(r"(?<!\\)%", head[line_s:m.start()]):
            continue
        open_b = m.end() - 1
        close_b = _scan_balanced_group(full_text, open_b, "{", "}")
        if close_b > open_b + 1:
            return open_b + 1, close_b - 1
    return None


def _without_comments(source):
    # Retain offsets and line numbering for the edit span and SyncTeX.
    return re.sub(r"\\[^\n]|%[^\n]*", lambda m: " " * len(m[0]) if m[0].startswith("%") else m[0], source)


def region_only_boxes(index):
    """Find compact SyncTeX boxes belonging to tables and display formulas."""
    boxes = defaultdict(list)
    for key, nodes in index.by_file.items():
        path = Path(nodes[0][1])
        if path.suffix.lower() not in (".tex", ".ltx"):
            continue
        try:
            source = _without_comments(decode_source(path.read_bytes())[0])
        except OSError:
            continue
        lines = set()
        for pattern in (_DISPLAY_MATH_RE, _TABLE_ENV_RE):
            for block in pattern.finditer(source):
                opening = re.match(r"\\begin\s*\{[^{}]+\}|\\\[|\$\$", block[0])
                start = block.start() + (opening.end() if opening else 0)
                while start < block.end() and source[start].isspace():
                    start += 1
                lines.update(range(source.count("\n", 0, start) + 1, source.count("\n", 0, block.end()) + 2))
        for line in lines:
            for page, _, _, rect, kind in index.by_source_line[key].get(line, ()):
                if kind != "[" and rect[2] < 350 and 0 < rect[3] < 40:
                    boxes[page].append(rect)
    return boxes


def _table_cells(source, table):
    pos, end = table.span(2)
    if table[1] in ("tabular*", "tabularx"):
        width = re.match(r"\s*\{", source[pos:end])
        if not width:
            return
        pos = _scan_balanced_group(source, pos + width.end() - 1)
    columns = re.match(r"\s*(?:\[[^\]]*\]\s*)?\{", source[pos:end])
    if not columns:
        return
    pos = _scan_balanced_group(source, pos + columns.end() - 1)
    start, depth, row = pos, 0, []
    for token in _ALIGNMENT_TOKEN.finditer(source, pos, end):
        value = token[0]
        if value == "{":
            depth += 1
        elif value == "}":
            depth -= 1
        elif not depth and (value == "&" or value.startswith(r"\\")):
            row.append((_TABLE_RULE_RE.match(source, start, token.start()).end(), token.start()))
            start = token.end()
            if value != "&":
                yield row
                row = []
    if start <= end:
        yield [*row, (_TABLE_RULE_RE.match(source, start, end).end(), end)]


def _table_cell_scope(source, table, start, end, word, clicked_line, page_lines, x):
    rows = [row for row in _table_cells(source, table) if row[0][0] <= end and row[-1][1] >= start]
    candidates = [(a, b) for row in rows for a, b in row if a < b and source[a:b].strip()]
    if not candidates:
        return None
    normalized = str.casefold
    query = normalized(word.strip())
    scores = [max(_lexical_overlap_score(word, source[a:b]),
                  float(bool(query and query in normalized(plain_text(source[a:b], strip_numbers=False)))))
              for a, b in candidates]
    best = max(scores)
    matches = [cell for cell, score in zip(candidates, scores) if score == best]
    if len(matches) > 1:
        # A repeated value on the same row is disambiguated by its PDF occurrence.
        hits = []
        baseline = clicked_line["baseline_y"]
        for line in page_lines:
            if abs(line["baseline_y"] - baseline) > 3:
                continue
            xs = pdf_line_metric(line)["char_xs_bp"]
            if query:
                hits.extend((xs[m.start()] + xs[m.end()]) / 2 for m in re.finditer(re.escape(query), normalized(line["text"])))
        if len(hits) == len(matches):
            occurrence, _ = min(enumerate(sorted(hits)), key=lambda item: abs(item[1] - x))
            return (*matches[occurrence], "cell")
        exact = [pair for pair in matches if pair[0] <= start < end <= pair[1]]
        if len(exact) != 1:
            return None
        matches = exact
    return (*matches[0], "cell")


def _detect_prefix_weight_style(first_line: dict, prefix_len: int) -> tuple[str, str]:
    if prefix_len <= 0:
        return "normal", "normal"
    total = 0
    bold_c = 0
    italic_c = 0
    seen = 0
    for sp in first_line.get("spans") or ():
        txt = sp.get("text", "")
        if not txt:
            continue
        if seen >= prefix_len:
            break
        eff = txt[:max(0, prefix_len - seen)]
        seen += len(txt)
        n = len(eff.strip())
        if n <= 0:
            continue
        total += n
        if _span_is_bold(sp):
            bold_c += n
        if _span_is_italic(sp):
            italic_c += n
    if total == 0:
        return "normal", "normal"
    return ("bold" if bold_c >= total * 0.5 else "normal"), ("italic" if italic_c >= total * 0.55 else "normal")


def _span_is_bold(span: dict) -> bool:
    flags = int(span.get("flags") or 0)
    if flags & 16:
        return True
    fname = str(span.get("font") or "").lower()
    return bool(re.search(r"bold|bx|cmb|medi|demi|semibold|black|heavy", fname))


def _span_is_italic(span: dict) -> bool:
    flags = int(span.get("flags") or 0)
    fname = str(span.get("font") or "").lower()
    # Exclude pure math-italic fonts when judging prose italic
    if re.search(r"(?:cmmi|mtmi|ntxmi|txmi|pxmi|math)", fname):
        return False
    if flags & 2:
        return True
    return bool(re.search(r"italic|ital|oblique|slant|ti\d*$|it\d*$|sl\d*$", fname))


def _line_weight_style(line_info: dict, *, skip_chars: int = 0) -> tuple[str, str]:
    total = 0
    bold_c = 0
    italic_c = 0
    seen = 0
    for sp in line_info.get("spans") or ():
        txt = sp.get("text", "")
        if not txt:
            continue
        end_pos = seen + len(txt)
        if end_pos <= skip_chars:
            seen = end_pos
            continue
        effective = txt[max(0, skip_chars - seen):]
        seen = end_pos
        n = len(effective.strip())
        if n <= 0:
            continue
        total += n
        if _span_is_bold(sp):
            bold_c += n
        if _span_is_italic(sp):
            italic_c += n
    if total == 0:
        return "normal", "normal"
    return ("bold" if bold_c >= total * 0.5 else "normal"), ("italic" if italic_c >= total * 0.55 else "normal")


def _detect_block_weight_style(para_lines: list[dict], *, prefix_len: int = 0) -> tuple[str, str]:
    total = 0
    bold_c = 0
    italic_c = 0
    for idx, ln in enumerate(para_lines):
        skip = prefix_len if idx == 0 else 0
        seen = 0
        for sp in ln.get("spans") or ():
            txt = sp.get("text", "")
            if not txt:
                continue
            end_pos = seen + len(txt)
            if end_pos <= skip:
                seen = end_pos
                continue
            eff = txt[max(0, skip - seen):]
            seen = end_pos
            n = len(eff.strip())
            if n <= 0:
                continue
            total += n
            if _span_is_bold(sp):
                bold_c += n
            if _span_is_italic(sp):
                italic_c += n
    if total == 0:
        return "normal", "normal"
    return ("bold" if bold_c >= total * 0.5 else "normal"), ("italic" if italic_c >= total * 0.55 else "normal")


def _extract_auto_prefix(first_line_text: str, tex_snippet: str, block_kind: str) -> str:
    if block_kind not in ("heading", "caption") or not first_line_text:
        return ""
    tex_plain = plain_text(tex_snippet, strip_numbers=False)
    opening_words = tex_plain.split()
    if opening_words:
        first_w = opening_words[0]
        if len(first_w) >= 2:
            m = re.search(rf"(?<![A-Za-z0-9]){re.escape(first_w)}", first_line_text[:48], re.I)
            if m and m.start() > 0:
                cand = first_line_text[:m.start()]
                if len(cand.strip()) >= 1 and len(cand) <= 32:
                    return cand
    if block_kind == "caption":
        cm = re.match(r"^((?:Figure|Fig\.?|Table|Tab\.?|FIGURE|TABLE)\s+[A-Za-z0-9.]+[:.\s]+)", first_line_text)
        if cm:
            return cm.group(1)
    elif block_kind == "heading":
        hm = re.match(r"^((?:Appendix\s+[A-Z]|[A-Z0-9]+(?:\.[A-Z0-9]+)*)\.?\s+)", first_line_text)
        if hm:
            return hm.group(1)
    return ""


def _atom_to_words(raw: str, kind: str, *, bib_map=None, macros=None, label_map=None) -> list[str]:
    if kind == "math":
        mp = _math_plain(raw, macros)
        return plain_text(mp, strip_numbers=False).split() if mp else []
    if kind == "cmd":
        cm = _ANY_CITE_RE.search(raw)
        if cm:
            keys = [k.strip() for k in cm.group(2).split(",") if k.strip()]
            cp = _cite_keys_plain(keys, bib_map)
            return plain_text(cp, strip_numbers=False).split() if cp else []
        if _ANY_REF_RE.search(raw):
            rp = _expand_refs_for_scoring(raw, label_map)
            return plain_text(rp, strip_numbers=False).split()
    return plain_text(raw, strip_numbers=False).split()


def _clip_tex_to_visible_slice(
    tex_snippet: str,
    rendered_para_str: str,
    *,
    bib_map=None,
    macros=None,
    label_map=None,
) -> tuple[int, int] | None:
    """Clip a cross-page LaTeX paragraph to ONLY the visible atoms rendered on the clicked page."""
    raw_atoms = _top_level_atoms(tex_snippet)
    content_atoms = [(s, e, k) for s, e, k in raw_atoms if k not in ("space", "comment")]
    if len(content_atoms) < 2:
        return None

    atom_words: list[str] = []
    word_to_atom: list[int] = []
    for idx, (a_s, a_e, a_k) in enumerate(content_atoms):
        wlist = _atom_to_words(tex_snippet[a_s:a_e], a_k, bib_map=bib_map, macros=macros, label_map=label_map)
        for w in wlist:
            atom_words.append(w)
            word_to_atom.append(idx)

    # Normalize PDF hyphenated line-breaks (e.g. "super- exponentially" -> "superexponentially" / words)
    vis_clean = re.sub(r"([A-Za-z])-\s+([A-Za-z])", r"\1\2", rendered_para_str)
    vis_words = plain_text(vis_clean, strip_numbers=False).split()
    if not atom_words or not vis_words:
        return None

    matcher = SequenceMatcher(None, atom_words, vis_words, autojunk=False)
    blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
    if not blocks:
        return None

    # Filter isolated 1-word noise matches when substantial multi-word anchors exist
    strong = [b for b in blocks if b.size >= 2]
    if strong:
        first_strong_a = strong[0].a
        last_strong_a = strong[-1].a + strong[-1].size
        filtered = [
            b for b in blocks
            if b.size >= 2 or (first_strong_a - 4 <= b.a <= last_strong_a + 4)
        ]
    else:
        filtered = blocks

    if not filtered:
        return None

    first_w_idx = filtered[0].a
    last_w_idx = filtered[-1].a + filtered[-1].size - 1
    first_atom_idx = word_to_atom[first_w_idx]
    last_atom_idx = word_to_atom[last_w_idx]

    # Extend 1-2 atoms if leading/trailing visible words sit on a punctuation/math atom right beside the match
    if filtered[0].b == 0 and first_atom_idx == 0:
        rel_s = 0
    else:
        rel_s = content_atoms[first_atom_idx][0]

    if filtered[-1].b + filtered[-1].size >= len(vis_words) and last_atom_idx == len(content_atoms) - 1:
        rel_e = len(tex_snippet)
    else:
        rel_e = content_atoms[last_atom_idx][1]
        # Attach immediately following punctuation atom (e.g. '.' after \citep{...} or last word)
        vis_tail = rendered_para_str.rstrip()
        if rel_e < len(tex_snippet) and vis_tail:
            nxt_ch = tex_snippet[rel_e]
            if nxt_ch in ".,;:!?)']\"" and vis_tail.endswith(nxt_ch):
                rel_e += 1

    # Trim whitespace and verify strict brace balance (top-level atoms guarantee balance)
    seg = tex_snippet[rel_s:rel_e]
    rel_s += len(seg) - len(seg.lstrip())
    rel_e -= len(seg) - len(seg.rstrip())
    if rel_e <= rel_s or not _is_brace_balanced(tex_snippet[rel_s:rel_e]):
        return None
    if rel_s == 0 and rel_e == len(tex_snippet):
        return None
    return rel_s, rel_e


def _paragraph_pages_from_synctex(synctex_index, file_path: str, start_line: int, end_line: int) -> set[int]:
    pages: set[int] = set()
    by_sl = getattr(synctex_index, "by_source_line", None)
    if not isinstance(by_sl, dict):
        return pages
    norm_key = os.path.normcase(str(Path(file_path).resolve()))
    line_map = by_sl.get(norm_key)
    if not line_map:
        target_name = Path(file_path).name.lower()
        for k, lm in by_sl.items():
            if Path(k).name.lower() == target_name:
                line_map = lm
                break
    if not line_map:
        return pages
    for ln in range(start_line, end_line + 1):
        for node in line_map.get(ln, ()):
            pages.add(int(node[0]))
    return pages


def _is_inside_non_prose_env(lines: list[str], target_line: int) -> bool:
    stack: list[str] = []
    env_begin = re.compile(r"\\begin\s*\{([a-zA-Z*]+)\}")
    env_end = re.compile(r"\\end\s*\{([a-zA-Z*]+)\}")
    for ln in lines[: max(0, target_line)]:
        clean = _strip_tex_comment(ln)
        for bm in env_begin.finditer(clean):
            stack.append(bm.group(1))
        for em in env_end.finditer(clean):
            for idx in range(len(stack) - 1, -1, -1):
                if stack[idx] == em.group(1):
                    del stack[idx]
                    break
    return any(env in _NON_PROSE_ENVS for env in stack)


def _find_inline_percent_offset(line: str) -> int:
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "%":
            return i
        i += 1
    return -1


def _word_at_x(line_info: dict, x_bp: float) -> tuple[str, int]:
    """Return (word_near_x, char_offset_in_line) by interpolating across spans on clicked line."""
    cursor = 0
    full_txt = line_info["text"]
    best_offset = 0
    found = False
    for sp in line_info.get("spans") or ():
        stxt = sp.get("text", "")
        if not stxt:
            continue
        sx0, _, sx1, _ = sp["bbox"]
        if x_bp <= sx0:
            best_offset = cursor
            found = True
            break
        if sx0 <= x_bp <= sx1:
            frac = (x_bp - sx0) / max(1.0, sx1 - sx0)
            best_offset = cursor + int(round(frac * len(stxt)))
            found = True
            break
        cursor += len(stxt)
    if not found:
        best_offset = len(full_txt)
    if line_info.get("metric") and (positions := line_info["metric"]["char_xs_bp"]):
        best_offset = min(range(len(positions)), key=lambda i: abs(positions[i] - x_bp))
    best_offset = max(0, min(len(full_txt), best_offset))

    # Extract word around best_offset
    lo = best_offset
    while lo > 0 and not full_txt[lo - 1].isspace():
        lo -= 1
    hi = best_offset
    while hi < len(full_txt) and not full_txt[hi].isspace():
        hi += 1
    return full_txt[lo:hi].strip(".,;:()[]{}"), best_offset


def _turbo_line(metric):
    bbox = [metric["x0_bp"], metric["y0_bp"], metric["x1_bp"], metric["y1_bp"]]
    return {"bbox": bbox, "text": metric["text"], "baseline_y": metric["baseline_y_bp"],
            "font_size": max(8.0, bbox[3] - bbox[1]), "spans": [], "metric": metric}


def turbo_word_at(lines, x, y):
    hits = [line for line in lines if line["y0_bp"] - 2 <= y <= line["y1_bp"] + 2
            and line["x0_bp"] - 3 <= x <= line["x1_bp"] + 3]
    if not hits:
        return ""
    nearest = min(hits, key=lambda line: abs((line["y0_bp"] + line["y1_bp"]) / 2 - y))
    return _word_at_x(_turbo_line(nearest), x)[0]


def resolve_paragraph_edit_anchor(
    snapshot,
    page: int,
    x_bp: float,
    y_bp: float,
    clicked_word: str,
    project_root: Path,
    main_tex_path: Path,
    *,
    source_overrides=None,
    live_lines=None,
    source_window=False,
) -> dict:
    """Resolve a single PDF click into a paragraph-level Word-like in-place editing anchor (< 50 ms)."""
    if live_lines is None:
        rows, margin_lines, _, _, body_x0, body_x1 = _extract_pdf_lines_fast(snapshot.pdf, page, keep_math_glyphs=True)
        prose_lines = _without_math_stubs(rows)
    else:
        pw, ph = snapshot.page_sizes[page - 1]
        lines = [_turbo_line(line) for line in live_lines if line["text"].strip()]
        wide = [ln["bbox"] for ln in lines if ln["bbox"][2] - ln["bbox"][0] >= pw * 0.35 and len(ln["text"]) >= 20]
        body_x0 = min((box[0] for box in wide), default=pw * 0.10)
        body_x1 = max((box[2] for box in wide), default=pw * 0.90)
        prose_lines, margin_lines = _split_margin_lines(lines, pw, ph, body_x0, body_x1)
        if not wide and prose_lines:
            body_x0 = min(ln["bbox"][0] for ln in prose_lines)
            body_x1 = max(ln["bbox"][2] for ln in prose_lines)

    def reject(reason: str, file_str: str = "", line_no: int = 1) -> dict:
        return {
            "direct_editable": False,
            "direct_edit_reason": reason,
            "file": file_str,
            "line": line_no,
            "edit_span": {"start": 0, "end": 0},
            "phrase_span": [0, 0],
            "tex_snippet": "",
            "source_sha256": "",
            "paragraph_box_bp": [round(x_bp, 2), round(y_bp, 2), round(x_bp, 2), round(y_bp, 2)],
            "font_size_bp": 10.0,
            "line_height_bp": 11.8,
            "first_baseline_y_bp": round(y_bp, 2),
            "font_ascent_bp": 7.2,
            "line_count": 0,
            "last_line_width_ratio": 0.0,
            "first_line_indent_bp": 0.0,
            "caret_text_offset": 0,
            "clicked_line_index": 0,
            "clicked_char_in_line": 0,
            "is_page_slice": False,
            "block_kind": "prose",
            "prefix_text": "",
            "prefix_weight": "normal",
            "prefix_style": "normal",
            "font_weight": "normal",
            "font_style": "normal",
            "text_align": "justify",
            "pdf_lines": [],
            "available_cites": [],
            "available_labels": [],
            "math_macros": {},
            "style_context": {"bold": False, "italic": False, "underline": False, "strike": False, "color": "", "is_note": False},
        }

    # 1. Only a running title with its own declaration is editable in the margin.
    running_title = None
    for mln in margin_lines:
        mx0, my0, mx1, my1 = mln["bbox"]
        if (mx0 - 3.0) <= x_bp <= (mx1 + 3.0) and (my0 - 2.0) <= y_bp <= (my1 + 2.0):
            main = Path(main_tex_path).resolve()
            source = decode_source(_source_bytes(main, source_overrides))[0]
            span = _find_title_command(source, "shorttitle")
            if span and _lexical_overlap_score(mln["text"], source[slice(*span)]) >= 0.85:
                running_title = (*span, "title")
                prose_lines = [mln]
                break
            return reject("此处为模板自动生成内容（页眉/行号/页码），无法原地编辑")

    # 2. Locate clicked prose line on page (require horizontal proximity so margin/lineno clicks reject cleanly)
    clicked_idx = None
    best_dist = 1e9
    for idx, ln in enumerate(prose_lines):
        lx0, ly0, lx1, ly1 = ln["bbox"]
        if live_lines is None and (lx0 - 6.0) <= x_bp <= (lx1 + 6.0) and (ly0 - 4.0) <= y_bp <= (ly1 + 4.0):
            clicked_idx = idx
            break
        dy = 0.0 if ly0 <= y_bp <= ly1 else min(abs(y_bp - ly0), abs(y_bp - ly1))
        dx = 0.0 if lx0 <= x_bp <= lx1 else min(abs(x_bp - lx0), abs(x_bp - lx1))
        dist = dy * 2.0 + dx * 0.5
        if dy <= 10.0 and dx <= 12.0 and dist < best_dist:
            best_dist = dist
            clicked_idx = idx

    if clicked_idx is None:
        return reject("请点击正文段落文字以原地编辑")

    clicked_line = prose_lines[clicked_idx]
    if clicked_line is not None:
        norm_clicked = clicked_line["text"].strip().lower()
        if norm_clicked in _BOILERPLATE_LABELS or norm_clicked.startswith("key words:"):
            if norm_clicked in _BOILERPLATE_LABELS or x_bp <= clicked_line["bbox"][0] + 62.0:
                return reject("此处为模板自动生成栏目标题（如 Key words），无法原地编辑")

    inferred_word = ""
    char_in_line = 0
    if clicked_line is not None:
        inferred_word, char_in_line = _word_at_x(clicked_line, x_bp)
    query_word = (inferred_word if live_lines is not None else "") or (clicked_word or "").strip() or inferred_word

    root = Path(project_root).resolve()
    main_path = Path(main_tex_path).resolve()
    if not source_window and not running_title:
        metrics = live_lines
        if metrics is None:
            metrics = [pdf_line_metric(row, semantic=True) for row in rows]
        field = lookup_semantic_pdf_field(snapshot.index, page, x_bp, y_bp, metrics, source_overrides=source_overrides,
                                          live_word=query_word if live_lines is not None else None)
        if field and field.get("direct_editable") and field.get("phrase_span"):
            field_file = Path(field["file"]).resolve()
            if field_file.is_relative_to(root) and field_file.suffix.lower() in (".tex", ".ltx") and is_content_source(field_file):
                raw = _source_bytes(field_file, source_overrides)
                source = decode_source(raw)[0]
                a, b = field["phrase_span"]
                rects = field["rects_bp"]
                return {**field, "block_kind": "math" if field.get("is_math") else "prose", "file": str(field_file),
                        "line": source.count("\n", 0, a) + 1, "edit_span": [a, b],
                        "byte_span": field.get("phrase_byte_span"), "tex_snippet": field["phrase_tex"],
                        "source_sha256": hashlib.sha256(raw).hexdigest(),
                        "paragraph_box_bp": [min(rx for rx, _, _, _ in rects), min(ry for _, ry, _, _ in rects),
                                             max(rx + rw for rx, _, rw, _ in rects), max(ry + rh for _, ry, _, rh in rects)],
                        **({"line_ending": "\r\n"} if "\r\n" in source else {})}

    # 3. Resolve the prose or structural source span using the clicked word as a hint.
    inv = snapshot.index.inverse(page, x_bp, y_bp, None, query_word,
                                 source_overrides=source_overrides, live_layout=live_lines is not None)
    raw_file = Path(inv["file"]).resolve()
    target_file = raw_file if (not running_title and raw_file.is_relative_to(root) and raw_file.is_file()) else main_path

    if (
        not target_file.is_relative_to(root)
        or not target_file.is_file()
        or target_file.suffix.lower() not in (".tex", ".ltx")
        or not is_content_source(target_file)
    ):
        return reject("此处位于只读模板或外部文件，无法原地编辑", str(target_file), int(inv.get("line_start") or 1))

    raw_bytes = _source_bytes(target_file, source_overrides)
    source_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    full_text, encoding = decode_source(raw_bytes)
    lines = [ln.removesuffix("\r") for ln in full_text.split("\n")]
    line_offsets = [0, *(m.end() for m in re.finditer("\n", full_text))]

    line_no = max(1, min(len(lines), int(inv.get("line_start") or 1)))
    p_span = inv.get("phrase_span")
    if (
        raw_file == target_file
        and isinstance(p_span, list)
        and len(p_span) == 2
        and 0 <= p_span[0] < p_span[1] <= len(full_text)
    ):
        anchor_s_off, anchor_e_off = int(p_span[0]), int(p_span[1])
        line_no = max(1, min(len(lines), full_text.count("\n", 0, anchor_s_off) + 1))
    else:
        anchor_s_off = line_offsets[line_no - 1]
        anchor_e_off = anchor_s_off + len(lines[line_no - 1])

    # 4. Scope to \caption{}/\section{}/\title{} OR guard metadata/preamble OR expand prose paragraph
    scoped = running_title or _find_enclosing_scoped_command(full_text, anchor_s_off, anchor_e_off, query_word)
    if scoped is None and page == 1:
        title_span = _find_title_command(full_text)
        if title_span is not None:
            ts, te = title_span
            t_ov = _lexical_overlap_score(clicked_line["text"], full_text[ts:te])
            cur_ov = _lexical_overlap_score(clicked_line["text"], lines[line_no - 1])
            if t_ov >= 0.50 and (
                clicked_line["font_size"] >= 12.5
                or bool(_PARA_BOUNDARY_CMD_RE.match(lines[line_no - 1]))
                or t_ov > cur_ov + 0.15
            ):
                scoped = (ts, te, "title")

    if scoped is None:
        scoped = _find_enclosing_scoped_command(full_text, anchor_s_off, anchor_e_off, query_word, _METADATA_CMD_RE)
    math = None
    if scoped is None:
        masked = _without_comments(full_text)
        for table in _TABLE_ENV_RE.finditer(masked):
            if table.start(2) < anchor_e_off and anchor_s_off < table.end(2):
                scoped = (*table.span(), "table") if source_window else _table_cell_scope(
                    masked, table, anchor_s_off, anchor_e_off, query_word, clicked_line, prose_lines, x_bp)
                if scoped is None:
                    return reject("请点击表格单元格中的内容", str(target_file), line_no)
                break
        if scoped is None:
            for block in _DISPLAY_MATH_RE.finditer(masked):
                if block.start() < anchor_e_off and anchor_s_off < block.end():
                    math = _detect_math_expression(full_text[slice(*block.span())], inv.get("math_macros"))
                    if math:
                        scoped = (*block.span(), "math")
                        break
    if scoped is None:
        doc_begin = full_text.find(r"\begin{document}")
        if doc_begin >= 0 and anchor_s_off < doc_begin:
            return reject("此处位于导言区元数据，请通过源码或批注修改", str(target_file), line_no)

    is_scoped_cmd = scoped is not None
    if scoped is not None:
        span_start, span_end, block_kind = scoped
        start_line = full_text.count("\n", 0, span_start) + 1
        end_line = full_text.count("\n", 0, span_end) + 1
    else:
        block_kind = "prose"
        if _is_inside_non_prose_env(lines, line_no):
            return reject("独立公式或表格请通过右键或公式编辑器修改", str(target_file), line_no)
        cur_stripped = lines[line_no - 1].strip()
        if not cur_stripped or cur_stripped.startswith("%") or (
            _PARA_BOUNDARY_CMD_RE.match(lines[line_no - 1]) and not cur_stripped.startswith(r"\item")
        ):
            return reject("此处为结构命令或注释行，无法作为正文段落原地编辑", str(target_file), line_no)

        # Expand upward to start of paragraph
        p_start = line_no
        while p_start > 1:
            if lines[p_start - 1].lstrip().startswith(r"\item"):
                break
            prev = lines[p_start - 2]
            prev_s = prev.strip()
            if not prev_s or prev_s.startswith("%") or _PARA_BOUNDARY_CMD_RE.match(prev):
                break
            p_start -= 1
        if p_start < line_no:
            # A multi-line heading's closing line can look like ordinary prose.
            previous = _find_enclosing_scoped_command(full_text, line_offsets[p_start - 1], line_offsets[p_start], "")
            if previous and previous[1] < line_offsets[line_no - 1]:
                p_start = full_text.count("\n", 0, previous[1]) + 2

        # Expand downward to end of paragraph
        p_end = line_no
        while p_end < len(lines):
            nxt = lines[p_end]
            nxt_s = nxt.strip()
            if not nxt_s or nxt_s.startswith("%") or _PARA_BOUNDARY_CMD_RE.match(nxt) or nxt_s.startswith(r"\item"):
                break
            p_end += 1

        span_start = line_offsets[p_start - 1]
        last_line_str = lines[p_end - 1]
        pct = _find_inline_percent_offset(last_line_str)
        last_code_len = pct if pct >= 0 else len(last_line_str)
        span_end = line_offsets[p_end - 1] + last_code_len
        # Strip leading \item[...] / \item prefix if clicked inside an item
        item_m = re.match(r"^[ \t]*\\item(?:\[[^\]]*\])?[ \t]*", full_text[span_start:span_end])
        if item_m:
            span_start += item_m.end()
        start_line = p_start
        end_line = p_end

    # Trim leading/trailing whitespace cleanly
    seg = full_text[span_start:span_end]
    lead = len(seg) - len(seg.lstrip())
    trail = len(seg) - len(seg.rstrip())
    span_start += lead
    span_end -= trail
    if span_end <= span_start:
        return reject("未定位到可编辑的正文段落", str(target_file), line_no)
    hierarchy = (_heading_context(full_text, span_start, span_end, query_word) if block_kind == "heading" else
                 _heading_context(full_text, anchor_s_off, anchor_e_off, query_word))

    para_start, para_end = span_start, span_end
    tex_snippet = full_text[span_start:span_end]
    if block_kind == "cell":
        # PyMuPDF sometimes emits several adjacent cells as one line.
        plain = plain_text(tex_snippet, strip_numbers=False).strip()
        metric = pdf_line_metric(clicked_line)
        positions = metric["char_xs_bp"]
        matches = list(re.finditer(re.escape(plain), clicked_line["text"], re.I)) if plain else []
        if matches:
            match = min(matches, key=lambda m: abs((positions[m.start()] + positions[m.end()]) / 2 - x_bp))
            a, b = match.span()
            clicked_line = {**clicked_line, "text": match[0],
                            "bbox": [positions[a], metric["y0_bp"], positions[b], metric["y1_bp"]],
                            "char_boxes": [(metric["text"][i], positions[i], positions[i + 1]) for i in range(a, b)]}
            clicked_line.pop("metric", None)
    macros = inv.get("math_macros") or {}
    bib_map = snapshot.index._get_bib_map()
    label_map = snapshot.index._get_label_map()

    # Guard against clicking boilerplate text that didn't match the resolved paragraph
    if clicked_line is not None and not is_scoped_cmd and len(clicked_line["text"]) >= 4:
        norm_line = clicked_line["text"].strip().lower()
        if norm_line in _BOILERPLATE_LABELS:
            return reject("此处为模板自动生成内容，无法原地编辑", str(target_file), start_line)
        overlap = _lexical_overlap_score(
            clicked_line["text"], tex_snippet, bib_map=bib_map, macros=macros, label_map=label_map
        )
        if overlap < 0.20 and not ("$" in tex_snippet or _ANY_CITE_RE.search(tex_snippet) or _ANY_REF_RE.search(tex_snippet)):
            return reject("此处由模板自动生成，无法原地编辑", str(target_file), start_line)

    if source_window:
        return {"direct_editable": True, "file": str(target_file), "line": start_line,
                "edit_span": [span_start, span_end], "tex_snippet": tex_snippet, "source_sha256": source_sha256,
                **hierarchy,
                **({"line_ending": "\r\n"} if "\r\n" in full_text else {})}

    # 5. Compute rendered PDF paragraph_box_bp, typography, prefix, and cross-page slicing
    base_size = clicked_line["font_size"]
    prelim_prefix = _extract_auto_prefix(clicked_line["text"], tex_snippet, block_kind)
    clicked_w, clicked_st = _line_weight_style(clicked_line, skip_chars=len(prelim_prefix))
    col_x0, col_x1 = body_x0, body_x1
    col_w = max(1.0, col_x1 - col_x0)
    col_center = (col_x0 + col_x1) * 0.5
    max_vgap = max(6.0, base_size * 0.72)

    def _is_centered_line(ln_item: dict) -> bool:
        lw = ln_item["bbox"][2] - ln_item["bbox"][0]
        if lw >= col_w - 18.0:
            return False
        mid = (ln_item["bbox"][0] + ln_item["bbox"][2]) * 0.5
        return abs(mid - col_center) <= 14.0 and (ln_item["bbox"][0] - col_x0) >= 18.0

    clicked_is_centered = _is_centered_line(clicked_line)

    top_i = clicked_idx
    while top_i > 0 and block_kind not in ("cell", "math"):
        cur_ln = prose_lines[top_i]
        prev_ln = prose_lines[top_i - 1]
        vgap = cur_ln["bbox"][1] - prev_ln["bbox"][3]
        bdelta = cur_ln["baseline_y"] - prev_ln["baseline_y"]
        if vgap > max_vgap or bdelta < 2.0:
            break
        if abs(prev_ln["font_size"] - base_size) > 1.8:
            break
        if min(cur_ln["bbox"][2], prev_ln["bbox"][2]) <= max(cur_ln["bbox"][0], prev_ln["bbox"][0]):
            break
        if block_kind == "heading":
            prev_pre = _extract_auto_prefix(prev_ln["text"], tex_snippet, block_kind)
            prev_w, prev_st = _line_weight_style(prev_ln, skip_chars=len(prev_pre))
            if prev_w != clicked_w or prev_st != clicked_st or vgap > 4.0:
                break
            if clicked_is_centered != _is_centered_line(prev_ln):
                break
        elif block_kind == "prose":
            if _is_centered_line(prev_ln) and not clicked_is_centered:
                break
            prev_w, prev_st = _line_weight_style(prev_ln)
            prev_is_short = (prev_ln["bbox"][2] - prev_ln["bbox"][0]) < col_w * 0.75
            if prev_is_short and ((prev_w == "bold" and clicked_w == "normal") or (prev_st == "italic" and clicked_st == "normal")):
                break
            if (cur_ln["bbox"][0] - col_x0) > 6.0 and (col_x1 - prev_ln["bbox"][2]) > 14.0:
                break
        top_i -= 1

    bot_i = clicked_idx
    while bot_i + 1 < len(prose_lines) and block_kind not in ("cell", "math"):
        cur_ln = prose_lines[bot_i]
        nxt_ln = prose_lines[bot_i + 1]
        vgap = nxt_ln["bbox"][1] - cur_ln["bbox"][3]
        bdelta = nxt_ln["baseline_y"] - cur_ln["baseline_y"]
        if vgap > max_vgap or bdelta < 2.0:
            break
        if abs(nxt_ln["font_size"] - base_size) > 1.8:
            break
        if min(cur_ln["bbox"][2], nxt_ln["bbox"][2]) <= max(cur_ln["bbox"][0], nxt_ln["bbox"][0]):
            break
        if block_kind == "heading":
            nxt_w, nxt_st = _line_weight_style(nxt_ln)
            if nxt_w != clicked_w or nxt_st != clicked_st or vgap > 4.0:
                break
            if clicked_is_centered != _is_centered_line(nxt_ln):
                break
        elif block_kind == "prose":
            if _is_centered_line(nxt_ln) and not clicked_is_centered:
                break
            nxt_w, nxt_st = _line_weight_style(nxt_ln)
            nxt_is_short = (nxt_ln["bbox"][2] - nxt_ln["bbox"][0]) < col_w * 0.75
            if nxt_is_short and ((nxt_w == "bold" and clicked_w == "normal") or (nxt_st == "italic" and clicked_st == "normal")):
                break
            if (nxt_ln["bbox"][0] - col_x0) > 6.0 and (col_x1 - cur_ln["bbox"][2]) > 14.0:
                break
        bot_i += 1

    para_lines = [clicked_line] if block_kind == "cell" else prose_lines[top_i : bot_i + 1]
    line_count = len(para_lines)
    px0 = min(ln["bbox"][0] for ln in para_lines)
    py0 = min(ln["bbox"][1] for ln in para_lines)
    px1 = max(ln["bbox"][2] for ln in para_lines)
    py1 = max(ln["bbox"][3] for ln in para_lines)

    font_size_bp = round(_median_float([ln["font_size"] for ln in para_lines], 10.0), 2)
    first_baseline_y_bp = round(float(para_lines[0]["baseline_y"]), 2)
    ascents = [
        float(sp["ascender"]) * float(sp.get("size", font_size_bp))
        for sp in (para_lines[0].get("spans") or ())
        if sp.get("text", "").strip()
        and float(sp.get("size", 0)) >= font_size_bp * 0.82
        and 0.58 <= float(sp.get("ascender") or 0) <= 0.95
    ]
    font_ascent_bp = round(
        max(ascents) if ascents else font_size_bp * 0.72,
        2,
    )
    deltas = [
        para_lines[k + 1]["baseline_y"] - para_lines[k]["baseline_y"]
        for k in range(len(para_lines) - 1)
        if (para_lines[k + 1]["baseline_y"] - para_lines[k]["baseline_y"]) > 1.0
    ]
    if deltas:
        raw_lh = _median_float(deltas, font_size_bp * 1.18)
        line_height_bp = round(max(font_size_bp * 1.05, min(font_size_bp * 1.80, raw_lh)), 2)
    else:
        line_height_bp = round(font_size_bp * 1.18, 2)

    rendered_para_str = " ".join(ln["text"] for ln in para_lines)

    # 6. Cross-page paragraph slicing (clip [span_start, span_end] strictly to clicked page's visible atoms)
    is_page_slice = False
    if block_kind == "prose":
        para_pages = _paragraph_pages_from_synctex(snapshot.index, str(target_file), start_line, end_line)
        full_plain_len = len(plain_text(tex_snippet, strip_numbers=False))
        vis_plain_len = len(plain_text(rendered_para_str, strip_numbers=False))
        maybe_split = (len(para_pages) > 1) or (full_plain_len >= 60 and vis_plain_len < full_plain_len * 0.85)
        if maybe_split:
            clipped = _clip_tex_to_visible_slice(
                tex_snippet, rendered_para_str, bib_map=bib_map, macros=macros, label_map=label_map
            )
            if clipped is not None:
                rel_s, rel_e = clipped
                span_start = para_start + rel_s
                span_end = para_start + rel_e
                tex_snippet = full_text[span_start:span_end]
                start_line = full_text.count("\n", 0, span_start) + 1
                is_page_slice = True

    # 7. Auto-generated prefix_text, prefix_weight/style, font_weight/style, text_align (#145, #154, #161)
    prefix_text = _extract_auto_prefix(para_lines[0]["text"], tex_snippet, block_kind)
    prefix_weight, prefix_style = _detect_prefix_weight_style(para_lines[0], len(prefix_text))
    font_weight, font_style = _detect_block_weight_style(para_lines, prefix_len=len(prefix_text))

    narrow_centered_count = 0
    centered_compatible = True
    for ln in para_lines:
        ln_w = ln["bbox"][2] - ln["bbox"][0]
        if ln_w >= col_w - 18.0:
            continue
        mid = (ln["bbox"][0] + ln["bbox"][2]) * 0.5
        if abs(mid - col_center) <= 14.0 and (ln["bbox"][0] - col_x0) >= 18.0:
            narrow_centered_count += 1
        else:
            centered_compatible = False
            break
    is_centered = centered_compatible and narrow_centered_count > 0

    if is_centered:
        text_align = "center"
    elif block_kind in ("title", "heading"):
        non_last_flush_right = line_count >= 2 and all((col_x1 - ln["bbox"][2]) <= 12.0 for ln in para_lines[:-1])
        text_align = "justify" if non_last_flush_right else "left"
    elif line_count == 1 and (para_lines[0]["bbox"][2] - para_lines[0]["bbox"][0]) < col_w * 0.85:
        text_align = "left"
    else:
        text_align = "justify"

    # 8. Exact first_line_indent_bp, paragraph_box_bp, last_line_width_ratio, and pdf_lines (#154, #161, #168)
    is_continuation = is_page_slice and (span_start > para_start)
    if block_kind in ("heading", "title") or (text_align == "center" and line_count == 1):
        first_line_indent_bp = 0.0
        px0 = min(px0, col_x0)
        px1 = max(px1, col_x1)
    elif text_align == "center" or is_continuation or block_kind in ("caption", "cell"):
        first_line_indent_bp = 0.0
    elif line_count >= 2:
        body_left = min(ln["bbox"][0] for ln in para_lines[1:])
        px0 = min(px0, body_left)
        raw_indent = para_lines[0]["bbox"][0] - body_left
        first_line_indent_bp = round(raw_indent, 2) if raw_indent >= 2.0 else 0.0
    else:
        raw_indent = para_lines[0]["bbox"][0] - col_x0
        if 2.0 <= raw_indent <= 24.0:
            px0 = col_x0
            first_line_indent_bp = round(raw_indent, 2)
        else:
            first_line_indent_bp = 0.0

    pdf_lines = [pdf_line_metric(ln) for ln in para_lines]
    median_line_h_bp, _ = _page_prose_band([pdf_line_metric(ln) for ln in prose_lines])
    paragraph_box_bp = [round(px0, 2), round(py0, 2), round(px1, 2), round(py1, 2)]
    last_ln_w = max(0.0, para_lines[-1]["bbox"][2] - para_lines[-1]["bbox"][0])
    last_line_width_ratio = round(max(0.0, min(1.0, last_ln_w / max(1.0, px1 - px0))), 3)

    # 9. Compute clicked_line_index, sub-pixel snapped clicked_char_in_line, and caret_text_offset (#179)
    clicked_line_index = max(0, min(len(pdf_lines) - 1, clicked_idx - top_i))
    clicked_xs = pdf_lines[clicked_line_index]["char_xs_bp"]
    min_char_k = min(len(clicked_xs) - 1, len(prefix_text)) if (clicked_line_index == 0 and prefix_text) else 0
    clicked_char_in_line = min(
        range(min_char_k, len(clicked_xs)),
        key=lambda k: abs(clicked_xs[k] - x_bp),
    )

    prefix_len_lines = sum(len(para_lines[k]["text"]) + 1 for k in range(clicked_line_index))
    caret_text_offset = max(0, prefix_len_lines + clicked_char_in_line)
    if live_lines is None and clicked_word and clicked_word.strip():
        cw = clicked_word.strip()
        best_pos = None
        pos = 0
        while True:
            hit = rendered_para_str.lower().find(cw.lower(), pos)
            if hit < 0:
                break
            if best_pos is None or abs(hit - caret_text_offset) < abs(best_pos - caret_text_offset):
                best_pos = hit
            pos = hit + 1
        if best_pos is not None and abs(best_pos - caret_text_offset) <= 24:
            caret_text_offset = best_pos
    if prefix_text:
        caret_text_offset = max(0, caret_text_offset - len(prefix_text))
    max_editable_len = max(0, len(rendered_para_str) - len(prefix_text))
    caret_text_offset = max(0, min(max_editable_len, caret_text_offset))

    style_ctx = _detect_style_context(full_text, span_start, span_end)
    break_tail = (_scoped_paragraph_break_tail(full_text, span_end)
                  if block_kind in ("heading", "caption", "title", "metadata") else None)
    return {
        "direct_editable": True,
        "direct_edit_reason": "",
        "file": str(target_file),
        "line": start_line,
        "edit_span": {"start": span_start, "end": span_end},
        **({"byte_span": utf8_byte_span(full_text, span_start, span_end)} if encoding == "utf-8" else {}),
        **({"line_ending": "\r\n"} if "\r\n" in full_text else {}),
        **({"paragraph_break_tail": break_tail} if break_tail is not None else {}),
        "phrase_span": [span_start, span_end],
        "tex_snippet": tex_snippet,
        "source_sha256": source_sha256,
        "paragraph_box_bp": paragraph_box_bp,
        "font_size_bp": font_size_bp,
        "line_height_bp": line_height_bp,
        "median_line_h_bp": median_line_h_bp,
        "first_baseline_y_bp": first_baseline_y_bp,
        "font_ascent_bp": font_ascent_bp,
        "line_count": line_count,
        "last_line_width_ratio": last_line_width_ratio,
        "first_line_indent_bp": first_line_indent_bp,
        "caret_text_offset": caret_text_offset,
        "clicked_line_index": clicked_line_index,
        "clicked_char_in_line": clicked_char_in_line,
        "is_page_slice": is_page_slice,
        "block_kind": block_kind,
        "prefix_text": prefix_text,
        "prefix_weight": prefix_weight,
        "prefix_style": prefix_style,
        "font_weight": font_weight,
        "font_style": font_style,
        "text_align": text_align,
        "pdf_lines": pdf_lines,
        "available_cites": inv.get("available_cites") or _format_available_cites(bib_map),
        "available_labels": inv.get("available_labels") or _format_available_labels(label_map),
        "math_macros": macros,
        "style_context": style_ctx,
        **hierarchy,
        **(math or {}),
    }
