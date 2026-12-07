#!/usr/bin/env python3
"""Smoke test: build the sample paper and run the checker. Standard library only.

    python3 tests/smoke_test.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "skills" / "revise-by-comment" / "scripts"
SAMPLE = ROOT / "tests" / "sample"
failures = []


def check(name, ok, detail=""):
    print("%s  %s%s" % ("ok  " if ok else "FAIL", name, ("  -> " + str(detail)) if detail and not ok else ""))
    if not ok:
        failures.append(name)


def run(*args):
    return subprocess.run([sys.executable] + [str(a) for a in args], capture_output=True, text=True)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)

    # 1. the converter on a small article-style paper
    r = run(SCRIPTS / "tex2page.py", SAMPLE / "main.tex", "--out", tmp / "page")
    check("tex2page exits cleanly", r.returncode == 0, r.stderr[-400:])
    s = json.loads(r.stdout) if r.returncode == 0 else {}
    page = (tmp / "page" / "index.html").read_text(encoding="utf-8") if s else ""
    check("nothing left unconverted", s.get("leftover_text_macros") == [] and s.get("unknown_environments") == [],
          (s.get("leftover_text_macros"), s.get("unknown_environments")))
    check("no missing references, citations or images",
          s.get("missing_refs") == [] and s.get("missing_cites") == [] and s.get("images_missing") == [], s)
    check("article numbering detected", s.get("numbering") == "arabic", s.get("numbering"))
    check("theorems, table and figure numbered",
          s.get("numbered") == {"Definition": 1, "Theorem": 1, "Lemma": 1, "Table": 1, "Fig.": 1}, s.get("numbered"))
    check("figure copied for publishing", [f["as"] for f in s.get("files", [])] == ["index.html", "img/curve.png"])
    check("author macros passed to MathJax", {"R", "norm", "abs", "argmin"} <= set(s.get("mathjax_macros", [])))
    check("shared counter numbered within section", "Theorem 2.1 (Main)." in page and "Lemma 2.2." in page)
    check("input file inlined", "2.1</span> Objective" in page)
    check("cleveref names resolved", "Theorem&nbsp;2.1" in page and "Table&nbsp;1" in page)
    check("text macro expanded", '<span class="sc">FastFit</span>' in page)
    check("table converted", '<th colspan="2">Accuracy (%)</th>' in page)
    check("appendix lettered", "Appendix A" in page)
    check("comment text removed", "trailing comment" not in page and "whole-line comment" not in page)
    check("apply-all button present", 'id="apply-all"' in page)

    # 2. the checker on the same paper
    r = run(SCRIPTS / "check_tex.py", SAMPLE / "main.tex")
    check("check_tex passes the sample", r.returncode == 0, r.stdout[-400:])

    # 3. the checker on a deliberately broken copy, with a mirror that has drifted
    broken = tmp / "broken"
    shutil.copytree(SAMPLE, broken)
    main = broken / "main.tex"
    text = main.read_text(encoding="utf-8")
    shutil.copyfile(main, broken / "mirror.tex")
    text = text.replace("\\section{Results}", "\\section{Results}\nSee \\ref{nope} and \\cite{nobody}. "
                        "\\textcolor{red}{one\n\ntwo}", 1).replace("\\end{itemize}", "", 1)
    main.write_text(text, encoding="utf-8")
    r = run(SCRIPTS / "check_tex.py", main, "--mirror", broken / "mirror.tex", "--json")
    rep = json.loads(r.stdout)
    errs = " | ".join(rep["errors"])
    check("broken copy fails", r.returncode == 1)
    check("undefined reference reported", "undefined label: nope" in errs, errs)
    check("missing citation reported", "not in the .bib: nobody" in errs, errs)
    check("unclosed environment reported", "itemize" in errs, errs)
    check("paragraph break inside textcolor reported", "paragraph break inside" in errs, errs)
    check("mirror drift reported", any("mirror differs" in w for w in rep["warnings"]), rep["warnings"])

print()
if failures:
    sys.exit("%d check(s) failed: %s" % (len(failures), ", ".join(failures)))
print("all checks passed")
