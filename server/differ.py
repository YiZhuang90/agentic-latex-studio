"""LaTeX-aware token diff with optional external latexdiff."""
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
import re
import shutil

from .compiler import kpsewhich
from .win_proc import run_tool


@dataclass(frozen=True)
class Token:
    text: str
    kind: str


def group_end(text, start, opening, closing):
    depth = 1
    cursor = start + 1
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == "%":
            newline = text.find("\n", cursor)
            cursor = len(text) if newline < 0 else newline + 1
            continue
        if char == opening:
            depth += 1
        elif char == closing:
            depth -= 1
            if not depth:
                return cursor + 1
        cursor += 1
    return start


def delimited_end(text, start, delimiter):
    cursor = start
    while cursor < len(text):
        if text.startswith(delimiter, cursor):
            return cursor + len(delimiter)
        if text[cursor] == "\\":
            cursor += 2
        elif text[cursor] == "%":
            newline = text.find("\n", cursor)
            cursor = len(text) if newline < 0 else newline + 1
        else:
            cursor += 1
    return start


def environment_end(text, start, name):
    if name in ("verbatim", "verbatim*", "lstlisting", "minted"):
        closing = r"\end{" + name + "}"
        end = text.find(closing, start)
        return end + len(closing) if end >= 0 else start
    markers = re.compile(r"\\(?:begin|end)\s*\{" + re.escape(name) + r"\}|\\.|%[^\n]*")
    depth = 1
    for match in markers.finditer(text, start):
        if match[0].startswith(r"\begin"):
            depth += 1
        elif match[0].startswith(r"\end"):
            depth -= 1
            if not depth:
                return match.end()
    return start


TOKEN = re.compile(r"\\[a-zA-Z@]+\*?|\\[^\n]|[^\W_]+(?:['’-][^\W_]+)*|\s+|.", re.DOTALL)
ENVIRONMENT = re.compile(r"\\begin\s*\{([^{}]+)\}")
BOUNDARY = re.compile(r"\\(?:begin|end)\s*\{document\}|\\.|%[^\n]*")


def tokenize(text):
    out = []
    index = 0
    while index < len(text):
        char = text[index]
        match = TOKEN.match(text, index)
        end = match.end()
        kind = "space" if char.isspace() else "prose"
        if char == "%":
            newline = text.find("\n", index)
            end, kind = (len(text) if newline < 0 else newline + 1), "comment"
        elif text.startswith(("$", r"\[", r"\("), index):
            opening = "$$" if text.startswith("$$", index) else text[index:index + (1 if char == "$" else 2)]
            closing = {r"\[": r"\]", r"\(": r"\)"}.get(opening, opening)
            end = max(end, delimited_end(text, index + len(opening), closing))
            kind = "math"
        elif char == "\\":
            env = ENVIRONMENT.match(text, index)
            if env:
                end = environment_end(text, env.end(), env[1])
                kind = "block"
            elif match[0] in (r"\verb", r"\verb*") and end < len(text):
                closing = text.find(text[end], end + 1)
                end = closing + 1 if closing >= 0 else end
                kind = "command"
            else:
                kind = "command"
                while (argument := re.match(r"[ \t]*([\[{])", text[end:])):
                    start = end + argument.end() - 1
                    group = group_end(text, start, text[start], "]" if text[start] == "[" else "}")
                    if group == start:
                        break
                    end = group
        elif char == "{":
            end = max(end, group_end(text, index, "{", "}"))
            kind = "group"
        elif char in "}&#_^~":
            kind = "special"
        out.append(Token(text[index:end], kind))
        index = end
    return out


def split_document(text):
    start = end = None
    for match in BOUNDARY.finditer(text):
        if match[0].startswith(r"\begin") and start is None:
            start = match
        elif match[0].startswith(r"\end") and start is not None:
            end = match
            break
    if not start or not end:
        raise ValueError(r"Both revisions need \begin{document} and \end{document}")
    return text[:start.start()], start[0], text[start.end():end.start()], text[end.start():]


ESCAPES = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$",
    "&": r"\&", "#": r"\#", "%": r"\%", "_": r"\_",
    "^": r"\textasciicircum{}", "~": r"\textasciitilde{}",
}


def literal(text):
    return "".join(ESCAPES.get(char, char) for char in " ".join(text.split())[:160])


def marked(tokens, addition):
    pieces = []
    prose = []
    macro = r"\DIFadd" if addition else r"\DIFdel"

    def flush():
        if prose:
            text = "".join(prose)
            value = text.strip()
            if value:
                pieces.append(text[:len(text) - len(text.lstrip())] + macro + "{" + value + "}"
                              + text[len(text.rstrip()):])
            elif addition:
                pieces.append(text)
            prose.clear()

    for token in tokens:
        if token.kind == "prose" or (token.kind == "space" and "\n" not in token.text):
            prose.append(token.text)
            continue
        flush()
        if token.kind == "space":
            if addition:
                pieces.append(token.text)
        elif addition:
            if token.kind == "math":
                pieces.append(r"{\color{blue}" + token.text + "}")
            else:
                pieces.append(token.text)
        elif token.kind not in ("comment", "special"):
            if token.kind == "math" and not token.text.startswith(("$$", r"\[")):
                pieces.append(r"{\color{red}" + token.text + "}")
            else:
                pieces.append(r"\DIFremoved{" + literal(token.text) + "}")
    flush()
    return "".join(pieces)


def python_diff(old, new, *, use_ulem=False):
    _, _, old_body, _ = split_document(old)
    preamble, begin, new_body, postamble = split_document(new)
    left, right = tokenize(old_body), tokenize(new_body)
    matcher = SequenceMatcher(None, left, right, autojunk=False)
    changes = []
    stats = {"insertions": 0, "deletions": 0}
    edits = matcher.get_opcodes()
    merged = []
    index = 0
    while index < len(edits):
        operation, a, b, c, d = edits[index]
        if operation != "equal":
            while index + 2 < len(edits):
                boundary, start, stop, _, _ = edits[index + 1]
                following, _, next_b, _, next_d = edits[index + 2]
                if (boundary != "equal" or following == "equal" or
                        not all(token.kind == "space" and "\n" not in token.text for token in left[start:stop])):
                    break
                index += 2
                b, d = next_b, next_d
        merged.append((operation, a, b, c, d))
        index += 1
    for operation, a, b, c, d in merged:
        if operation == "equal":
            changes.append("".join(token.text for token in right[c:d]))
        else:
            stats["insertions"] += sum(token.kind != "space" for token in right[c:d])
            stats["deletions"] += sum(token.kind != "space" for token in left[a:b])
            deleted = marked(left[a:b], False)
            inserted = marked(right[c:d], True)
            separator = " " if deleted and inserted and not deleted[-1].isspace() and not inserted[0].isspace() else ""
            changes.extend((deleted, separator, inserted))
    macros = "\n"
    if not re.search(r"\\(?:usepackage|RequirePackage)(?:\[[^]]*\])?\{[^}]*\b(?:xcolor|color)\b", preamble):
        macros += "\\usepackage{xcolor}\n"
    if use_ulem and not re.search(r"\\usepackage(?:\[[^]]*\])?\{[^}]*\bulem\b", preamble):
        macros += "\\usepackage[normalem]{ulem}\n"
    macros += "\\providecommand{\\DIFadd}[1]{{\\color{blue}#1}}\n"
    deleted = r"\sout{#1}" if use_ulem else r"[-\,#1]"
    macros += "\\providecommand{\\DIFdel}[1]{{\\color{red}" + deleted + "}}\n"
    macros += "\\providecommand{\\DIFremoved}[1]{{\\color{red}\\texttt{[-\\,#1]}}}\n"
    return preamble + macros + begin + "".join(changes) + postamble, stats


def read_revision(target, cwd):
    path = cwd / target
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    spec = target.removeprefix("git:")
    revision, separator, relpath = spec.partition(":")
    if not separator or not revision or not relpath or (len(revision) == 1 and relpath.startswith(("/", "\\"))):
        raise ValueError(f"Old revision does not exist: {target}")
    result = run_tool(["git", "show", "--end-of-options", spec, "--"], cwd=cwd, timeout=20)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "git show failed")
    return result.stdout.decode("utf-8", errors="replace")


def write_diff(directory, old, new_path, engine, cancel, *, new_text=None):
    new = new_path.read_text(encoding="utf-8", errors="replace") if new_text is None else new_text
    diff, stats = python_diff(old, new, use_ulem=bool(kpsewhich("ulem.sty")))
    external = shutil.which("latexdiff") if engine != "python" else None
    if engine == "latexdiff" and not external:
        raise ValueError("latexdiff was not found on PATH")
    if external:
        old_file = directory / "old.tex"
        old_file.write_text(old, encoding="utf-8")
        new_file = new_path
        if new_text is not None:
            new_file = directory / "new.tex"
            new_file.write_text(new_text, encoding="utf-8")
        result = run_tool([external, str(old_file), str(new_file)], cwd=new_path.parent, timeout=60, cancel=cancel)
        if result.returncode == 0:
            diff = result.stdout.decode("utf-8", errors="replace")
        elif engine == "latexdiff":
            raise ValueError(result.stderr.decode(errors="replace").strip() or "latexdiff failed")
    path = directory / "diff.tex"
    path.write_text(diff, encoding="utf-8")
    return path, stats
