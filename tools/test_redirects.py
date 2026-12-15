"""Tests for gen_redirects.py (stdlib unittest; run with python3 -B)."""

import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
GEN = TOOLS / "gen_redirects.py"
NEW = "https://open-experiments.github.io/open-telco-harness/"
OUT = "otel-telco-blueprints"

CANONICAL = re.compile(r'<link rel="canonical" href="([^"]*)">')
REFRESH = re.compile(r'<meta http-equiv="refresh" content="0; url=([^"]*)">')
SCRIPT = re.compile(r'<script>location\.replace\("([^"]*)" \+ location\.search \+ location\.hash\);</script>')
LINK = re.compile(r'<a href="([^"]*)">')
ANY_URL = re.compile(r'https?://[^"/\s<]*')


def run_gen(pages_text, root):
    pages = Path(root) / "pages.txt"
    pages.write_text(pages_text, encoding="utf-8")
    return subprocess.run(
        [sys.executable, "-B", str(GEN), "--pages", str(pages), "--root", str(root)],
        capture_output=True,
        text=True,
    )


def tree_bytes(root):
    base = Path(root) / OUT
    return {
        str(p.relative_to(base)): p.read_bytes()
        for p in sorted(base.rglob("*"))
        if p.is_file()
    }


def targets(html):
    found = [r.findall(html) for r in (CANONICAL, REFRESH, SCRIPT, LINK)]
    for f in found:
        assert len(f) == 1, f
    return [f[0] for f in found]


class RealInventory(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.lines = (REPO / "pages.txt").read_text(encoding="utf-8").splitlines()
        cls.tmp = tempfile.TemporaryDirectory()
        res = run_gen((REPO / "pages.txt").read_text(encoding="utf-8"), cls.tmp.name)
        assert res.returncode == 0, res.stderr

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_one_page_per_line(self):
        pages = sorted(Path(self.tmp.name, OUT).rglob("index.html"))
        self.assertEqual(len(pages), len(self.lines))
        self.assertGreaterEqual(len(self.lines), 100)
        for path in self.lines:
            self.assertTrue(Path(self.tmp.name, OUT, path, "index.html").is_file(), path)

    def test_root_page_targets_new_exactly(self):
        self.assertIn("", self.lines)
        html = Path(self.tmp.name, OUT, "index.html").read_text(encoding="utf-8")
        self.assertEqual(targets(html), [NEW] * 4)

    def test_every_page_targets_same_new_url(self):
        for path in self.lines:
            html = Path(self.tmp.name, OUT, path, "index.html").read_text(encoding="utf-8")
            self.assertEqual(targets(html), [NEW + path] * 4, path)
            self.assertEqual(set(ANY_URL.findall(html)), {"https://open-experiments.github.io"}, path)
            self.assertNotIn("noindex", html)
            self.assertIn("It was formerly OTel Telco Production Blueprints.", html)

    def test_committed_tree_matches_generator(self):
        self.assertEqual(tree_bytes(REPO), tree_bytes(self.tmp.name))


class Fixtures(unittest.TestCase):
    def test_root_line_is_kept(self):
        with tempfile.TemporaryDirectory() as d:
            res = run_gen("\nrecipes/\n", d)
            self.assertEqual(res.returncode, 0, res.stderr)
            pages = sorted(str(p.relative_to(d)) for p in Path(d, OUT).rglob("index.html"))
            self.assertEqual(pages, [f"{OUT}/index.html", f"{OUT}/recipes/index.html"])

    def test_bad_lines_stop_the_generator(self):
        bad = [
            "../x/\n",
            "A/\n",
            "recipes\n",
            " recipes/\n",
            "recipes/ \n",
            "recipes/\nrecipes/\n",
            "\n\n",
            "/recipes/\n",
            "recipes//\n",
            "re\"cipes/\n",
            "recipes/\r\n",
            "",
        ]
        for text in bad:
            with tempfile.TemporaryDirectory() as d:
                res = run_gen(text, d)
                self.assertNotEqual(res.returncode, 0, repr(text))
                self.assertFalse(Path(d, OUT).exists(), repr(text))

    def test_rerun_wipes_stale_pages(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run_gen("\nold/\n", d).returncode, 0)
            self.assertEqual(run_gen("\nnew/\n", d).returncode, 0)
            self.assertFalse(Path(d, OUT, "old").exists())
            self.assertTrue(Path(d, OUT, "new", "index.html").is_file())

    def test_deterministic(self):
        text = (REPO / "pages.txt").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            self.assertEqual(run_gen(text, a).returncode, 0)
            self.assertEqual(run_gen(text, b).returncode, 0)
            self.assertEqual(tree_bytes(a), tree_bytes(b))


if __name__ == "__main__":
    unittest.main()
