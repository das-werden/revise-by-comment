#!/usr/bin/env python3
"""tex2page.py - turn a LaTeX manuscript into one commentable HTML reading copy.

Pure standard library, Python 3.8+. This is a reading-copy renderer, not a TeX
engine: it typesets math with MathJax, numbers sections, theorem-like
environments, figures and tables itself, resolves cross-references, and shows
citations by BibTeX key. Anything it does not understand is left visible in the
page and listed in the JSON summary, so problems are noticed rather than hidden.

    python3 tex2page.py MAIN.tex --out OUTDIR [--bib refs.bib ...]
        [--page-title "Draft Reading Copy"] [--numbering auto|ieee|arabic]
        [--macros extra_macros.json] [--diagram-notes notes.json]
        [--source-label TEXT] [--no-apply-button] [--config FILE]

Defaults for page_title, numbering, bib, macros, diagram_notes and source_label
are read from .revise-by-comment.json beside MAIN.tex when that file exists.

Outputs OUTDIR/index.html, OUTDIR/img/* and OUTDIR/build.json (the summary that
is also printed). The summary's "files" list is ready to hand to a publish tool.
"""
import argparse
import datetime
import html
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata

STORE = []


def keep(s):
    """Park a finished HTML/MathJax fragment and return an opaque token for it."""
    STORE.append(s)
    return "\x00%d\x00" % (len(STORE) - 1)


def restore(s):
    for _ in range(6):
        s2 = re.sub("\x00(\\d+)\x00", lambda m: STORE[int(m.group(1))], s)
        if s2 == s:
            break
        s = s2
    return s


# --------------------------------------------------------------------------
# low-level parsing helpers
# --------------------------------------------------------------------------
def balanced(s, i, open_c="{", close_c="}"):
    """s[i] == open_c. Return (content, index after the matching close)."""
    assert s[i] == open_c
    depth = 0
    brace = 0
    j = i
    n = len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if open_c == "[":
            if c == "{":
                brace += 1
            elif c == "}":
                brace -= 1
            elif brace == 0 and c == "[":
                depth += 1
            elif brace == 0 and c == "]":
                depth -= 1
                if depth == 0:
                    return s[i + 1:j], j + 1
        else:
            if c == open_c:
                depth += 1
            elif c == close_c:
                depth -= 1
                if depth == 0:
                    return s[i + 1:j], j + 1
        j += 1
    raise ValueError("unbalanced %s at %d: %r" % (open_c, i, s[i:i + 50]))


def skip_ws(s, i):
    while i < len(s) and s[i] in " \t\n":
        i += 1
    return i


def read_optional(s, i):
    """Read an optional [..] argument. Returns (content or None, new index)."""
    j = skip_ws(s, i)
    if j < len(s) and s[j] == "[":
        return balanced(s, j, "[", "]")
    return None, i


def read_group(s, i, braces_only=False):
    """Read one mandatory argument: a {group}, or (TeX-style) a single token."""
    j = skip_ws(s, i)
    if j >= len(s):
        raise ValueError("missing argument")
    if s[j] == "{":
        return balanced(s, j)
    if braces_only:
        raise ValueError("expected {")
    m = re.match(r"\\([a-zA-Z]+|.)", s[j:])
    if m:
        return m.group(0), j + m.end()
    return s[j], j + 1


def sub_command(text, names, nargs, handler, nopt=0):
    """Replace \\name[opt]{arg}.. using handler(name, opts, args) -> str.

    The replacement is rescanned, so nested uses are handled."""
    pat = re.compile(r"\\(%s)\*?(?![a-zA-Z])" % "|".join(names))
    out = []
    guard = 0
    while True:
        m = pat.search(text)
        if not m or guard > 50000:
            out.append(text)
            break
        guard += 1
        j = m.end()
        opts, args = [], []
        try:
            for _ in range(nopt):
                o, j2 = read_optional(text, j)
                if o is None:
                    break
                opts.append(o)
                j = j2
            for _ in range(nargs):
                g, j = read_group(text, j, braces_only=True)
                args.append(g)
        except (ValueError, IndexError, AssertionError):
            out.append(text[:m.end()])
            text = text[m.end():]
            continue
        out.append(text[:m.start()])
        text = handler(m.group(1), opts, args) + text[j:]
    return "".join(out)


def roman(n):
    out = ""
    for v, r in ((1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"),
                 (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")):
        while n >= v:
            out += r
            n -= v
    return out


def letter(n):
    return chr(64 + n) if 1 <= n <= 26 else str(n)


# --------------------------------------------------------------------------
# loading the source
# --------------------------------------------------------------------------
def protect_verbatim(s):
    def env(m):
        return keep('<pre class="verb">%s</pre>' % html.escape(m.group(2).strip("\n")))
    s = re.sub(r"\\begin\{(verbatim\*?|Verbatim|lstlisting|minted)\}(.*?)\\end\{\1\}", env, s, flags=re.S)
    s = re.sub(r"\\verb\*?([^a-zA-Z\s])(.*?)\1", lambda m: keep("<code>%s</code>" % html.escape(m.group(2))), s)

    def url(m):
        u = m.group(1).strip()
        e = html.escape(u)
        if re.match(r"https?://", u):
            return keep('<a href="%s">%s</a>' % (e, e))
        return keep("<code>%s</code>" % e)
    return re.sub(r"\\url\{([^{}]*)\}", url, s)


def strip_comments(s):
    out = []
    for ln in s.split("\n"):
        if ln.lstrip().startswith("%"):
            continue  # TeX drops a comment-only line without making a paragraph break
        out.append(re.sub(r"(?<!\\)((?:\\\\)*)%.*", r"\1", ln))
    s = "\n".join(out)
    return re.sub(r"\\begin\{comment\}.*?\\end\{comment\}", "", s, flags=re.S)


def load_source(path, root=None, depth=0, warnings=None):
    """Read a .tex file, drop comments, and inline \\input/\\include/\\subfile."""
    root = root or os.path.dirname(os.path.abspath(path))
    warnings = warnings if warnings is not None else []
    with open(path, encoding="utf-8", errors="replace") as fh:
        text = strip_comments(protect_verbatim(fh.read()))
    if depth > 12:
        return text

    def inc(m):
        name = m.group(1).strip()
        for base in (root, os.path.dirname(os.path.abspath(path))):
            for cand in (name, name + ".tex"):
                p = os.path.join(base, cand)
                if os.path.isfile(p):
                    sub = load_source(p, root, depth + 1, warnings)
                    b = sub.find("\\begin{document}")  # a \subfile carries its own preamble
                    if b >= 0:
                        e = sub.find("\\end{document}")
                        sub = sub[b + 16:e if e >= 0 else len(sub)]
                    return sub
        warnings.append("input file not found: %s" % name)
        return ""
    return re.sub(r"\\(?:input|include|subfile)\{([^{}]+)\}", inc, text)


# --------------------------------------------------------------------------
# preamble: macros, theorem environments, metadata
# --------------------------------------------------------------------------
def strip_ensuremath(body):
    while True:
        k = body.find("\\ensuremath")
        if k < 0:
            return body.replace("\\xspace", "")
        j = skip_ws(body, k + 11)
        if j < len(body) and body[j] == "{":
            try:
                inner, e = balanced(body, j)
            except ValueError:
                return body
            body = body[:k] + inner + body[e:]
        else:
            body = body[:k] + body[k + 11:]


def parse_macros(text):
    """Collect simple macro definitions as {name: (nargs, default, body)}."""
    macros = {}
    # The \ddefloop idiom that defines \bbR, \cX, ... for a run of letters.
    for m in re.finditer(
            r"\\def\\ddef#1\{\\expandafter\\def\\csname\s*([A-Za-z]*)#1\\endcsname\s*\{\s*\\ensuremath\s*\{\s*"
            r"\\([A-Za-z]+)\{#1\}\s*\}\s*\}\s*\}\s*\\ddefloop\s*([A-Za-z]+)\\ddefloop", text):
        pfx, cmd, letters = m.groups()
        for ch in letters:
            macros[pfx + ch] = (0, None, "\\%s{%s}" % (cmd, ch))

    pat = re.compile(r"\\(newcommand|renewcommand|providecommand|DeclareRobustCommand|DeclareMathOperator|"
                     r"DeclarePairedDelimiter|def|gdef)(\*?)(?![a-zA-Z])")
    for m in pat.finditer(text):
        kind, star = m.group(1), m.group(2)
        i = skip_ws(text, m.end())
        try:
            if kind in ("def", "gdef"):
                nm = re.match(r"\\([a-zA-Z]+|.)", text[i:])
                if not nm:
                    continue
                name = nm.group(1)
                i += nm.end()
                pm = re.match(r"((?:#\d)*)\s*\{", text[i:])
                if not pm:
                    continue
                nargs = len(pm.group(1)) // 2
                body, _ = balanced(text, i + pm.end() - 1)
                if name in ("ddef", "ddefloop"):
                    continue
                macros[name] = (nargs, None, body)
                continue
            if text[i] == "{":
                g, i = balanced(text, i)
                name = g.strip().lstrip("\\")
            else:
                nm = re.match(r"\\([a-zA-Z]+|.)", text[i:])
                if not nm:
                    continue
                name = nm.group(1)
                i += nm.end()
            if not name:
                continue
            if kind == "DeclareMathOperator":
                body, _ = read_group(text, i, braces_only=True)
                macros[name] = (0, None, "\\operatorname%s{%s}" % (star, body))
            elif kind == "DeclarePairedDelimiter":
                left, i = read_group(text, i, braces_only=True)
                right, _ = read_group(text, i, braces_only=True)
                macros[name] = (1, None, "\\left%s #1 \\right%s" % (left, right))
            else:
                nargs, default = 0, None
                o, i = read_optional(text, i)
                if o is not None:
                    nargs = int(o.strip() or 0)
                    d, i = read_optional(text, i)
                    default = d
                body, _ = read_group(text, i, braces_only=True)
                macros[name] = (nargs, default, body)
        except (ValueError, IndexError, AssertionError):
            continue
    return macros


DEFAULT_MATH_MACROS = {
    "bm": (1, None, "\\boldsymbol{#1}"),
    "mathbbm": (1, None, "\\mathbb{#1}"),
    "mathds": (1, None, "\\mathbb{#1}"),
    "argmax": (0, None, "\\operatorname*{argmax}"),
    "argmin": (0, None, "\\operatorname*{argmin}"),
}


def macros_for_mathjax(macros, math_strings):
    """Only the macros that the document's math actually uses, with their dependencies."""
    cs = re.compile(r"\\([a-zA-Z]+|[^a-zA-Z\s])")
    queue = []
    for s in math_strings:
        queue.extend(cs.findall(s))
    used = {}
    while queue:
        n = queue.pop()
        if n in used:
            continue
        d = macros.get(n) or DEFAULT_MATH_MACROS.get(n)
        if not d:
            continue
        nargs, default, body = d
        body = strip_ensuremath(body)
        used[n] = body if nargs == 0 else ([body, nargs] if default is None else [body, nargs, default])
        queue.extend(cs.findall(body))
    return used


DEFAULT_THEOREMS = ["theorem", "lemma", "proposition", "corollary", "definition", "remark", "example",
                    "assumption", "claim", "fact", "problem", "conjecture", "observation", "property", "note"]


def parse_theorems(text):
    envs = {}
    for m in re.finditer(r"\\newtheorem(\*?)\{([a-zA-Z*]+)\}(?:\[([a-zA-Z]+)\])?\{([^{}]*)\}(?:\[([a-zA-Z]+)\])?", text):
        star, env, shared, name, within = m.groups()
        envs[env] = {"name": name.strip(), "counter": shared or env, "within": within, "numbered": not star}
    for env in DEFAULT_THEOREMS:
        envs.setdefault(env, {"name": env.capitalize(), "counter": env, "within": None, "numbered": True})
    return envs


# --------------------------------------------------------------------------
# text-mode conversion
# --------------------------------------------------------------------------
ACCENT = {"'": "\u0301", "`": "\u0300", '"': "\u0308", "^": "\u0302", "~": "\u0303", "=": "\u0304",
          ".": "\u0307", "c": "\u0327", "v": "\u030c", "u": "\u0306", "H": "\u030b", "k": "\u0328", "r": "\u030a"}
SPECIAL_LETTERS = {"l": "ł", "L": "Ł", "o": "ø", "O": "Ø", "ss": "ß", "ae": "æ", "AE": "Æ", "oe": "œ",
                   "OE": "Œ", "aa": "å", "AA": "Å", "i": "ı", "j": "ȷ"}


def tex_accents(s):
    def acc(m):
        base = m.group(2) or m.group(3)
        base = {"\\i": "i", "\\j": "j"}.get(base, base)
        return unicodedata.normalize("NFC", base + ACCENT[m.group(1)])
    s = re.sub(r"\\(['`\"^~=.])\s*(?:\{(\\?[a-zA-Z])\}|(\\[ij](?![a-zA-Z])|[a-zA-Z]))", acc, s)
    s = re.sub(r"\\([cvuHkr])\s*\{(\\?[a-zA-Z])\}()", acc, s)
    s = re.sub(r"\\([cvuHkr])\s+([a-zA-Z])()", acc, s)
    return re.sub(r"\\(ss|ae|AE|oe|OE|aa|AA|l|L|o|O|i|j)(?![a-zA-Z])\s?(?:\{\})?", lambda m: SPECIAL_LETTERS[m.group(1)], s)


def tex_plain(s):
    """Light cleanup for bibliography fields and similar short strings (returns escaped HTML)."""
    held = []

    def hold(m):
        held.append("\\(" + html.escape(m.group(1), quote=False) + "\\)")
        return "\x01%d\x01" % (len(held) - 1)
    s = re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", hold, s)
    s = tex_accents(s)
    s = re.sub(r"\\(?:emph|textit|textbf|textsc|texttt|mbox|text)\s*", "", s)
    s = re.sub(r"\\([&%$#_])", r"\1", s)
    s = re.sub(r"(?<!\\)[{}]", "", s).replace("~", " ")
    s = s.replace("---", "\u2014").replace("--", "\u2013")
    s = html.escape(re.sub(r"\s+", " ", s).strip(), quote=False)
    return re.sub("\x01(\\d+)\x01", lambda m: held[int(m.group(1))], s)


RESERVED_TEXT = set("""begin end section subsection subsubsection paragraph subparagraph label ref eqref cref Cref
autoref pageref nameref item caption includegraphics textbf emph textit texttt textsl textsc underline footnote url
href input include title author date maketitle thanks textcolor color par noindent centering newline linebreak
vspace hspace small footnotesize normalsize large Large bf it em appendix appendices bibliography bibliographystyle
printbibliography multicolumn multirow hline toprule midrule bottomrule left right text mathrm""".split())


def expand_text_macros(s, macros, ctx):
    """Expand the author's own macros where they are used in running text."""
    pat = re.compile(r"\\([a-zA-Z]+)")
    out = []
    guard = 0
    pos = 0
    while True:
        m = pat.search(s, pos)
        if not m:
            out.append(s[pos:])
            break
        name = m.group(1)
        if name not in macros or name in RESERVED_TEXT or name.lower().startswith("cite") or guard > 20000:
            out.append(s[pos:m.end()])
            pos = m.end()
            continue
        nargs, default, body = macros[name]
        j = m.end()
        args = []
        try:
            if nargs and default is not None:
                o, j2 = read_optional(s, j)
                args.append(default if o is None else o)
                j = j2
            while len(args) < nargs:
                g, j = read_group(s, j)
                args.append(g)
        except (ValueError, IndexError, AssertionError):
            out.append(s[pos:m.end()])
            pos = m.end()
            continue
        rep = body
        for k, a in enumerate(args, 1):
            rep = rep.replace("#%d" % k, a)
        rep = rep.replace("\\xspace", "")
        if nargs == 0 and s.startswith("{}", j):
            j += 2
        guard += 1
        out.append(s[pos:m.start()])
        s = rep + s[j:]
        pos = 0
    s = "".join(out)
    # \ensuremath{..} that an expansion brought into text becomes inline math
    while True:
        k = s.find("\\ensuremath")
        if k < 0:
            break
        j = skip_ws(s, k + 11)
        if j < len(s) and s[j] == "{":
            try:
                inner, e = balanced(s, j)
            except ValueError:
                break
            s = s[:k] + "$" + inner + "$" + s[e:]
        else:
            s = s[:k] + s[k + 11:]
    return protect_math(s, ctx)


DISPLAY_RE = re.compile(
    r"\\begin\{((?:equation|align|gather|multline|flalign|alignat|eqnarray)\*?|displaymath)\}.*?\\end\{\1\}"
    r"|(?<!\\)\\\[.*?(?<!\\)\\\]"
    r"|(?<!\\)\$\$.*?(?<!\\)\$\$", re.S)


def protect_math(s, ctx):
    def math_html(raw):
        ctx.math.append(raw)
        return html.escape(raw, quote=False)

    def disp(m):
        raw = m.group(0)
        ctx.eq_labels.update(re.findall(r"\\label\{([^{}]*)\}", raw))
        if raw.startswith("\\["):
            return keep("\\[" + math_html(raw[2:-2]) + "\\]")
        if raw.startswith("$$"):
            return keep("\\[" + math_html(raw[2:-2]) + "\\]")
        if raw.startswith("\\begin{displaymath}"):
            return keep("\\[" + math_html(raw[19:-17]) + "\\]")
        return keep(math_html(raw))
    s = DISPLAY_RE.sub(disp, s)
    s = re.sub(r"\\\((.+?)\\\)", lambda m: keep("\\(" + math_html(m.group(1)) + "\\)"), s, flags=re.S)
    return re.sub(r"(?<!\\)\$(.+?)(?<!\\)\$", lambda m: keep("\\(" + math_html(m.group(1)) + "\\)"), s, flags=re.S)


DROP_WITH_ARGS = {"vspace": 1, "hspace": 1, "vskip": 0, "setcounter": 2, "addtocounter": 2, "setlength": 2,
                  "thispagestyle": 1, "pagestyle": 1, "markboth": 2, "bibliographystyle": 1, "bibliography": 1,
                  "addcontentsline": 3, "resizebox": 2, "scalebox": 1, "phantom": 1, "vphantom": 1, "hphantom": 1,
                  "date": 1, "title": 1, "author": 1, "thanks": 1, "IEEEmembership": 1, "affil": 1,
                  "affiliation": 1, "email": 1, "institute": 1, "address": 1, "color": 1, "nocite": 1,
                  "pageref": 1, "captionsetup": 1, "renewcommand": 2, "newcommand": 2, "graphicspath": 1,
                  "addbibresource": 1, "IEEEaftertitletext": 1, "IEEEoverridecommandlockouts": 0,
                  "IEEEpeerreviewmaketitle": 0, "IEEEpubid": 1, "label": 1}
DROP_SIMPLE = ("noindent|centering|center|raggedright|raggedleft|begingroup|endgroup|bgroup|egroup|small|footnotesize|"
               "scriptsize|tiny|normalsize|large|Large|LARGE|huge|Huge|bf|it|em|rm|sf|tt|sc|bfseries|itshape|"
               "normalfont|maketitle|tableofcontents|newpage|clearpage|cleardoublepage|pagebreak|linebreak|"
               "smallskip|medskip|bigskip|hfill|vfill|balance|flushbottom|onecolumn|twocolumn|sloppy|protect|"
               "relax|leavevmode|null|allowbreak|nolinebreak|nopagebreak|indent|printbibliography|qedhere|"
               "IEEEQEDhere|displaystyle|textstyle|boldmath|unboldmath|frenchspacing|appendixpage")
UNWRAP = ("mbox|hbox|text|textrm|textsf|textnormal|textup|textmd|subfloat|centerline|makebox|fbox|framebox|"
          "MakeUppercase|MakeLowercase|uppercase|lowercase|IEEEauthorblockN|subcaption")
COLORS = {"red": "red", "blue": "blue", "green": "green", "orange": "orange", "purple": "purple",
          "magenta": "purple", "violet": "purple", "cyan": "blue", "teal": "green"}
CREF_NAMES = {"Fig.": "Fig.", "Table": "Table", "Section": "Section", "Appendix": "Appendix"}


def anchor_id(key):
    return re.sub(r"[^A-Za-z0-9_-]", "-", key)


def inline(text, ctx):
    """Convert text-mode commands in already-escaped text to HTML."""
    def cite(m):
        pre, post, keys = m.group(1), m.group(2), [k.strip() for k in m.group(3).split(",") if k.strip()]
        if post is None:
            pre, post = None, pre
        if keys == ["*"]:
            return ""
        for k in keys:
            if k not in ctx.cited:
                ctx.cited.append(k)
        inner = ", ".join('<a href="#ref-%s">%s</a>' % (anchor_id(k), k) for k in keys)
        if pre:
            inner = pre + " " + inner
        if post:
            inner += ", " + post
        return '<span class="cite">[%s]</span>' % inner
    text = re.sub(r"\\(?:[Cc]ite[a-zA-Z]*|parencite|textcite|autocite|footcite|fullcite)\*?"
                  r"(?:\[([^\]]*)\])?(?:\[([^\]]*)\])?\{([^{}]*)\}", cite, text)
    text = re.sub(r"\\nocite\{[^{}]*\}", "", text)

    def one_ref(k, named):
        k = k.strip()
        if k in ctx.labels:
            aid, num, kind = ctx.labels[k]
            shown = ("%s&nbsp;%s" % (kind, num)) if named and kind else num
            return '<a href="#%s">%s</a>' % (aid, shown)
        if k in ctx.eq_labels:
            return keep("\\(\\eqref{%s}\\)" % k) if named else keep("\\(\\ref{%s}\\)" % k)
        ctx.missing_refs.append(k)
        return '<span class="missing">??%s??</span>' % html.escape(k)
    text = re.sub(r"\\eqref\{([^{}]*)\}", lambda m: (keep("\\(\\eqref{%s}\\)" % m.group(1).strip())
                  if m.group(1).strip() in ctx.eq_labels else one_ref(m.group(1), False)), text)
    text = re.sub(r"\\(?:ref|nameref)\*?\{([^{}]*)\}", lambda m: one_ref(m.group(1), False), text)
    text = re.sub(r"\\(?:[cC]ref|autoref|[vV]ref)\*?\{([^{}]*)\}",
                  lambda m: ", ".join(one_ref(k, True) for k in m.group(1).split(",")), text)

    def fmt(name, opts, args):
        a = args[0] if args else ""
        if name == "textbf":
            return "<strong>%s</strong>" % a
        if name in ("emph", "textit", "textsl"):
            return "<em>%s</em>" % a
        if name == "texttt":
            return "<code>%s</code>" % a
        if name == "underline":
            return "<u>%s</u>" % a
        if name == "textsc":
            return '<span class="sc">%s</span>' % a
        if name == "textsuperscript":
            return "<sup>%s</sup>" % a
        if name == "textsubscript":
            return "<sub>%s</sub>" % a
        if name in ("footnote", "footnotetext"):
            return ' <span class="fn">[Footnote: %s]</span>' % a
        return a
    text = sub_command(text, ["textbf", "emph", "textit", "textsl", "texttt", "underline", "textsc",
                              "textsuperscript", "textsubscript", "footnote", "footnotetext"], 1, fmt, nopt=1)
    text = sub_command(text, ["textcolor"], 2, lambda n, o, a: (
        '<span class="tc" data-color="%s">%s</span>' % (COLORS[a[0].strip()], a[1])
        if a[0].strip() in COLORS else a[1]), nopt=1)
    text = sub_command(text, ["href"], 2, lambda n, o, a: (
        '<a href="%s">%s</a>' % (a[0].strip().replace('"', "%22"), a[1])
        if re.match(r"https?://", a[0].strip()) else a[1]))
    text = sub_command(text, ["IEEEPARstart"], 2, lambda n, o, a: a[0] + a[1])
    text = sub_command(text, ["keywords"], 1, lambda n, o, a: '<span class="thm-head">Keywords.</span> ' + a[0])
    for name, nargs in DROP_WITH_ARGS.items():
        if "\\" + name in text:
            text = sub_command(text, [name], nargs, lambda n, o, a: "", nopt=2)
    text = re.sub(r"\\(?:%s)(?![a-zA-Z])\s?" % UNWRAP, "", text)
    text = re.sub(r"\\(?:%s)(?![a-zA-Z])\s?" % DROP_SIMPLE, "", text)
    text = re.sub(r"\\par(?![a-zA-Z])", "\n\n", text)
    text = tex_accents(text)
    for a, b in (("\\&amp;", "&amp;"), ("\\%", "%"), ("\\$", "$"), ("\\#", "#"), ("\\_", "_"), ("\\{", "&#123;"),
                 ("\\}", "&#125;"), ("\\ldots", "\u2026"), ("\\dots", "\u2026"), ("\\textbackslash", "&#92;"),
                 ("\\LaTeX", "LaTeX"), ("\\TeX", "TeX"), ("\\S", "\u00a7"), ("\\-", ""), ("\\/", ""), ("\\@", ""),
                 ("\\,", "\u2009"), ("\\;", " "), ("\\:", " "), ("\\!", ""), ("\\ ", " "), ("\\qquad", " "),
                 ("\\quad", " "), ("\\newline", " "), ("\\textasciitilde", "~"), ("\\textendash", "\u2013"),
                 ("\\textemdash", "\u2014"), ("\\copyright", "\u00a9")):
        if a[1:].isalpha():
            text = re.sub(re.escape(a) + r"(?![a-zA-Z])\s?(?:\{\})?", lambda m, b=b: b, text)
        else:
            text = text.replace(a, b)
    text = re.sub(r"\\\\\*?(?:\[[^\]]*\])?", " ", text)
    text = text.replace("~", "&nbsp;")
    text = text.replace("``", "\u201c").replace("''", "\u201d")
    text = text.replace("---", "\u2014").replace("--", "\u2013")
    return re.sub(r"(?<!\\)[{}]", "", text)


# --------------------------------------------------------------------------
# block structure
# --------------------------------------------------------------------------
class Ctx(object):
    pass


def tabular_to_html(inner):
    """Convert the body of a tabular (already HTML-escaped) to a plain HTML table."""
    inner = re.sub(r"\\(?:cline|cmidrule)(?:\([^)]*\))?\{[^{}]*\}", "", inner)
    inner = re.sub(r"\\(?:hline|toprule|midrule|bottomrule|endhead|endfirsthead|endfoot|endlastfoot)(?![a-zA-Z])", "", inner)
    rows = []
    for row in re.split(r"\\\\\*?(?:\[[^\]]*\])?", inner):
        if not row.strip():
            continue
        cells = []
        for cell in re.split(r"(?<!\\)&amp;", row):
            cell = " ".join(cell.split())
            span = 1
            m = re.match(r"\\multicolumn\{(\d+)\}", cell)
            if m:
                try:
                    j = m.end()
                    _, j = read_group(cell, j, braces_only=True)
                    body, _ = read_group(cell, j, braces_only=True)
                    span, cell = int(m.group(1)), body
                except (ValueError, IndexError, AssertionError):
                    pass
            m = re.match(r"\\multirow\{[^{}]*\}\{[^{}]*\}", cell)
            if m:
                cell = cell[m.end():]
            cells.append((span, cell))
        rows.append(cells)
    out = ['<div class="table-wrap"><table>']
    for r, cells in enumerate(rows):
        tag = "th" if r == 0 else "td"
        out.append("<tr>" + "".join(
            "<%s%s>%s</%s>" % (tag, ' colspan="%d"' % sp if sp > 1 else "", c, tag) for sp, c in cells) + "</tr>")
    out.append("</table></div>")
    return "".join(out)


def find_image(name, ctx):
    name = name.strip()
    for d in [ctx.base] + [os.path.join(ctx.base, g) for g in ctx.graphicspath]:
        for ext in ("", ".png", ".jpg", ".jpeg", ".pdf", ".svg", ".gif", ".eps"):
            p = os.path.normpath(os.path.join(d, name + ext))
            if os.path.isfile(p):
                return p
    return None


def place_image(name, ctx):
    """Copy (or convert) a figure file into OUT/img and return the <img> HTML."""
    src = find_image(name, ctx)
    label = html.escape(os.path.basename(name.strip()))
    if not src:
        ctx.images_missing.append(name.strip())
        return '<div class="diagram-note">Figure file <code>%s</code> was not found.</div>' % label
    stem = anchor_id(os.path.splitext(os.path.basename(src))[0]) or "figure"
    ext = os.path.splitext(src)[1].lower()
    os.makedirs(os.path.join(ctx.out, "img"), exist_ok=True)
    if ext in (".png", ".jpg", ".jpeg", ".gif", ".svg"):
        rel = "img/%s%s" % (stem, ext)
        dst = os.path.join(ctx.out, rel)
        if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            shutil.copyfile(src, dst)
    else:
        rel = "img/%s.png" % stem
        dst = os.path.join(ctx.out, rel)
        if not os.path.isfile(dst) or os.path.getmtime(dst) < os.path.getmtime(src):
            cmds = []
            if ext == ".pdf" and shutil.which("sips"):
                cmds.append(["sips", "-s", "format", "png", "-Z", "2000", src, "--out", dst])
            if ext == ".pdf" and shutil.which("pdftoppm"):
                cmds.append(["pdftoppm", "-png", "-r", "150", "-singlefile", src, dst[:-4]])
            for tool in ("magick", "convert"):
                if shutil.which(tool):
                    cmds.append([tool, "-density", "150", src, dst])
            if shutil.which("gs"):
                cmds.append(["gs", "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=png16m", "-r150", "-dEPSCrop",
                             "-sOutputFile=" + dst, src])
            ok = False
            for cmd in cmds:
                try:
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120, check=True)
                    ok = os.path.isfile(dst)
                except (subprocess.SubprocessError, OSError):
                    ok = False
                if ok:
                    break
            if not ok:
                ctx.images_missing.append(name.strip() + " (no converter for %s)" % ext)
                return ('<div class="diagram-note">Figure file <code>%s</code> could not be converted for the '
                        'page; see the PDF.</div>' % label)
    if rel not in ctx.images:
        ctx.images.append(rel)
    return '<img src="%s" alt="Figure from %s">' % (rel, label)


STRIP_ENVS_WITH_ARGS = {"subfigure": 1, "subtable": 1, "minipage": 1, "wrapfigure": 2, "adjustbox": 1,
                        "thebibliography": 1, "spacing": 1, "multicols": 1}
QUIET_ENVS = set("""center flushleft flushright subequations small footnotesize titlepage frontmatter document
sloppypar samepage appendices appendix raggedright landscape singlespace doublespace""".split())
B = "\n\n"


def convert_blocks(body, ctx):
    thm_names = sorted(ctx.theorems, key=len, reverse=True)
    ev = re.compile(
        r"\\(section|subsection|subsubsection|paragraph|subparagraph)(\*?)\s*(?:\[[^\]]*\])?\s*\{"      # 1,2
        r"|\\begin\{(" + "|".join(re.escape(n) for n in thm_names) + r")\}"                              # 3
        r"|\\end\{(" + "|".join(re.escape(n) for n in thm_names) + r")\}"                                # 4
        r"|\\begin\{proof\}|\\end\{proof\}"
        r"|\\begin\{(figure|table)\*?\}(?:\[[^\]]*\])?|\\end\{(?:figure|table)\*?\}"                     # 5
        r"|\\caption\*?(?:\[[^\]]*\])?\{"
        r"|\\includegraphics\*?(?:\[[^\]]*\])?\{([^{}]*)\}"                                              # 6
        r"|\\label\{([^{}]*)\}"                                                                          # 7
        r"|\\begin\{(enumerate|itemize|description)\}(?:\[[^\]]*\])?|\\end\{(enumerate|itemize|description)\}"  # 8,9
        r"|\\item(?![a-zA-Z])(?:\s*\[([^\]]*)\])?"                                                       # 10
        r"|\\begin\{abstract\}|\\end\{abstract\}"
        r"|\\begin\{(?:IEEEkeywords|keywords|keyword)\}|\\end\{(?:IEEEkeywords|keywords|keyword)\}"
        r"|\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}"                                          # 11
        r"|\\begin\{(?:quote|quotation)\}|\\end\{(?:quote|quotation)\}"
        r"|\\appendi(?:x|ces)(?![a-zA-Z])"
        r"|\\begin\{([a-zA-Z*]+)\}(?:\[[^\]]*\])?|\\end\{([a-zA-Z*]+)\}")                               # 12,13

    num = ctx.num
    out = []
    pos = 0
    list_stack = []
    float_stack = []
    current = [None]

    def set_current(aid, shown, kind):
        current[0] = (aid, shown, kind)

    while True:
        m = ev.search(body, pos)
        if not m:
            out.append(body[pos:])
            break
        out.append(body[pos:m.start()])
        tok = m.group(0)
        pos = m.end()
        if m.group(1):
            title, pos = balanced(body, m.end() - 1)
            for lab in re.findall(r"\\label\{([^{}]*)\}", title):
                ctx.pending_labels.append(lab)
            title = re.sub(r"\\label\{[^{}]*\}", "", title)
            kind = m.group(1)
            if kind in ("paragraph", "subparagraph"):
                out.append('%s<strong class="runin">%s</strong> ' % (B, title.strip()))
                continue
            lvl = {"section": 0, "subsection": 1, "subsubsection": 2}[kind]
            if m.group(2):
                aid = "sec-u%d" % (len(ctx.toc) + len(out))
                if lvl < 2:
                    ctx.toc.append((lvl, aid, "", title))
                out.append('%s<h%d id="%s">%s</h%d>%s' % (B, lvl + 2, aid, title, lvl + 2, B))
                continue
            ref, head = num.bump(lvl)
            for cname, spec in ctx.theorems.items():
                if spec["within"] == kind:
                    ctx.counters[cname] = 0
            aid = "sec-" + anchor_id(ref.lower())
            set_current(aid, ref, "Appendix" if num.appendix else "Section")
            for lab in ctx.pending_labels:
                ctx.labels[lab] = current[0]
            ctx.pending_labels = []
            if lvl < 2:
                ctx.toc.append((lvl, aid, head, title))
            out.append('%s<h%d id="%s"><span class="num">%s</span> %s</h%d>%s'
                       % (B, lvl + 2, aid, head, title, lvl + 2, B))
        elif m.group(3):
            env = m.group(3)
            spec = ctx.theorems[env]
            title = ""
            j = pos
            while j < len(body) and body[j] in " \t":
                j += 1
            if j < len(body) and body[j] == "[":
                title, pos = balanced(body, j, "[", "]")
            elif j < len(body) and body[j] == "{" and body[j + 1:j + 2] == "\\":
                title, pos = balanced(body, j)  # e.g. \begin{proposition}{\cite{..}}
            if spec["numbered"]:
                c = spec["counter"]
                ctx.counters[c] = ctx.counters.get(c, 0) + 1
                n = ctx.counters[c]
                within = spec["within"] or ctx.theorems.get(c, {}).get("within")
                shown = "%s.%d" % (num.top(), n) if within else str(n)
                aid = "%s-%s" % (anchor_id(env), anchor_id(shown))
                set_current(aid, shown, spec["name"])
                head = "%s %s" % (spec["name"], shown)
                ctx.stats[spec["name"]] = ctx.stats.get(spec["name"], 0) + 1
            else:
                aid = "%s-u%d" % (anchor_id(env), len(out))
                head = spec["name"]
            head += (" (%s)" % title.strip() if title.strip() else "") + "."
            cls = "thm-stmt" if env in ("theorem", "lemma", "proposition", "corollary", "conjecture", "claim") else "thm-note"
            out.append('%s<div class="thm %s" id="%s">%s<span class="thm-head">%s</span> ' % (B, cls, aid, B, head))
        elif m.group(4):
            out.append("%s</div>%s" % (B, B))
        elif tok == "\\begin{proof}":
            title = ""
            if pos < len(body) and body[pos] == "[":
                title, pos = balanced(body, pos, "[", "]")
            out.append('%s<div class="proof">%s<span class="proof-head">%s.</span> ' % (B, B, title.strip() or "Proof"))
        elif tok == "\\end{proof}":
            out.append(' <span class="qed" aria-label="end of proof">&#8718;</span>%s</div>%s' % (B, B))
        elif m.group(5):
            float_stack.append(m.group(5))
            out.append("%s<figure>%s" % (B, B))
        elif tok.startswith("\\end{figure") or tok.startswith("\\end{table"):
            if float_stack:
                float_stack.pop()
            out.append("%s</figure>%s" % (B, B))
        elif tok.startswith("\\caption"):
            cap, pos = balanced(body, m.end() - 1)
            labs = re.findall(r"\\label\{([^{}]*)\}", cap)
            cap = re.sub(r"\\label\{[^{}]*\}", "", cap)
            kind = float_stack[-1] if float_stack else "figure"
            ctx.floats[kind] = ctx.floats.get(kind, 0) + 1
            n = ctx.floats[kind]
            if kind == "table":
                shown = roman(n) if num.style == "ieee" else str(n)
                head, aid = ("TABLE %s." if num.style == "ieee" else "Table %s.") % shown, "table-%d" % n
                set_current(aid, shown, "Table")
            else:
                shown = str(n)
                head, aid = "Fig. %d." % n, "fig-%d" % n
                set_current(aid, shown, "Fig.")
            for lab in labs:
                ctx.labels[lab] = current[0]
            out.append('%s<figcaption id="%s">%s<span class="fig-head">%s</span> %s%s</figcaption>%s'
                       % (B, aid, B, head, cap, B, B))
        elif m.group(6) is not None:
            out.append(B + keep(place_image(m.group(6), ctx)) + B)
        elif m.group(7) is not None:
            if current[0]:
                ctx.labels[m.group(7).strip()] = current[0]
        elif m.group(8):
            list_stack.append(False)
            out.append('%s<ol class="tex-%s">%s' % (B, m.group(8), B))
        elif m.group(9):
            if list_stack and list_stack.pop():
                out.append("%s</li>%s" % (B, B))
            out.append("%s</ol>%s" % (B, B))
        elif tok.startswith("\\item"):
            if not list_stack:
                continue
            if list_stack[-1]:
                out.append("%s</li>%s" % (B, B))
            list_stack[-1] = True
            if m.group(10) is not None:
                out.append('%s<li class="custom">%s<span class="li-label">%s</span> ' % (B, B, m.group(10)))
            else:
                out.append("%s<li>%s" % (B, B))
        elif tok == "\\begin{abstract}":
            out.append('%s<section class="abstract" id="abstract">%s<h2 class="plain">Abstract</h2>%s' % (B, B, B))
            ctx.has_abstract = True
        elif tok == "\\end{abstract}":
            out.append("%s</section>%s" % (B, B))
        elif tok.startswith("\\begin{IEEEkeywords") or tok.startswith("\\begin{keyword"):
            out.append('%s<div class="keywords">%s<span class="thm-head">Index Terms.</span> ' % (B, B))
        elif tok.startswith("\\end{IEEEkeywords") or tok.startswith("\\end{keyword"):
            out.append("%s</div>%s" % (B, B))
        elif m.group(11):
            env = m.group(11)
            endm = re.compile(r"\\end\{%s\}" % re.escape(env)).search(body, pos)
            if not endm:
                continue
            j = pos
            try:
                _, j = read_optional(body, j)
                if env in ("tabular*", "tabularx", "tabulary"):
                    _, j = read_group(body, j, braces_only=True)
                _, j = read_group(body, j, braces_only=True)
            except (ValueError, IndexError, AssertionError):
                j = pos
            out.append(B + tabular_to_html(body[j:endm.start()]) + B)
            pos = endm.end()
        elif tok.startswith("\\begin{quot"):
            out.append("%s<blockquote>%s" % (B, B))
        elif tok.startswith("\\end{quot"):
            out.append("%s</blockquote>%s" % (B, B))
        elif tok.startswith("\\appendi"):
            num.start_appendix()
        elif m.group(12):
            env = m.group(12)
            for _ in range(STRIP_ENVS_WITH_ARGS.get(env, 0)):
                try:
                    _, pos2 = read_optional(body, pos)
                    _, pos = read_group(body, pos2, braces_only=True)
                except (ValueError, IndexError, AssertionError):
                    break
            if env not in QUIET_ENVS and env not in STRIP_ENVS_WITH_ARGS and env not in ctx.unknown_envs:
                ctx.unknown_envs.append(env)
            out.append(B)
        elif m.group(13):
            out.append(B)
    return "".join(out)


class Numbering(object):
    def __init__(self, style):
        self.style = style
        self.sec = [0, 0, 0]
        self.appendix = False

    def start_appendix(self):
        self.appendix = True
        self.sec = [0, 0, 0]

    def top(self):
        if self.appendix:
            return letter(self.sec[0])
        return roman(self.sec[0]) if self.style == "ieee" else str(self.sec[0])

    def bump(self, lvl):
        self.sec[lvl] += 1
        for k in range(lvl + 1, 3):
            self.sec[k] = 0
        top = self.top()
        if self.style == "ieee":
            if lvl == 0:
                return top, ("Appendix %s." % top if self.appendix else top + ".")
            if lvl == 1:
                return "%s-%s" % (top, letter(self.sec[1])), letter(self.sec[1]) + "."
            return "%s-%s%d" % (top, letter(self.sec[1]), self.sec[2]), "%d)" % self.sec[2]
        ref = ".".join([top] + [str(x) for x in self.sec[1:lvl + 1]])
        return ref, ("Appendix %s" % ref if self.appendix and lvl == 0 else ref)


BLOCK = re.compile(r"^</?(div|section|figure|figcaption|ol|ul|li|blockquote|h[1-6]|img)\b[^>]*>$")
BLOCK_START = ("<pre", '<div class="diagram-note"', '<div class="table-wrap"', "<img ")


def paragraphs(text):
    out = []
    for c in (c.strip() for c in re.split(r"\n\s*\n", text)):
        if not c:
            continue
        tm = re.fullmatch("\x00(\\d+)\x00", c)
        if BLOCK.match(c) or re.match(r"^<h[2-4][ >].*</h[2-4]>$", c, flags=re.S) or c.startswith('<div class="table-wrap">'):
            out.append(c)
        elif tm and STORE[int(tm.group(1))].startswith(BLOCK_START):
            out.append(c)
        else:
            out.append("<p>%s</p>" % c)
    content = "\n".join(out)
    # a theorem/proof head opens the same paragraph as the text that follows it
    return re.sub(r'<p>(<span class="(?:thm-head|proof-head|li-label)">(?:[^<]|<(?!/?p\b)[^>]*>)*?</span>)</p>\n<p>',
                  r"<p>\1 ", content)


# --------------------------------------------------------------------------
# bibliography
# --------------------------------------------------------------------------
def parse_bib(src):
    src = "\n".join(l for l in src.split("\n") if not l.lstrip().startswith("%"))
    entries = {}
    for m in re.finditer(r"@(\w+)\s*\{\s*([^,\s{}]+)\s*,", src):
        if m.group(1).lower() in ("string", "comment", "preamble"):
            continue
        i = m.end()
        fields = {}
        while True:
            fm = re.compile(r"\s*([A-Za-z][\w-]*)\s*=\s*").match(src, i)
            if not fm:
                break
            k = fm.end()
            try:
                if src[k] == "{":
                    val, k = balanced(src, k)
                elif src[k] == '"':
                    e = src.index('"', k + 1)
                    val, k = src[k + 1:e], e + 1
                else:
                    bm = re.compile(r"[^,}\n]*").match(src, k)
                    val, k = bm.group(0), bm.end()
            except (ValueError, IndexError):
                break
            fields.setdefault(fm.group(1).lower(), val)
            cm = re.compile(r"\s*,").match(src, k)
            if not cm:
                break
            i = cm.end()
        entries[m.group(2)] = fields
    return entries


def format_ref(key, f):
    venue = f.get("journal") or f.get("booktitle") or f.get("howpublished") or f.get("publisher") or ""
    if not venue and f.get("eprint"):
        venue = "arXiv:" + f["eprint"]
    authors = tex_plain(re.sub(r"\s+and\s+", ", ", f.get("author", f.get("editor", ""))))
    bits = [authors, "<em>%s</em>" % tex_plain(f.get("title", "")) if f.get("title") else "", tex_plain(venue),
            tex_plain(f.get("year", ""))]
    return '<li id="ref-%s"><span class="refkey">%s</span> %s</li>' % (
        anchor_id(key), html.escape(key), ". ".join(b for b in bits if b) + ".")


# --------------------------------------------------------------------------
# page template
# --------------------------------------------------------------------------
PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="revise-by-comment tex2page">
<title>__PAGE_TITLE__</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600&family=STIX+Two+Text:ital,wght@0,400;0,600;1,400&display=swap" rel="stylesheet">
<style>
/* Layout idea: one reading column of manuscript text with a sticky section rail on wide screens. */
:root {
  --paper: #fbfcfd;
  --panel: #f0f3f6;
  --ink: #1a2330;
  --muted: #5b6878;
  --rule: #d5dbe3;
  --accent: #1f5f8b;
  --mark: #b3261e;
  --font-body: "STIX Two Text", "Times New Roman", Times, serif;
  --font-ui: "IBM Plex Sans", "Helvetica Neue", Arial, sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --paper: #151a21; --panel: #1e252e; --ink: #e3e8ee; --muted: #9aa7b6; --rule: #323c48; --accent: #7fb8de;
    --mark: #ff8a80;
    color-scheme: dark;
  }
}
:root[data-theme="dark"] {
  --paper: #151a21; --panel: #1e252e; --ink: #e3e8ee; --muted: #9aa7b6; --rule: #323c48; --accent: #7fb8de;
  --mark: #ff8a80;
  color-scheme: dark;
}
* { box-sizing: border-box; }
html { scroll-padding-top: 16px; }
body { margin: 0; background: var(--paper); color: var(--ink); font-family: var(--font-body); font-size: 18px; line-height: 1.6; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
a:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.shell { display: grid; grid-template-columns: minmax(0, 1fr); gap: 40px; max-width: 1120px; margin: 0 auto; padding: 32px 20px 96px; }
@media (min-width: 1000px) { .shell { grid-template-columns: 250px minmax(0, 1fr); } }
nav.rail { font-family: var(--font-ui); font-size: 13.5px; line-height: 1.35; }
@media (min-width: 1000px) { nav.rail { position: sticky; top: 16px; align-self: start; max-height: calc(100vh - 32px); overflow-y: auto; } }
nav.rail h2 { font-size: 12px; font-weight: 600; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); margin: 0 0 10px; padding: 0; border: 0; }
nav.rail ol { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
nav.rail li.lvl1 { padding-left: 18px; }
nav.rail li.lvl0 { font-weight: 500; margin-top: 4px; }
nav.rail a { color: var(--ink); }
nav.rail .num { color: var(--muted); }
main { max-width: 72ch; min-width: 0; }
header.paper { border-bottom: 1px solid var(--rule); padding-bottom: 20px; margin-bottom: 24px; }
header.paper .kicker { font-family: var(--font-ui); font-size: 13px; color: var(--muted); margin: 0 0 10px; }
h1 { font-family: var(--font-ui); font-weight: 600; font-size: 30px; line-height: 1.2; margin: 0 0 12px; text-wrap: balance; }
header.paper .authors { margin: 0; color: var(--muted); }
h2, h3, h4 { font-family: var(--font-ui); text-wrap: balance; line-height: 1.25; }
h2 { font-size: 22px; font-weight: 600; margin: 48px 0 12px; padding-top: 16px; border-top: 1px solid var(--rule); }
h2.plain { border: 0; padding: 0; margin: 0 0 8px; font-size: 14px; letter-spacing: .08em; text-transform: uppercase; color: var(--muted); }
h3 { font-size: 18px; font-weight: 600; margin: 32px 0 8px; }
h4 { font-size: 16px; font-weight: 500; font-style: italic; margin: 24px 0 6px; }
h2 .num, h3 .num, h4 .num { color: var(--accent); margin-right: 4px; }
p { margin: 0 0 14px; }
.abstract, .keywords { background: var(--panel); padding: 16px 20px; border-radius: 4px; }
.abstract { margin-bottom: 8px; }
.abstract p:last-child, .keywords p:last-child { margin-bottom: 0; }
.keywords { margin-bottom: 8px; font-size: 16px; }
.thm { border-left: 3px solid var(--accent); padding: 2px 0 2px 16px; margin: 18px 0; }
.thm-stmt { font-style: italic; }
.thm-stmt em { font-style: normal; }
.thm p:last-child, .proof p:last-child { margin-bottom: 0; }
.thm-head { font-family: var(--font-ui); font-style: normal; font-weight: 600; font-size: 16px; }
.proof { margin: 14px 0 20px; }
.proof-head { font-style: italic; }
.runin { font-family: var(--font-ui); font-size: 16px; }
.qed { float: right; color: var(--muted); }
ol.tex-enumerate, ol.tex-itemize, ol.tex-description { margin: 0 0 14px; padding-left: 0; list-style: none; counter-reset: item; }
ol.tex-enumerate > li { counter-increment: item; position: relative; padding-left: 2.2em; }
ol.tex-enumerate > li:not(.custom)::before { content: counter(item) ")"; position: absolute; left: .4em; }
ol.tex-itemize > li { position: relative; padding-left: 1.6em; }
ol.tex-itemize > li:not(.custom)::before { content: "\2022"; position: absolute; left: .5em; color: var(--muted); }
ol.tex-enumerate > li.custom, ol.tex-itemize > li.custom, ol.tex-description > li { padding-left: .4em; }
ol.tex-description .li-label { font-weight: 600; }
li p { margin-bottom: 6px; }
figure { margin: 28px 0; }
figure img { display: block; max-width: 100%; height: auto; background: #fff; border: 1px solid var(--rule); }
figcaption { font-size: 15.5px; color: var(--muted); margin-top: 10px; }
figcaption p { margin: 0; }
.fig-head { font-family: var(--font-ui); font-weight: 600; color: var(--ink); }
.diagram-note { font-family: var(--font-ui); font-size: 14.5px; background: var(--panel); border: 1px dashed var(--rule); padding: 14px 16px; border-radius: 4px; }
.table-wrap { overflow-x: auto; margin: 0 0 14px; }
table { border-collapse: collapse; font-size: 16px; font-variant-numeric: tabular-nums; }
th, td { border-bottom: 1px solid var(--rule); padding: 6px 12px; text-align: left; vertical-align: top; }
th { font-family: var(--font-ui); font-size: 14px; font-weight: 600; border-bottom: 2px solid var(--rule); }
pre { overflow-x: auto; background: var(--panel); padding: 12px 14px; border-radius: 4px; font-size: 14px; line-height: 1.45; }
code { font-size: .88em; }
blockquote { margin: 0 0 14px; padding-left: 16px; border-left: 3px solid var(--rule); color: var(--muted); }
.cite { font-family: var(--font-ui); font-size: .82em; }
.fn { font-size: .88em; color: var(--muted); }
.sc { font-variant: small-caps; }
.tc[data-color="red"] { color: var(--mark); }
.missing { color: var(--mark); font-weight: 600; }
.notice { font-family: var(--font-ui); font-size: 14px; border: 1px solid var(--mark); color: var(--mark); padding: 10px 14px; border-radius: 4px; margin-bottom: 20px; }
mjx-container[display="true"] { overflow-x: auto; overflow-y: hidden; max-width: 100%; padding: 2px 0; }
section.refs ol { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; font-size: 15.5px; }
.refkey { font-family: var(--font-ui); font-size: 13px; color: var(--accent); margin-right: 6px; }
.apply { margin-top: 20px; padding-top: 16px; border-top: 1px solid var(--rule); display: flex; flex-direction: column; gap: 8px; }
.apply button { font: 500 13.5px var(--font-ui); color: var(--paper); background: var(--accent); border: 0; border-radius: 4px; padding: 9px 12px; cursor: pointer; text-align: center; }
.apply button:hover { filter: brightness(1.08); }
.apply button:focus-visible { outline: 2px solid var(--ink); outline-offset: 2px; }
.apply button:disabled { opacity: .55; cursor: default; }
.apply p { margin: 0; font-size: 12.5px; color: var(--muted); }
</style>
<script>
window.MathJax = {
  loader: { load: ['[tex]/mathtools'] },
  tex: {
    packages: { '[+]': ['mathtools'], '[-]': ['noundefined'] },
    inlineMath: [['\\(', '\\)']],
    displayMath: [['\\[', '\\]']],
    processEnvironments: true,
    tags: 'ams',
    macros: __MACROS__
  },
  svg: { fontCache: 'global' },
  options: { skipHtmlTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code'] },
  startup: {
    pageReady: function () {
      return MathJax.startup.defaultPageReady().then(function () {
        var bad = document.querySelectorAll('[data-mjx-error]');
        var seen = {}, msgs = [];
        for (var i = 0; i < bad.length; i++) {
          var t = bad[i].getAttribute('data-mjx-error');
          if (!seen[t]) { seen[t] = 1; msgs.push(t); }
        }
        document.documentElement.setAttribute('data-math-errors', String(bad.length));
        if (bad.length) {
          var box = document.getElementById('math-errors');
          box.textContent = bad.length + ' formula(s) did not render: ' + msgs.slice(0, 6).join('; ');
          box.hidden = false;
        }
      });
    }
  }
};
</script>
<script async src="https://cdnjs.cloudflare.com/ajax/libs/mathjax/3.2.2/es5/tex-svg.min.js"></script>
</head>
<body>
<div class="shell">
<nav class="rail" aria-label="Sections">
<h2>Sections</h2>
<ol>
__TOC__
</ol>
__APPLY__
</nav>
<main>
<header class="paper">
<p class="kicker">__KICKER__</p>
<h1>__TITLE__</h1>
<p class="authors">__AUTHORS__</p>
</header>
<div id="math-errors" class="notice" role="status" hidden></div>
__CONTENT__
__REFS__
</main>
</div>
__APPLY_JS__
</body>
</html>
"""

APPLY_HTML = """<div class="apply" data-uncommentable>
<button type="button" id="apply-all">Apply all unresolved comments</button>
<p id="apply-status" role="status">Sends one request to Claude to act on every open comment on this page.</p>
</div>"""

APPLY_JS = """<script>
(function () {
  var btn = document.getElementById('apply-all');
  var status = document.getElementById('apply-status');
  var REQUEST = 'Apply all unresolved comments on this page.';
  function say(t) { status.textContent = t; }
  btn.addEventListener('click', async function () {
    btn.disabled = true;
    try {
      var c = (window.claude && window.claude.use) ? await window.claude.use('comments') : null;
      if (!c) { say('Not available in this view. Ask Claude in the chat to apply all unresolved comments.'); return; }
      var can = await c.canSendToClaude();
      if (can !== 'available') {
        say(can === 'no_session'
          ? 'No Claude session can receive this right now. Ask in the chat instead.'
          : 'Sending to Claude is not available in this view. Ask in the chat instead.');
        return;
      }
      var anchor = await c.anchorFor(document.querySelector('h1'));
      await c.sendToClaude({ anchor: anchor, text: REQUEST });
      say('Sent. Claude will reply in a new thread on the title.');
    } catch (e) {
      var code = e && e.code;
      if (code === 'consent_required') say('Not sent: allow this page to comment as you, then press again.');
      else if (code === 'claude_unavailable') say('Not sent: Claude is unavailable right now. Ask in the chat instead.');
      else if (code === 'rate_limited') say('Not sent: too many requests. Wait a moment and press again.');
      else say('Not sent. Ask Claude in the chat to apply all unresolved comments.');
    } finally {
      btn.disabled = false;
    }
  });
})();
</script>"""


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------
def render_fragment(raw, ctx):
    """Title, author line and similar short pieces."""
    s = protect_math(raw, ctx)
    s = inline(html.escape(s, quote=False), ctx)
    return restore(" ".join(s.split()))


def clean_authors(raw):
    raw = sub_command(raw, ["thanks", "IEEEmembership", "IEEEauthorblockA", "footnote", "email", "affil",
                            "orcidlink", "inst", "textsuperscript", "authorrefmark"], 1, lambda n, o, a: "", nopt=1)
    raw = re.sub(r"\$\^?\{?[^$]*\}?\$", "", raw)
    raw = re.sub(r"\\(?:texttt|url|href)\{[^{}]*@[^{}]*\}", "", raw)
    raw = re.sub(r"\\and(?![a-zA-Z])", ", ", raw)
    raw = re.sub(r"\\\\\*?(?:\[[^\]]*\])?", ", ", raw)
    raw = re.sub(r"\s+", " ", raw)
    raw = re.sub(r"\s+,", ",", raw)
    raw = re.sub(r",(\s*,)+", ",", raw)
    return raw.strip(" ,")


def build(args):
    src_path = os.path.abspath(args.tex)
    ctx = Ctx()
    ctx.base = os.path.dirname(src_path)
    ctx.out = os.path.abspath(args.out)
    ctx.warnings = []
    ctx.math, ctx.eq_labels = [], set()
    ctx.labels, ctx.pending_labels, ctx.missing_refs = {}, [], []
    ctx.cited, ctx.toc, ctx.unknown_envs = [], [], []
    ctx.images, ctx.images_missing = [], []
    ctx.counters, ctx.floats, ctx.stats = {}, {}, {}
    ctx.has_abstract = False
    os.makedirs(ctx.out, exist_ok=True)

    cfg = {}
    cfg_path = args.config or os.path.join(ctx.base, ".revise-by-comment.json")
    if os.path.isfile(cfg_path):
        try:
            with open(cfg_path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except (OSError, ValueError) as exc:
            ctx.warnings.append("could not read %s: %s" % (cfg_path, exc))
    elif args.config:
        ctx.warnings.append("config file not found: %s" % cfg_path)
    page_title = args.page_title or cfg.get("page_title") or "Draft Reading Copy"

    full = load_source(src_path, warnings=ctx.warnings)
    k = full.find("\\begin{document}")
    preamble, body = (full[:k], full[k + 16:]) if k >= 0 else ("", full)
    e = body.find("\\end{document}")
    if e >= 0:
        body = body[:e]

    cls = re.search(r"\\documentclass(?:\[[^\]]*\])?\{([^{}]+)\}", preamble)
    cls_name = cls.group(1).strip() if cls else ""
    style = args.numbering or cfg.get("numbering") or "auto"
    if style == "auto":
        style = "ieee" if re.search(r"ieee", cls_name, re.I) else "arabic"
    ctx.num = Numbering(style)
    ctx.graphicspath = re.findall(r"\{([^{}]+)\}", (re.search(r"\\graphicspath\{((?:\{[^{}]*\}\s*)+)\}", full) or [None, ""])[1])
    ctx.theorems = parse_theorems(full)
    macros = parse_macros(full)
    extra = dict(cfg.get("macros") or {})
    if args.macros:
        with open(args.macros, encoding="utf-8") as fh:
            extra.update(json.load(fh))
    for name, d in extra.items():
        macros[name.lstrip("\\")] = (0, None, d) if isinstance(d, str) else (int(d[1]), (d[2] if len(d) > 2 else None), d[0])

    def first_arg(cmd, text):
        m = re.search(r"\\%s\*?(?:\[[^\]]*\])?\s*\{" % cmd, text)
        if not m:
            return ""
        try:
            return balanced(text, m.end() - 1)[0]
        except ValueError:
            return ""
    title_raw = sub_command(first_arg("title", full), ["thanks", "footnote"], 1, lambda n, o, a: "", nopt=1)
    author_raw = ", ".join(clean_authors(g) for g in
                           [balanced(full, m.end() - 1)[0] for m in re.finditer(r"\\author(?:\[[^\]]*\])?\s*\{", full)])

    # bibliography sources
    bib_files = list(args.bib or [os.path.join(ctx.base, b) for b in cfg.get("bib") or []])
    if not bib_files:
        names = re.findall(r"\\addbibresource\{([^{}]+)\}", full)
        for grp in re.findall(r"\\bibliography\{([^{}]+)\}", full):
            names.extend(n.strip() for n in grp.split(","))
        for n in names:
            for cand in (n, n + ".bib"):
                p = os.path.join(ctx.base, cand)
                if os.path.isfile(p) and p not in bib_files:
                    bib_files.append(p)

    # pieces that are dropped or replaced before block conversion
    body = re.sub(r"\\begin\{(IEEEbiography(?:nophoto)?)\}.*?\\end\{\1\}", "", body, flags=re.S)
    body = re.sub(r"\\begin\{thebibliography\}.*?\\end\{thebibliography\}", "", body, flags=re.S)
    notes = list(cfg.get("diagram_notes") or [])
    if args.diagram_notes:
        with open(args.diagram_notes, encoding="utf-8") as fh:
            notes = json.load(fh)
    dcount = [0]

    def diagram(m):
        note = notes[dcount[0]] if dcount[0] < len(notes) else "Diagram drawn in LaTeX (not rendered here; see the PDF)."
        dcount[0] += 1
        return keep('<div class="diagram-note">%s</div>' % html.escape(note))
    body = re.sub(r"\\begin\{(tikzpicture|pgfpicture|picture|circuitikz|tikzcd)\}.*?\\end\{\1\}", diagram, body, flags=re.S)
    body = re.sub(r"\\begin\{(algorithm\*?|algorithmic)\}(.*?)\\end\{\1\}",
                  lambda m: B + keep('<pre class="verb">%s</pre>' % html.escape(m.group(2).strip("\n"))) + B,
                  body, flags=re.S)

    body = protect_math(body, ctx)
    body = expand_text_macros(body, macros, ctx)
    body = html.escape(body, quote=False)
    body = convert_blocks(body, ctx)
    body = inline(body, ctx)

    plain = re.sub("\x00\\d+\x00", " ", body)
    leftovers = sorted(set(re.findall(r"\\[a-zA-Z]+", plain)))
    content = restore(paragraphs(body))

    # references
    bib = {}
    for p in bib_files:
        try:
            with open(p, encoding="utf-8", errors="replace") as fh:
                bib.update(parse_bib(fh.read()))
        except OSError:
            ctx.warnings.append("could not read bibliography %s" % p)
    missing_cites = [k for k in ctx.cited if k not in bib] if bib else []
    refs_html = ""
    if bib and ctx.cited:
        items = "\n".join(format_ref(k, bib[k]) for k in sorted(ctx.cited, key=str.lower) if k in bib)
        refs_html = '<section class="refs" id="references">\n<h2>References</h2>\n<ol>\n%s\n</ol>\n</section>' % items
    elif ctx.cited:
        ctx.warnings.append("no .bib file found; the page has no reference list")

    toc = []
    if ctx.has_abstract:
        toc.append('<li class="lvl0"><a href="#abstract">Abstract</a></li>')
    for lvl, aid, head, title in ctx.toc:
        t = restore(inline(title, ctx))
        num_html = '<span class="num">%s</span> ' % head if head else ""
        toc.append('<li class="lvl%d"><a href="#%s">%s%s</a></li>' % (lvl, aid, num_html, t))
    if refs_html:
        toc.append('<li class="lvl0"><a href="#references">References</a></li>')

    rel = os.path.relpath(src_path)
    label = args.source_label or cfg.get("source_label") or (os.path.basename(src_path) if rel.startswith("..") else rel)
    kicker = ("Reading copy of <code>%s</code>, generated %s. Select text to comment. Layout differs from the "
              "PDF; citations show their BibTeX keys." % (html.escape(label), datetime.date.today().isoformat()))
    mj_macros = macros_for_mathjax(macros, ctx.math)
    page = PAGE
    for key, val in (("__PAGE_TITLE__", html.escape(page_title)),
                     ("__MACROS__", json.dumps(mj_macros, sort_keys=True).replace("</", "<\\/")),
                     ("__TOC__", "\n".join(toc)),
                     ("__APPLY__", "" if args.no_apply_button else APPLY_HTML),
                     ("__APPLY_JS__", "" if args.no_apply_button else APPLY_JS),
                     ("__KICKER__", kicker),
                     ("__TITLE__", render_fragment(title_raw, ctx) or html.escape(page_title)),
                     ("__AUTHORS__", render_fragment(author_raw, ctx)),
                     ("__CONTENT__", content),
                     ("__REFS__", refs_html)):
        page = page.replace(key, val)
    with open(os.path.join(ctx.out, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(page)

    files = [{"as": "index.html", "path": os.path.join(ctx.out, "index.html")}]
    files += [{"as": rel, "path": os.path.join(ctx.out, rel)} for rel in ctx.images]
    summary = {
        "source": src_path,
        "out": ctx.out,
        "files": files,
        "numbering": style,
        "sections": sum(1 for t in ctx.toc if t[0] == 0),
        "numbered": dict(ctx.stats, **{("Fig." if k == "figure" else "Table"): v for k, v in ctx.floats.items()}),
        "labels": len(ctx.labels),
        "equation_labels": len(ctx.eq_labels),
        "formulas": len(ctx.math),
        "citations": len(ctx.cited),
        "bib_files": bib_files,
        "mathjax_macros": sorted(mj_macros),
        "leftover_text_macros": leftovers,
        "unknown_environments": ctx.unknown_envs,
        "missing_refs": sorted(set(ctx.missing_refs)),
        "missing_cites": missing_cites,
        "images_missing": ctx.images_missing,
        "unresolved_tokens": len(re.findall("\x00", page)),
        "warnings": ctx.warnings,
        "bytes": len(page.encode("utf-8")),
    }
    with open(os.path.join(ctx.out, "build.json"), "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    return summary


def main():
    ap = argparse.ArgumentParser(description="Render a LaTeX manuscript as a commentable HTML reading copy.")
    ap.add_argument("tex", help="main .tex file")
    ap.add_argument("--out", required=True, help="output directory (index.html, img/, build.json)")
    ap.add_argument("--bib", action="append", help=".bib file (repeatable); default: those the source names")
    ap.add_argument("--page-title", help='browser-tab title, two to four words (default "Draft Reading Copy")')
    ap.add_argument("--numbering", choices=["auto", "ieee", "arabic"], help="section numbering style (default: auto)")
    ap.add_argument("--config", help="settings file; default: .revise-by-comment.json beside the main .tex, if present")
    ap.add_argument("--macros", help='JSON of extra macros: {"name": "body"} or {"name": ["body", nargs]}')
    ap.add_argument("--diagram-notes", help="JSON list of one-line descriptions for TikZ diagrams, in order")
    ap.add_argument("--source-label", help="how to name the source in the page header (default: relative path)")
    ap.add_argument("--no-apply-button", action="store_true", help='omit the "Apply all unresolved comments" button')
    summary = build(ap.parse_args())
    print(json.dumps(summary, indent=2))
    problems = [k for k in ("leftover_text_macros", "unknown_environments", "missing_refs", "missing_cites",
                            "images_missing", "warnings") if summary[k]] + (["unresolved_tokens"] if summary["unresolved_tokens"] else [])
    if problems:
        print("CHECK: " + ", ".join(problems), file=sys.stderr)


if __name__ == "__main__":
    main()
