# revise-by-comment

Comment on your typeset paper; Claude makes the edits in the LaTeX.

A Claude skill for revising a LaTeX paper through comments on a rendered copy of it.

You read a typeset version of your paper in the browser, select text, and write what you want
changed. Claude makes each change in the LaTeX source, rebuilds the page, and answers in the
comment thread. You never have to describe a location in chat or read raw LaTeX to review an edit.

## How it works

1. **Build.** Claude turns your `.tex` source into one web page: math typeset with MathJax,
   numbered sections, theorems, figures and tables, working cross-references, and a section
   sidebar.
2. **Publish.** The page goes up as a private Claude artifact, with commenting on.
3. **Comment.** You select text and comment: "remove this", "move this to Related Work",
   "the flow here is bad", "any alternatives for this word?".
4. **Revise.** For each comment Claude finds the passage in the source, makes the smallest
   edit that satisfies it, applies the same edit to your tracked-changes copy if you keep one,
   checks the source, rebuilds the page, and replies in the thread with what changed and what
   to verify.

The page also has an **Apply all unresolved comments** button, so you can leave a batch of
comments and send them in one go.

## Requirements

- A Claude app that supports skills, can publish artifacts, and can read artifact comments.
  The skill was developed in the Claude desktop app (Code tab).
- Python 3.8 or later. The scripts use only the standard library.
- Optional: a LaTeX installation, so Claude can compile after edits. Without one, the bundled
  checker still catches most edit mistakes, but page count and layout go unverified.
- Optional, for figures stored as PDF or EPS: one of `sips` (macOS), `pdftoppm`, ImageMagick
  or Ghostscript.

## Install

**As a Claude Code plugin**

```bash
claude plugin marketplace add das-werden/revise-by-comment
claude plugin install revise-by-comment@revise-by-comment
```

**As a personal skill**

```bash
git clone https://github.com/das-werden/revise-by-comment.git
mkdir -p ~/.claude/skills
cp -r revise-by-comment/skills/revise-by-comment ~/.claude/skills/
```

**As a `.skill` file**

```bash
python3 package.py
```

This writes `dist/revise-by-comment.skill`, which you can add wherever your Claude app manages skills.

## Use

Open your paper's folder in Claude and ask in your own words, for example:

- "Set up a commentable copy of `paper/main.tex`. I want to mark it up myself."
- "Apply the comments I left on the reading copy."
- "Pick up the revision from yesterday." (Claude finds the page through `.revise-by-comment.json`.)

Claude builds the page and gives you the link. From then on you work on the page.

Two things to know:

- The page is published privately to your own claude.ai account. Nobody else can open it
  unless you share it.
- Claude writes one small file, `.revise-by-comment.json`, next to your main `.tex`. It records
  where the page lives and the build settings, so a later session can resume.

## What is in the repository

| Path | What it is |
|---|---|
| `skills/revise-by-comment/SKILL.md` | The instructions Claude follows |
| `skills/revise-by-comment/scripts/tex2page.py` | LaTeX to commentable HTML page |
| `skills/revise-by-comment/scripts/check_tex.py` | Static checks on the source after an edit |
| `skills/revise-by-comment/references/rewriting.md` | How Claude rewrites a section that reads badly |
| `skills/revise-by-comment/references/page.md` | Building, checking and publishing the page |
| `tests/` | A small sample paper and a smoke test |
| `package.py` | Builds the `.skill` file |

## The scripts on their own

Both scripts work without Claude.

```bash
python3 skills/revise-by-comment/scripts/tex2page.py paper/main.tex --out build/
```

writes `build/index.html` (plus `build/img/`) and prints a JSON summary of what it numbered and
anything it could not convert.

```bash
python3 skills/revise-by-comment/scripts/check_tex.py paper/main.tex --mirror paper/main-annotated.tex
```

reports unbalanced braces and environments, undefined references, citation keys missing from
the `.bib`, and, with `--mirror`, whether a tracked-changes copy that marks edits with
`\textcolor{red}{...}` still equals the clean source once the marks are removed.

## What the page does not show

The page is a reading copy, not a substitute for the PDF.

- TikZ and other drawn diagrams appear as a one-line note.
- `algorithm` environments appear as raw text.
- Citations show their BibTeX keys, because numeric labels depend on the bibliography style.
- Layout is a single column; page breaks and page count are not reproduced.

## Development

```bash
python3 tests/smoke_test.py
```

builds the sample paper in `tests/sample/` and runs the checker on it and on a deliberately
broken copy.

## Status

Early. The converter has been run on IEEE-style and article-style sources. The skill's
instructions come from one real revision and have not yet been evaluated in fresh sessions.

## License

MIT. See [LICENSE](LICENSE).
