"""Offline tests for crawl_cutover.py (stdlib unittest; run with python3 -B).

Local servers stand in for the old site (the generated redirect tree, with
GitHub Pages style 404s from 404.html), the new site (a temp tree), the GitHub
web redirects (a local 301 chain) and the git redirects (local repos).
"""

import functools
import http.server
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
CRAWL = TOOLS / "crawl_cutover.py"
PAGES = REPO / "pages.txt"
NEW = "https://open-experiments.github.io/open-telco-harness/"
PDF = "proposal/open-telco-harness-proposal.pdf"

sys.path.insert(0, str(TOOLS))
import crawl_cutover  # noqa: E402

PAGE_PATHS = PAGES.read_text(encoding="utf-8").splitlines()


class PagesHandler(http.server.SimpleHTTPRequestHandler):
    """Static handler that behaves like GitHub Pages for missing paths."""

    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, ".pdf": "application/pdf"}
    routes: dict = {}  # path -> (status, location or None)
    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.seen.append(self.path)
        route = self.routes.get(self.path)
        if route is not None:
            status, location = route
            self.send_response(status)
            if location:
                self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_GET()

    def list_directory(self, path):  # Pages never lists directories
        self.send_error(404)
        return None

    def send_error(self, code, message=None, explain=None):
        page = Path(self.directory) / "404.html"
        if code != 404 or not page.is_file():
            return super().send_error(code, message, explain)
        body = page.read_bytes()
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def serve(root, routes=None):
    """Start a server for root on 127.0.0.1 (port 0); return (base, server, seen)."""
    seen = []
    handler = type("H", (PagesHandler,), {"routes": routes or {}, "seen": seen})
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(handler, directory=str(root))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}/", server, seen


def run(*args):
    return subprocess.run(
        [sys.executable, "-B", str(CRAWL), "--retries", "1", *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def copy_old_tree(dest):
    shutil.copy2(REPO / "404.html", dest / "404.html")
    shutil.copytree(REPO / "otel-telco-blueprints", dest / "otel-telco-blueprints")


class OldSiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        copy_old_tree(self.tmp)
        self.base, self.server, self.seen = serve(self.tmp)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.old = self.base + "otel-telco-blueprints/"

    def test_generated_tree_passes(self):
        r = run("--old-base", self.old, "--only", "old,notfound")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"PASS {len(PAGE_PATHS) + 1}", r.stdout)
        self.assertIn("/otel-telco-blueprints/no-such-page/", self.seen)

    def test_root_is_requested_and_canonical_is_exact(self):
        self.assertEqual(PAGE_PATHS[0], "")  # the root line is kept
        results = crawl_cutover.check_old(
            crawl_cutover.read_pages(PAGES), self.old, NEW, crawl_cutover.Fetcher(attempts=1)
        )
        root = [x for x in results if x.path == ""]
        self.assertEqual(len(root), 1)
        self.assertTrue(root[0].ok, root[0].detail)
        self.assertEqual(root[0].url, self.old)
        self.assertEqual(root[0].found["canonical"], NEW)
        self.assertEqual(root[0].found["refresh"], NEW)
        self.assertIn("/otel-telco-blueprints/", self.seen)

    def test_notfound_sees_real_404_page(self):
        result = crawl_cutover.check_notfound(self.old, NEW, crawl_cutover.Fetcher(attempts=1))
        self.assertTrue(result.ok, result.detail)
        self.assertEqual(result.found["status"], 404)

    def test_tampered_canonical_fails_and_names_path(self):
        page = self.tmp / "otel-telco-blueprints/recipes/index.html"
        text = page.read_text(encoding="utf-8")
        page.write_text(
            text.replace(f'canonical" href="{NEW}recipes/"', f'canonical" href="{NEW}catalog/"'),
            encoding="utf-8",
        )
        r = run("--old-base", self.old, "--only", "old,notfound")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("old recipes/", r.stdout)
        self.assertIn("canonical", r.stdout)
        self.assertIn("FAIL 1", r.stdout)

    def test_missing_root_fails_and_names_root(self):
        (self.tmp / "otel-telco-blueprints/index.html").unlink()
        r = run("--old-base", self.old, "--only", "old")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("old (root)", r.stdout)

    def test_plain_404_page_fails_notfound(self):
        (self.tmp / "404.html").write_text("<p>Not found, see https://evil.example/</p>", encoding="utf-8")
        r = run("--old-base", self.old, "--only", "notfound")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("notfound", r.stdout)


class NewSiteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        site = self.tmp / "open-telco-harness"
        for path in PAGE_PATHS:
            (site / path).mkdir(parents=True, exist_ok=True)
            (site / path / "index.html").write_text(f"<p>{path}</p>", encoding="utf-8")
        (site / PDF).write_bytes(b"%PDF-1.4\n%%EOF\n")
        self.site = site
        self.base, self.server, _ = serve(self.tmp)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.new = self.base + "open-telco-harness/"

    def test_new_and_pdf_pass(self):
        r = run("--new-base", self.new, "--only", "new,pdf")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"PASS {len(PAGE_PATHS) + 1}", r.stdout)

    def test_missing_page_fails_and_names_path(self):
        (self.site / "ideas/index.html").unlink()
        r = run("--new-base", self.new, "--only", "new,pdf")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("new ideas/", r.stdout)

    def test_missing_pdf_fails(self):
        (self.site / PDF).unlink()
        r = run("--new-base", self.new, "--only", "pdf")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("pdf", r.stdout)

    def test_pdf_with_wrong_type_fails(self):
        (self.site / PDF).unlink()
        (self.site / PDF).mkdir()
        (self.site / PDF / "index.html").write_text("<p>not a pdf</p>", encoding="utf-8")
        r = run("--new-base", self.new + "", "--only", "pdf")
        self.assertEqual(r.returncode, 1, r.stdout)


class GithubRedirectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        (self.tmp / "gh/final").mkdir(parents=True)
        (self.tmp / "gh/final/index.html").write_text("<p>moved repo</p>", encoding="utf-8")
        (self.tmp / "gh/final-impl").mkdir(parents=True)
        (self.tmp / "gh/final-impl/index.html").write_text("<p>impl</p>", encoding="utf-8")
        (self.tmp / "other").mkdir()
        (self.tmp / "other/index.html").write_text("<p>elsewhere</p>", encoding="utf-8")
        routes = {
            "/gh/start": (301, "/gh/mid"),
            "/gh/mid": (301, "/gh/final/"),
            "/gh/temp": (302, "/gh/final/"),
            "/gh/sibling": (301, "/gh/final-impl/"),
            "/gh/l1": (301, "/gh/l2"),
            "/gh/l2": (301, "/gh/l3"),
            "/gh/l3": (301, "/gh/l4"),
            "/gh/l4": (301, "/gh/final/"),
            "/gh/off": (301, "/other/"),
        }
        self.base, self.server, _ = serve(self.tmp, routes)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.final = self.base + "gh/final"

    def test_two_hop_chain_passes_and_records_hops(self):
        r = run("--github-urls", f"{self.base}gh/start={self.final}", "--only", "github")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"301 {self.base}gh/start -> {self.base}gh/mid", r.stdout)
        self.assertIn(f"301 {self.base}gh/mid -> {self.base}gh/final/", r.stdout)
        self.assertIn("PASS 1", r.stdout)

    def test_more_than_three_hops_fails(self):
        r = run("--github-urls", f"{self.base}gh/l1={self.final}", "--only", "github")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("hops", r.stdout)

    def test_final_outside_prefix_fails(self):
        r = run("--github-urls", f"{self.base}gh/off={self.final}", "--only", "github")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_sibling_name_is_not_a_prefix_match(self):
        # .../final-impl must not satisfy the expected prefix .../final
        r = run("--github-urls", f"{self.base}gh/sibling={self.final}", "--only", "github")
        self.assertEqual(r.returncode, 1, r.stdout)

    def test_no_301_fails(self):
        r = run("--github-urls", f"{self.base}gh/temp={self.final}", "--only", "github")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("301", r.stdout)


class GitRedirectTests(unittest.TestCase):
    def git(self, *args, cwd=None):
        env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
             "-c", "commit.gpgsign=false", "-c", "init.defaultBranch=main", *args],
            cwd=cwd, check=True, capture_output=True, env=env,
        )

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.a, self.b, self.c = (self.tmp / n for n in "abc")
        self.git("init", "-q", str(self.a))
        self.git("commit", "-q", "--allow-empty", "-m", "one", cwd=self.a)
        self.git("clone", "-q", str(self.a), str(self.b))
        self.git("init", "-q", str(self.c))
        self.git("commit", "-q", "--allow-empty", "-m", "other", cwd=self.c)

    def test_same_head_passes(self):
        r = run("--git-pairs", f"file://{self.a}=file://{self.b}", "--only", "git")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_different_head_fails(self):
        r = run("--git-pairs", f"file://{self.a}=file://{self.b}",
                "--git-pairs", f"file://{self.a}=file://{self.c}", "--only", "git")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(f"file://{self.c}", r.stdout)
        self.assertIn("FAIL 1", r.stdout)


class CliTests(unittest.TestCase):
    def test_help_lists_options(self):
        r = subprocess.run([sys.executable, "-B", str(CRAWL), "--help"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        for opt in ("--pages", "--old-base", "--new-base", "--expect-new", "--only",
                    "--retries", "--github-urls", "--git-pairs"):
            self.assertIn(opt, r.stdout)

    def test_unknown_check_is_rejected(self):
        r = run("--only", "old,bogus")
        self.assertNotEqual(r.returncode, 0)

    def test_read_pages_keeps_root(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "pages.txt"
            p.write_text("\nrecipes/\n", encoding="utf-8")
            self.assertEqual(crawl_cutover.read_pages(p), ["", "recipes/"])

    def test_stdlib_only(self):
        import ast
        tree = ast.parse(CRAWL.read_text(encoding="utf-8"))
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                mods.add(node.module.split(".")[0])
        self.assertTrue(mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names))


if __name__ == "__main__":
    unittest.main()
