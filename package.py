#!/usr/bin/env python3
"""Build dist/revise-by-comment.skill, the single-file form of the skill.

A .skill file is a zip of the skill folder. This script needs only the Python
standard library.

    python3 package.py
"""
import fnmatch
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL = ROOT / "skills" / "revise-by-comment"


def validate():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---", text, re.S)
    if not m:
        return "SKILL.md has no frontmatter"
    fields = dict(line.split(":", 1) for line in m.group(1).split("\n") if ":" in line)
    name = fields.get("name", "").strip()
    desc = fields.get("description", "").strip()
    if set(fields) - {"name", "description", "license", "allowed-tools", "metadata", "compatibility"}:
        return "unexpected frontmatter key"
    if not re.match(r"^[a-z0-9]+(-[a-z0-9]+)*$", name) or len(name) > 64:
        return "name must be kebab-case, at most 64 characters"
    if not desc or len(desc) > 1024 or "<" in desc or ">" in desc:
        return "description must be 1 to 1024 characters with no angle brackets (now %d)" % len(desc)
    if ": " in desc or " #" in desc:
        return "description must stay a plain one-line YAML value (no ': ' or ' #')"
    return None


def main():
    problem = validate()
    if problem:
        sys.exit("Not packaged: " + problem)
    out = ROOT / "dist" / "revise-by-comment.skill"
    out.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(SKILL.rglob("*")):
            if not f.is_file() or "__pycache__" in f.parts or f.name == ".DS_Store" or fnmatch.fnmatch(f.name, "*.pyc"):
                continue
            z.write(f, f.relative_to(SKILL.parent))
            print("  added", f.relative_to(SKILL.parent))
    print("wrote %s (%d bytes)" % (out.relative_to(ROOT), out.stat().st_size))


if __name__ == "__main__":
    main()
