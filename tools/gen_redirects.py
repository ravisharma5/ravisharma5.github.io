"""Generate one static redirect page per old project page.

Reads the frozen page inventory (pages.txt, one site-relative path per line;
the empty line is the site root) and writes otel-telco-blueprints/<path>index.html
for each path, pointing at the same path on the new site. Standard library only.

Usage: python3 -B tools/gen_redirects.py [--pages pages.txt] [--root .]
"""

import argparse
import re
import shutil
import sys
from pathlib import Path
from string import Template

NEW = "https://open-experiments.github.io/open-telco-harness/"
OUT = "otel-telco-blueprints"
# Lowercase segments, each ending in a slash; the root is the empty string.
PATH = re.compile(r"^(?:[a-z0-9][a-z0-9-]*/)*$")
TOOLS = Path(__file__).resolve().parent
TEMPLATE = Template((TOOLS / "page.html").read_text(encoding="utf-8"))


def read_pages(pages_file: Path) -> list[str]:
    """Return every path in pages.txt, keeping the empty root line; stop on any bad line."""
    text = pages_file.read_bytes().decode("utf-8")  # no newline translation
    if "\r" in text:
        sys.exit(f"{pages_file}: carriage return found; use plain newlines")
    lines = text.splitlines()
    if not lines:
        sys.exit(f"{pages_file}: no pages")
    seen = set()
    for n, line in enumerate(lines, 1):
        if not PATH.fullmatch(line):
            sys.exit(f"{pages_file}:{n}: bad path {line!r}")
        if line in seen:
            sys.exit(f"{pages_file}:{n}: duplicate path {line!r}")
        seen.add(line)
    return lines


def render(path: str) -> str:
    target = NEW + path
    label = target.removeprefix("https://")
    return TEMPLATE.substitute(target=target, label=label)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pages", type=Path, default=TOOLS.parent / "pages.txt")
    ap.add_argument("--root", type=Path, default=TOOLS.parent)
    args = ap.parse_args(argv)

    paths = read_pages(args.pages)  # validates everything before touching the tree
    out = args.root / OUT
    if out.exists():
        shutil.rmtree(out)
    for path in paths:
        dest = out / path / "index.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(render(path), encoding="utf-8", newline="\n")
    print(f"redirects: {len(paths)} pages written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
