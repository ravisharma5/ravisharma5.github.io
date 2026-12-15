"""Crawl the new project site and the old-URL redirects after the cutover.

Checks (any subset with --only):
  new       every pages.txt path on the new site answers 200 directly
  old       every pages.txt path on the old site answers 200, and its canonical
            link and meta refresh both equal the expected new URL for that path
  notfound  an unknown old path answers 404 with the 404.html fallback, which
            names the new site and no other http(s) host
  pdf       the new proposal PDF answers 200 as application/pdf
  github    each old GitHub web URL answers 301 and lands, within 3 hops, on a
            200 page under the expected new URL (every hop is printed)
  git       git ls-remote HEAD of each old git URL equals that of the new one

Prints one line per failure and a final "PASS n" (checks run) or "FAIL n"
(checks failed); exits 1 on any failure. Standard library only.

Usage: python3 -B tools/crawl_cutover.py [options]
"""

import argparse
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

OLD = "https://ravisharma5.github.io/otel-telco-blueprints/"
NEW = "https://open-experiments.github.io/open-telco-harness/"
PDF = "proposal/open-telco-harness-proposal.pdf"
NOTFOUND = "no-such-page/"
CHECKS = ("new", "old", "notfound", "pdf", "github", "git")
GITHUB_URLS = (
    "https://github.com/ravisharma5/otel-telco-blueprints"
    "=https://github.com/open-experiments/open-telco-harness",
    "https://github.com/ravisharma5/otel-telco-blueprints-impl"
    "=https://github.com/open-experiments/open-telco-harness-impl",
)
GIT_PAIRS = (
    "https://github.com/ravisharma5/otel-telco-blueprints.git"
    "=https://github.com/open-experiments/open-telco-harness.git",
    "https://github.com/ravisharma5/otel-telco-blueprints-impl.git"
    "=https://github.com/open-experiments/open-telco-harness-impl.git",
)
REDIRECTS = (301, 302, 303, 307, 308)
MAX_HOPS = 3
BACKOFF = (2, 4)
USER_AGENT = "crawl-cutover/1 (stdlib urllib)"
HOST = re.compile(r"https?://([^/\"'\s<>?#]+)", re.IGNORECASE)
TOOLS = Path(__file__).resolve().parent


@dataclass
class Result:
    check: str
    path: str  # page path, URL or pair label
    url: str
    ok: bool
    detail: str = ""
    found: dict = field(default_factory=dict)


@dataclass
class Response:
    status: int | None
    headers: dict
    body: bytes
    error: str = ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface every redirect as an HTTPError so hops are stepped by hand."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Fetcher:
    """GET without following redirects, retrying on network errors, 429 and 5xx."""

    def __init__(self, attempts: int = 3, timeout: float = 20, sleep=time.sleep):
        self.attempts = max(1, attempts)
        self.timeout = timeout
        self.sleep = sleep
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _once(self, url: str) -> Response:
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                return Response(resp.status, dict(resp.headers.items()), resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                body = exc.read() if exc.fp is not None else b""
                return Response(exc.code, dict(exc.headers.items()) if exc.headers else {}, body)
        except Exception as exc:  # network error or timeout
            return Response(None, {}, b"", f"{type(exc).__name__}: {exc}")

    def get(self, url: str) -> Response:
        resp = Response(None, {}, b"", "not fetched")
        for attempt in range(1, self.attempts + 1):
            resp = self._once(url)
            retry = resp.status is None or resp.status == 429 or resp.status >= 500
            if not retry or attempt == self.attempts:
                break
            self.sleep(BACKOFF[min(attempt, len(BACKOFF)) - 1])
        return resp


def header(resp: Response, name: str) -> str:
    for key, value in resp.headers.items():
        if key.lower() == name.lower():
            return value
    return ""


def label(path: str) -> str:
    return path if path else "(root)"


def status_text(resp: Response) -> str:
    if resp.status is None:
        return resp.error
    if resp.status in REDIRECTS:
        return f"status {resp.status} to {header(resp, 'Location')!r}"
    return f"status {resp.status}"


def read_pages(pages_file: Path) -> list[str]:
    """Every line of pages.txt, keeping the empty root line."""
    return Path(pages_file).read_text(encoding="utf-8").splitlines()


class _HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.canonical: list[str] = []
        self.refresh: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "link" and "canonical" in a.get("rel", "").lower().split():
            self.canonical.append(a.get("href", ""))
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            m = re.match(r"\s*\d+\s*;\s*url\s*=\s*(.*?)\s*$", a.get("content", ""), re.IGNORECASE)
            self.refresh.append(m.group(1).strip("'\"") if m else "")

    handle_startendtag = handle_starttag


def check_new(pages, new_base, fetcher) -> list[Result]:
    out = []
    for path in pages:
        url = new_base + path
        resp = fetcher.get(url)
        ok = resp.status == 200
        out.append(Result("new", path, url, ok, "" if ok else status_text(resp)))
    return out


def check_old(pages, old_base, expect_new, fetcher) -> list[Result]:
    out = []
    for path in pages:
        url = old_base + path
        want = expect_new + path
        resp = fetcher.get(url)
        if resp.status != 200:
            out.append(Result("old", path, url, False, status_text(resp)))
            continue
        parser = _HeadParser()
        parser.feed(resp.body.decode("utf-8", "replace"))
        found = {
            "canonical": parser.canonical[0] if len(parser.canonical) == 1 else parser.canonical,
            "refresh": parser.refresh[0] if len(parser.refresh) == 1 else parser.refresh,
        }
        problems = [
            f"{name} {value!r}, want {want!r}"
            for name, value in found.items()
            if value != want
        ]
        out.append(Result("old", path, url, not problems, "; ".join(problems), found))
    return out


def check_notfound(old_base, expect_new, fetcher) -> Result:
    url = old_base + NOTFOUND
    resp = fetcher.get(url)
    body = resp.body.decode("utf-8", "replace")
    hosts = {h.lower() for h in HOST.findall(body)}
    want_host = urlsplit(expect_new).netloc.lower()
    problems = []
    if resp.status != 404:
        problems.append(status_text(resp) + ", want 404")
    if expect_new not in body:
        problems.append(f"body does not contain {expect_new}")
    if hosts - {want_host}:
        problems.append(f"other hosts in body: {sorted(hosts - {want_host})}")
    return Result("notfound", NOTFOUND, url, not problems, "; ".join(problems),
                  {"status": resp.status, "hosts": sorted(hosts)})


def check_pdf(new_base, fetcher) -> Result:
    url = new_base + PDF
    resp = fetcher.get(url)
    ctype = header(resp, "Content-Type")
    problems = []
    if resp.status != 200:
        problems.append(status_text(resp))
    elif ctype.split(";")[0].strip().lower() != "application/pdf":
        problems.append(f"content-type {ctype!r}, want application/pdf")
    return Result("pdf", PDF, url, not problems, "; ".join(problems), {"content_type": ctype})


def under(url: str, prefix: str) -> bool:
    """True if url is prefix itself or a path below it (not a sibling name)."""
    if not url.startswith(prefix):
        return False
    rest = url[len(prefix):]
    return prefix.endswith("/") or rest == "" or rest[0] in "/?#"


def check_github(start, prefix, fetcher, log) -> Result:
    url, hops, saw_301 = start, [], False
    while True:
        resp = fetcher.get(url)
        if resp.status not in REDIRECTS:
            break
        location = header(resp, "Location")
        if not location:
            return Result("github", start, start, False, f"status {resp.status} without Location", {"hops": hops})
        nxt = urljoin(url, location)
        hops.append((resp.status, url, nxt))
        log(f"  hop {len(hops)}: {resp.status} {url} -> {nxt}")
        saw_301 = saw_301 or resp.status == 301
        if len(hops) > MAX_HOPS:
            return Result("github", start, start, False, f"more than {MAX_HOPS} hops", {"hops": hops})
        url = nxt
    problems = []
    if not saw_301:
        problems.append("no 301 hop")
    if resp.status != 200:
        problems.append(f"final {url} {status_text(resp)}")
    if not under(url, prefix):
        problems.append(f"final {url} not under {prefix}")
    return Result("github", start, start, not problems, "; ".join(problems), {"hops": hops, "final": url})


def ls_remote_head(url: str, attempts: int, sleep=time.sleep) -> tuple[str, str]:
    """(sha, error) of HEAD at a git URL, retrying on command failure."""
    err = ""
    for attempt in range(1, max(1, attempts) + 1):
        try:
            proc = subprocess.run(
                ["git", "ls-remote", url, "HEAD"], capture_output=True, text=True, timeout=60
            )
            if proc.returncode == 0:
                fields = proc.stdout.split()
                return (fields[0], "") if fields else ("", "no HEAD")
            err = proc.stderr.strip() or f"exit {proc.returncode}"
        except (OSError, subprocess.TimeoutExpired) as exc:
            err = f"{type(exc).__name__}: {exc}"
        if attempt < attempts:
            sleep(BACKOFF[min(attempt, len(BACKOFF)) - 1])
    return "", err


def check_git(old, new, attempts) -> Result:
    a, err_a = ls_remote_head(old, attempts)
    b, err_b = ls_remote_head(new, attempts)
    problems = []
    if err_a:
        problems.append(f"{old}: {err_a}")
    if err_b:
        problems.append(f"{new}: {err_b}")
    if not problems and a != b:
        problems.append(f"HEAD {a[:12]} != {b[:12]}")
    return Result("git", f"{old} = {new}", old, not problems, "; ".join(problems), {"old": a, "new": b})


def pairs(values, option) -> list[tuple[str, str]]:
    out = []
    for value in values:
        left, sep, right = value.partition("=")
        if not sep or not left or not right:
            raise SystemExit(f"{option}: expected 'old=new', got {value!r}")
        out.append((left, right))
    return out


def base(value: str) -> str:
    if not value.endswith("/"):
        raise argparse.ArgumentTypeError(f"{value!r} must end with '/'")
    return value


def only(value: str) -> list[str]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    bad = [n for n in names if n not in CHECKS]
    if bad or not names:
        raise argparse.ArgumentTypeError(f"unknown check(s) {bad}; choose from {', '.join(CHECKS)}")
    return names


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pages", type=Path, default=TOOLS.parent / "pages.txt",
                    help="frozen page inventory, one path per line, empty line = root (default: pages.txt)")
    ap.add_argument("--old-base", type=base, default=OLD, help=f"old site base URL for old, notfound (default: {OLD})")
    ap.add_argument("--new-base", type=base, default=NEW, help=f"new site base URL for new, pdf (default: {NEW})")
    ap.add_argument("--expect-new", type=base, default=NEW,
                    help=f"URL prefix that canonical and refresh targets must carry (default: {NEW})")
    ap.add_argument("--only", type=only, default=list(CHECKS),
                    help=f"comma list of checks (default: {','.join(CHECKS)})")
    ap.add_argument("--retries", type=int, default=3,
                    help="attempts per URL or git call, with backoff, on network errors, 429 and 5xx (default: 3)")
    ap.add_argument("--timeout", type=float, default=20, help="seconds per request (default: 20)")
    ap.add_argument("--github-urls", action="append", metavar="START=EXPECTED_PREFIX",
                    help=f"repeatable; default: {' '.join(GITHUB_URLS)}")
    ap.add_argument("--git-pairs", action="append", metavar="OLD=NEW",
                    help=f"repeatable; default: {' '.join(GIT_PAIRS)}")
    args = ap.parse_args(argv)

    github = pairs(args.github_urls or GITHUB_URLS, "--github-urls")
    git = pairs(args.git_pairs or GIT_PAIRS, "--git-pairs")
    fetcher = Fetcher(attempts=args.retries, timeout=args.timeout)
    needs_pages = {"new", "old"} & set(args.only)
    pages = read_pages(args.pages) if needs_pages else []

    results: list[Result] = []
    for check in CHECKS:
        if check not in args.only:
            continue
        if check == "new":
            results += check_new(pages, args.new_base, fetcher)
        elif check == "old":
            results += check_old(pages, args.old_base, args.expect_new, fetcher)
        elif check == "notfound":
            results.append(check_notfound(args.old_base, args.expect_new, fetcher))
        elif check == "pdf":
            results.append(check_pdf(args.new_base, fetcher))
        elif check == "github":
            for start, prefix in github:
                print(f"github {start}")
                results.append(check_github(start, prefix, fetcher, print))
        elif check == "git":
            for old, new in git:
                results.append(check_git(old, new, args.retries))

    failed = [r for r in results if not r.ok]
    for r in failed:
        print(f"FAIL {r.check} {label(r.path)}: {r.detail} [{r.url}]")
    print(f"FAIL {len(failed)}" if failed else f"PASS {len(results)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
