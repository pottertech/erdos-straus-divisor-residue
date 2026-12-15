#!/usr/bin/env python3
"""Guard: docs/manuscript.html must still describe paper/manuscript.tex.

Issue #8: the committed pandoc render is the published copy of the paper, but
nothing rebuilt or diffed it, so it silently rotted. The drift this guard is
written to catch is the one that actually happened in this repository: after
the title edit at 624fc6a ("... and the Chebotarev Axiom" ->
"... and Its Six Axioms") and the round-4 abstract, docs/manuscript.html kept
the *new* date label ("August 26, 2026 (Revision 11, Conditional
Formalization)") on top of the *old* title ("A Divisor-Residue Criterion for
Bounded A-Parameters ...") and the superseded Revision 9 abstract. A render
like that looks current at a glance, which is why it survived a review round.

It compares NORMALISED CONTENT, never bytes. The render hard-codes
`<meta name="generator" content="pandoc 3.10.1">` and pandoc's default
stylesheet block, so a byte-equality check would go red on every pandoc bump
and teach everyone to ignore it. What is compared:

  1. title  : tex `\\title{...}`            vs html `<title>`
  2. date   : tex `\\date{...}`             vs html `<p class="date">`
  3. headings: tex `\\section`/`\\subsection` vs html `<h1>`/`<h2>` (excluding
               the document title heading), in document order
  4. abstract: tex `\\begin{abstract}...\\end{abstract}` paragraph set vs html
               `<div class="abstract">` paragraph set, in order

Each item is flattened from LaTeX/HTML markup to plain text before comparison:
markup commands are unwrapped, math delimiters dropped, pandoc's reflowed line
breaks collapsed to single spaces, and typographic dashes/quotes folded. The
LaTeX inside pandoc's math spans is kept verbatim by pandoc, so the same
flattener runs on both sides and inline math cancels out.

Usage:
    python scripts/check_html_tex_sync.py [--tex paper/manuscript.tex] \
                                          [--html docs/manuscript.html]

Exit status: 0 in sync, 1 drift detected, 2 could not read/parse an input.
"""

from __future__ import annotations

import argparse
import difflib
import html as htmlmod
import re
import sys
import unicodedata

DEFAULT_TEX = "paper/manuscript.tex"
DEFAULT_HTML = "docs/manuscript.html"

# --- flattening: LaTeX-ish markup -> plain text ------------------------------
# Applied to the tex source and to the text of the html render (pandoc leaves
# inline math as LaTeX, so both sides need the same treatment).

TEXT_MACROS = (
    r"emph|textbf|textit|texttt|textrm|textsc|textsf|textnormal|text"
    r"|underline|mbox|mathrm|mathbf|mathit|operatorname|code"
    r"|textsuperscript|textsubscript"
)

# Braced accent macros: replace outright, the brace already delimits the macro.
ACCENTS_BRACED = [
    (r"\H{o}", "ő"),
    (r"\H{u}", "ű"),
    (r"\'{e}", "é"),
    (r'\"{o}', "ö"),
    (r"\`{a}", "à"),
]

# One-character accent macros: replace only when no letter follows, so `\omega`
# is not eaten by the `\o` entry.
ACCENTS_CHAR = [
    (r"\'e", "é"),
    (r'\"o', "ö"),
    (r"\`a", "à"),
    (r"\ss", "ß"),
    (r"\o", "ø"),
]

ESCAPES = [
    (r"\%", "%"),
    (r"\_", "_"),
    (r"\&", "&"),
    (r"\#", "#"),
    (r"\$", " "),
    (r"\{", "{"),
    (r"\}", "}"),
]

PUNCT_FOLD = {
    "—": "-",   # em dash
    "–": "-",   # en dash
    "“": '"',
    "”": '"',
    "‘": "'",
    "’": "'",
    "\u2212": "-",  # minus sign
    "\u00a0": " ",
}


def flatten(text: str, strip_tex_comments: bool) -> str:
    """Reduce LaTeX-ish markup to comparable plain text."""
    if strip_tex_comments:
        text = re.sub(r"(?<!\\)%.*$", "", text, flags=re.M)
    for src, dst in ACCENTS_BRACED:
        text = text.replace(src, dst)
    for src, dst in ACCENTS_CHAR:
        text = re.sub(re.escape(src) + r"(?![A-Za-z])", dst, text)
    # unwrap \emph{...}, \texttt{...}, ... ; a few passes handles nesting
    for _ in range(6):
        text = re.sub(r"\\(" + TEXT_MACROS + r")\s*\{([^{}]*)\}", r"\2", text)
    for env in ("enumerate", "itemize", "description"):
        text = text.replace("\\begin{%s}" % env, " ").replace("\\end{%s}" % env, " ")
    text = re.sub(r"\\item\b", " ", text)
    # math delimiters: keep the content, drop the delimiters
    for delim in (r"\(", r"\)", r"\[", r"\]"):
        text = text.replace(delim, " ")
    text = text.replace("$", " ")
    for src, dst in ESCAPES:
        text = text.replace(src, dst)
    text = text.replace("{,}", "")          # thousands separators: 10{,}000
    text = re.sub(r"\\[,;:! ]", " ", text)  # spacing commands
    text = text.replace("~", " ")
    text = text.replace("\\\\", " ")        # tex line break
    text = text.replace("---", "—").replace("--", "–")
    text = text.replace("``", "“").replace("''", "”")
    text = text.replace("\\", " ")          # any surviving command
    return text


def from_tex(text: str) -> str:
    return flatten(text, strip_tex_comments=True)


def from_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>", " ", text)
    text = re.sub(r"<[^>]+>", "", text)
    return flatten(htmlmod.unescape(text), strip_tex_comments=False)


def normalise(text: str, converter) -> str:
    text = converter(text)
    for src, dst in PUNCT_FOLD.items():
        text = text.replace(src, dst)
    text = unicodedata.normalize("NFKC", text)
    return re.sub(r"\s+", " ", text).strip()


# --- extraction -------------------------------------------------------------


def brace_group(text: str, start: int) -> str:
    """Return the contents of the {...} group whose '{' is at `start`."""
    if text[start] != "{":
        raise ValueError("expected '{' at %d" % start)
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{" and (i == 0 or text[i - 1] != "\\"):
            depth += 1
        elif text[i] == "}" and text[i - 1] != "\\":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i]
    raise ValueError("unbalanced braces")


def tex_command_arg(tex: str, command: str):
    m = re.search(r"\\" + command + r"\s*\{", tex)
    return None if not m else brace_group(tex, m.end() - 1)


def tex_headings(tex: str) -> list[str]:
    out = []
    for m in re.finditer(r"\\(?:sub)*section\*?\s*\{", tex):
        out.append(brace_group(tex, m.end() - 1))
    return out


def tex_abstract_paragraphs(tex: str) -> list[str]:
    m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", tex, re.S)
    if not m:
        raise ValueError("no abstract environment in tex")
    body = m.group(1).strip()
    return [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]


def html_title(doc: str):
    m = re.search(r"<title>(.*?)</title>", doc, re.S)
    return None if not m else m.group(1)


def html_date(doc: str):
    m = re.search(r'<p class="date">(.*?)</p>', doc, re.S)
    return None if not m else m.group(1)


def html_headings(doc: str) -> list[str]:
    out = []
    for m in re.finditer(r"<h([1-6])([^>]*)>(.*?)</h\1>", doc, re.S):
        if 'class="title"' in m.group(2):
            continue  # the document title, compared against <title> above
        out.append(m.group(3))
    return out


def html_abstract_paragraphs(doc: str) -> list[str]:
    m = re.search(r'<div class="abstract">(.*?)\n\s*</div>', doc, re.S)
    if not m:
        raise ValueError('no <div class="abstract"> block in html')
    body = m.group(1)
    body = re.sub(r'<div class="abstract-title">.*?</div>', "", body, flags=re.S)
    return [p for p in re.findall(r"<p>(.*?)</p>", body, re.S) if p.strip()]


# --- comparison -------------------------------------------------------------

MAX_DIFF_LINES = 24


def short(text: str, width: int = 88) -> str:
    return text if len(text) <= width else text[: width - 3] + "..."


def compare_scalar(label: str, expected: str, actual: str, problems: list[str]) -> None:
    if expected == actual:
        print("  ok   %s" % label)
        return
    problems.append("%s differs" % label)
    print("  FAIL %s" % label)
    # A word-level diff, not two truncated lines: a stale title often differs
    # only past the point where a truncation would cut, and two identical-looking
    # lines is exactly the kind of message people learn to ignore.
    diff = difflib.unified_diff(
        expected.split(), actual.split(), "tex", "html", lineterm="", n=4
    )
    for line in list(diff)[:MAX_DIFF_LINES]:
        print("       %s" % line)
    if len(expected) > 200 or len(actual) > 200:
        print("       tex  (%d chars): %s" % (len(expected), short(expected, 160)))
        print("       html (%d chars): %s" % (len(actual), short(actual, 160)))


def compare_sequence(
    label: str, expected: list[str], actual: list[str], problems: list[str]
) -> None:
    if expected == actual:
        print("  ok   %s (%d)" % (label, len(expected)))
        return
    problems.append("%s differ" % label)
    print("  FAIL %s" % label)
    print("       tex  count: %d" % len(expected))
    print("       html count: %d" % len(actual))
    limit = min(len(expected), len(actual))
    reported = 0
    for i in range(limit):
        if expected[i] == actual[i]:
            continue
        reported += 1
        if reported > 3:
            print("       ... further mismatches suppressed")
            break
        print("       item %d:" % i)
        diff = difflib.unified_diff(
            expected[i].split(), actual[i].split(), "tex", "html", lineterm="", n=3
        )
        for line in list(diff)[:MAX_DIFF_LINES]:
            print("         %s" % line)
    missing = [h for h in expected[limit:]]
    extra = [h for h in actual[limit:]]
    for h in missing[:3]:
        print("       only in tex : %s" % short(h, 120))
    for h in extra[:3]:
        print("       only in html: %s" % short(h, 120))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", metavar="TEX HTML",
                    help="optional positional TEX and HTML paths")
    ap.add_argument("--tex", default=DEFAULT_TEX, help="LaTeX source (default: %s)" % DEFAULT_TEX)
    ap.add_argument("--html", default=DEFAULT_HTML, help="pandoc render (default: %s)" % DEFAULT_HTML)
    args = ap.parse_args(argv)

    tex_path, html_path = args.tex, args.html
    if len(args.files) > 2:
        ap.error("expected at most two positional paths: TEX HTML")
    if args.files:
        tex_path = args.files[0]
    if len(args.files) == 2:
        html_path = args.files[1]

    try:
        tex = open(tex_path, encoding="utf-8").read()
        doc = open(html_path, encoding="utf-8").read()
    except OSError as exc:
        print("::error::cannot read input: %s" % exc, file=sys.stderr)
        return 2

    print("checking %s against %s" % (html_path, tex_path))
    try:
        tex_title = tex_command_arg(tex, "title")
        tex_date = tex_command_arg(tex, "date")
        headings_tex = tex_headings(tex)
        abstract_tex = tex_abstract_paragraphs(tex)
        html_title_text = html_title(doc)
        headings_html = html_headings(doc)
        abstract_html = html_abstract_paragraphs(doc)
    except ValueError as exc:
        print("::error::cannot parse input: %s" % exc, file=sys.stderr)
        return 2

    problems: list[str] = []

    if tex_title is None:
        print("::error::no \\title{...} in %s" % tex_path, file=sys.stderr)
        return 2
    if html_title_text is None:
        print("::error::no <title> in %s" % html_path, file=sys.stderr)
        return 2

    compare_scalar(
        "title", normalise(tex_title, from_tex), normalise(html_title_text, from_html), problems
    )
    compare_scalar(
        "date", normalise(tex_date or "", from_tex), normalise(html_date(doc) or "", from_html), problems
    )
    compare_sequence(
        "headings",
        [normalise(h, from_tex) for h in headings_tex],
        [normalise(h, from_html) for h in headings_html],
        problems,
    )
    compare_sequence(
        "abstract paragraphs",
        [normalise(p, from_tex) for p in abstract_tex],
        [normalise(p, from_html) for p in abstract_html],
        problems,
    )

    if problems:
        print()
        print("::error::%s is out of sync with %s (%s)." % (html_path, tex_path, "; ".join(problems)))
        print("Regenerate the render from the current source and commit it:")
        print("    pandoc paper/manuscript.tex -s --mathjax -o docs/manuscript.html")
        return 1
    print()
    print("in sync: title, date, %d headings, %d abstract paragraphs" % (
        len(headings_tex), len(abstract_tex)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
