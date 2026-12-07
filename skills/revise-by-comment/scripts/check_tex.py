#!/usr/bin/env python3
"""check_tex.py - static checks on a LaTeX manuscript after an edit.

Catches the mistakes that hand edits to .tex most often introduce, without
needing a LaTeX installation. It does not replace compiling: it cannot see
overfull boxes, page counts, or errors inside packages.

    python3 check_tex.py MAIN.tex [--bib refs.bib ...] [--mirror ANNOTATED.tex] [--json]

Checks
  ERROR  unbalanced braces, mismatched \\begin/\\end, a paragraph break inside
         \\textcolor{..}{..} (LaTeX stops on it), undefined \\ref targets,
         duplicate labels, citation keys missing from the .bib
  WARN   an odd number of $ in a paragraph, a mirror copy that differs
  INFO   counts, and .bib entries that are no longer cited (the reference
         list, and reference numbers, change when this list changes)

--mirror compares MAIN with a tracked-changes copy that marks edits by wrapping
text in \\textcolor{color}{...} (and \\color{color} inside formulas): with those
marks removed, the two bodies must be the same text. Exit status is 1 when any ERROR is found.
"""
import argparse
import difflib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tex2page import balanced, parse_bib, skip_ws  # noqa: E402

VERB = re.compile(r"\\begin\{(verbatim\*?|Verbatim|lstlisting|minted|comment)\}.*?\\end\{\1\}", re.S)


def blank_comments(text):
    """Remove comments and verbatim content but keep every line in place."""
    text = VERB.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    text = re.sub(r"(\\url\{)([^{}]*)(\})", lambda m: m.group(1) + m.group(2).replace("%", "_") + m.group(3), text)
    out = []
    for ln in text.split("\n"):
        out.append(re.sub(r"(?<!\\)((?:\\\\)*)%.*", r"\1", ln))
    return "\n".join(out)


def collect_files(main):
    """The main file plus everything it \\input{}s, in order, each once."""
    root = os.path.dirname(os.path.abspath(main))
    seen, order = set(), []

    def visit(path):
        path = os.path.abspath(path)
        if path in seen or not os.path.isfile(path):
            return
        seen.add(path)
        order.append(path)
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = blank_comments(fh.read())
        for name in re.findall(r"\\(?:input|include|subfile)\{([^{}]+)\}", text):
            for base in (root, os.path.dirname(path)):
                for cand in (name.strip(), name.strip() + ".tex"):
                    p = os.path.join(base, cand)
                    if os.path.isfile(p):
                        visit(p)
                        break
    visit(main)
    return order


def line_of(text, idx):
    return text.count("\n", 0, idx) + 1


def check_file(path, rel, errors, warns):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = blank_comments(fh.read())

    # braces
    stack = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            stack.append(i)
        elif c == "}":
            if stack:
                stack.pop()
            else:
                errors.append("%s:%d: closing brace with no opening brace" % (rel, line_of(text, i)))
        i += 1
    for idx in stack[:5]:
        errors.append("%s:%d: opening brace is never closed" % (rel, line_of(text, idx)))

    # environments
    envs = []
    for m in re.finditer(r"\\(begin|end)\{([^{}]+)\}", text):
        kind, name = m.group(1), m.group(2)
        if kind == "begin":
            envs.append((name, m.start()))
        elif envs and envs[-1][0] == name:
            envs.pop()
        else:
            if envs:
                errors.append("%s:%d: \\end{%s} found while \\begin{%s} from line %d is still open"
                              % (rel, line_of(text, m.start()), name, envs[-1][0], line_of(text, envs[-1][1])))
            else:
                errors.append("%s:%d: \\end{%s} has no matching \\begin" % (rel, line_of(text, m.start()), name))
            for k in range(len(envs) - 1, -1, -1):  # resynchronise
                if envs[k][0] == name:
                    del envs[k:]
                    break
    for name, idx in envs:
        if name != "document" or "\\end{document}" not in text:
            errors.append("%s:%d: \\begin{%s} is never closed" % (rel, line_of(text, idx), name))

    # a blank line inside \textcolor's text argument is a fatal LaTeX error
    for m in re.finditer(r"\\textcolor(?:\[[^\]]*\])?\s*\{[^{}]*\}\s*\{", text):
        try:
            inner, _ = balanced(text, m.end() - 1)
        except ValueError:
            continue
        if re.search(r"\n[ \t]*\n", inner):
            errors.append("%s:%d: paragraph break inside \\textcolor{..}{..}; wrap each paragraph separately"
                          % (rel, line_of(text, m.start())))

    # odd number of $ in a paragraph usually means a lost math delimiter
    pos = 0
    for para in re.split(r"\n[ \t]*\n", text):
        body = re.sub(r"\\begin\{(equation|align|gather|multline|tikzpicture)\*?\}.*?\\end\{\1\*?\}", "", para, flags=re.S)
        if len(re.findall(r"(?<!\\)\$", body)) % 2:
            warns.append("%s:%d: odd number of $ in this paragraph" % (rel, line_of(text, pos + (len(para) - len(para.lstrip())))))
        pos += len(para) + 2
    return text


def body_for_mirror(path):
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = blank_comments(fh.read())
    a = text.find("\\begin{document}")
    text = text[a + 16:] if a >= 0 else text
    ends = [k for k in (text.find("\\printbibliography"), text.find("\\bibliography{"), text.find("\\end{document}")) if k >= 0]
    if ends:
        text = text[:min(ends)]
    while True:  # unwrap \textcolor{c}{X} -> X
        m = re.search(r"\\textcolor(?:\[[^\]]*\])?\s*\{[^{}]*\}\s*\{", text)
        if not m:
            break
        try:
            inner, end = balanced(text, m.end() - 1)
        except ValueError:
            break
        text = text[:m.start()] + inner + text[end:]
    # \color{c} switches (used to mark displayed formulas) are marks too
    return re.sub(r"\\color\s*\{[^{}]*\}", "", text)


def compare_mirror(main, mirror, warns, infos):
    a, b = body_for_mirror(main), body_for_mirror(mirror)
    if re.sub(r"\s+", "", a) == re.sub(r"\s+", "", b):
        infos.append("mirror: %s matches %s once its color marks are removed" % (os.path.basename(mirror), os.path.basename(main)))
        return
    wa, wb = a.split(), b.split()
    sm = difflib.SequenceMatcher(None, wa, wb, autojunk=False)
    shown = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        # differences that are only where whitespace fell are not real differences
        if "".join(wa[i1:i2]) == "".join(wb[j1:j2]):
            continue
        ctx = " ".join(wa[max(0, i1 - 6):i1])
        warns.append("mirror differs after \"...%s\": main has \"%s\" | mirror has \"%s\""
                     % (ctx[-60:], " ".join(wa[i1:i2])[:120], " ".join(wb[j1:j2])[:120]))
        shown += 1
        if shown >= 12:
            warns.append("mirror: more differences not shown")
            break
    if not shown:
        infos.append("mirror: %s matches %s once its color marks are removed" % (os.path.basename(mirror), os.path.basename(main)))


def main():
    ap = argparse.ArgumentParser(description="Static checks on a LaTeX manuscript.")
    ap.add_argument("tex")
    ap.add_argument("--bib", action="append")
    ap.add_argument("--mirror", help="tracked-changes copy that should equal MAIN once \\textcolor marks are removed")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    errors, warns, infos = [], [], []
    root = os.path.dirname(os.path.abspath(args.tex))
    files = collect_files(args.tex)
    if not files:
        print("ERROR  cannot read %s" % args.tex)
        sys.exit(1)
    texts = []
    for p in files:
        texts.append(check_file(p, os.path.relpath(p, root), errors, warns))
    text = "\n".join(texts)

    labels = re.findall(r"\\label\{([^{}]+)\}", text)
    dup = sorted({l for l in labels if labels.count(l) > 1})
    for l in dup:
        errors.append("label defined more than once: %s" % l)
    refs = set()
    for grp in re.findall(r"\\(?:eqref|ref|[cC]ref|autoref|nameref|pageref|[vV]ref)\*?\{([^{}]+)\}", text):
        refs.update(k.strip() for k in grp.split(","))
    for r in sorted(refs - set(labels)):
        errors.append("reference to an undefined label: %s" % r)

    cited = []
    for grp in re.findall(r"\\(?:[Cc]ite[a-zA-Z]*|parencite|textcite|autocite|footcite|fullcite|nocite)\*?(?:\[[^\]]*\])*\{([^{}]+)\}", text):
        for k in grp.split(","):
            k = k.strip()
            if k and k != "*" and k not in cited:
                cited.append(k)
    bib_files = list(args.bib or [])
    if not bib_files:
        names = re.findall(r"\\addbibresource\{([^{}]+)\}", text)
        for grp in re.findall(r"\\bibliography\{([^{}]+)\}", text):
            names.extend(x.strip() for x in grp.split(","))
        for nm in names:
            for cand in (nm, nm + ".bib"):
                p = os.path.join(root, cand)
                if os.path.isfile(p) and p not in bib_files:
                    bib_files.append(p)
    bib = {}
    for p in bib_files:
        with open(p, encoding="utf-8", errors="replace") as fh:
            bib.update(parse_bib(fh.read()))
    uncited = []
    if bib:
        for k in cited:
            if k not in bib:
                errors.append("citation key not in the .bib: %s" % k)
        uncited = sorted(k for k in bib if k not in cited)
    elif cited:
        warns.append("no .bib file found, so citation keys were not checked")

    if args.mirror:
        if os.path.isfile(args.mirror):
            mirror_errors = []
            check_file(args.mirror, os.path.basename(args.mirror), mirror_errors, warns)
            errors.extend(mirror_errors)
            compare_mirror(args.tex, args.mirror, warns, infos)
        else:
            errors.append("mirror file not found: %s" % args.mirror)

    infos.insert(0, "%d file(s), %d labels, %d distinct references, %d citation keys, %d .bib entries"
                 % (len(files), len(set(labels)), len(refs), len(cited), len(bib)))
    if uncited:
        infos.append("%d .bib entries are not cited: %s" % (len(uncited), ", ".join(uncited[:20]) + (" ..." if len(uncited) > 20 else "")))

    if args.json:
        print(json.dumps({"errors": errors, "warnings": warns, "info": infos, "uncited": uncited}, indent=2))
    else:
        for e in errors:
            print("ERROR  " + e)
        for w in warns:
            print("WARN   " + w)
        for i in infos:
            print("INFO   " + i)
        print("RESULT %d error(s), %d warning(s)" % (len(errors), len(warns)))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
