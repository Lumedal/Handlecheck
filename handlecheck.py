#!/usr/bin/env python3
"""
HandleCheck - generate pronounceable usernames and check which ones are free.

Checks YouTube (@handles), Roblox, GitHub and Neocities straight from your own
machine, so there is no CORS or proxy nonsense. Standard library only.

    python handlecheck.py                      # 15 free names on YouTube + Roblox
    python handlecheck.py --count 50 --platforms all
    python handlecheck.py lumedal kovaren      # check specific names
    python handlecheck.py --file my_ideas.txt  # check a list

Run with --help for everything else.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Deque, Dict, List, Optional

__version__ = "1.0.0"

# --------------------------------------------------------------------------
# Name generator
# --------------------------------------------------------------------------

ONSETS = [
    "b", "c", "d", "f", "g", "h", "k", "l", "m", "n", "p", "r", "s", "t", "v", "z",
    "br", "cr", "dr", "fl", "fr", "gr", "kl", "kr", "pl", "pr", "sk", "sl", "sm",
    "sn", "sp", "st", "tr", "vr",
]
MEDIAL_CONSONANTS = list("bcdfgklmnprstvz")
MEDIAL_CLUSTERS = ["st", "nd", "rk", "nt", "lm", "rn", "sk", "tr", "br", "nk", "rt", "lt"]
VOWELS = list("aeiou")
BRAND_ENDINGS = [
    "al", "el", "en", "er", "on", "or", "an", "ar", "is", "in",
    "ex", "ek", "ok", "ed", "id", "un", "us", "ix", "os",
]
CLUNKY = ["dh", "bh", "gh", "kh", "uu", "ii", "aa", "oo", "ee", "vv", "ww", "qq", "xx"]
BLOCKED = [
    "shit", "cum", "ass", "fuk", "fuc", "dik", "dic", "cok", "tit", "gay",
    "fag", "nig", "cnt", "bch", "sex", "pee", "poo", "bum", "fat", "sus",
    "puk", "pus", "hog", "nut", "wank", "slut", "whor", "rape", "nazi", "kys",
    "suck", "dumb", "noob", "lame", "fart", "butt", "crap", "turd", "piss",
    "jizz", "boob", "horny", "meth", "porn", "xxx",
]


def is_natural(name: str, clean_filter: bool) -> bool:
    if re.search(r"(.)\1\1", name):
        return False
    if re.search(r"[bcdfghjklmnpqrstvwxyz]{3}", name):
        return False
    if re.search(r"([a-z]{2})\1", name):  # dudu, nono, lala
        return False
    if any(c in name for c in CLUNKY):
        return False
    if clean_filter and any(bad in name for bad in BLOCKED):
        return False
    return True


def build_name(style: str, prefix: str, suffix: str, rnd: random.Random) -> Optional[str]:
    if style == "brandable":
        target = rnd.choice((6, 7))
    elif style == "short":
        target = rnd.choice((5, 6))
    else:
        target = rnd.randint(6, 8)

    ending = suffix or (rnd.choice(BRAND_ENDINGS) if style == "brandable" else "")
    core_len = max(len(prefix), target - len(ending), 1)

    name = prefix or rnd.choice(ONSETS)
    while len(name) < core_len:
        if name[-1] in VOWELS:
            room = core_len - len(name)
            if room >= 2 and rnd.random() < 0.2:
                name += rnd.choice(MEDIAL_CLUSTERS)
            else:
                name += rnd.choice(MEDIAL_CONSONANTS)
        else:
            name += rnd.choice(VOWELS)

    if ending:
        last_vowel = name[-1] in VOWELS
        end_vowel = ending[0] in VOWELS
        if last_vowel and end_vowel:
            name += rnd.choice(MEDIAL_CONSONANTS)
        elif not last_vowel and not end_vowel:
            name += rnd.choice(VOWELS)
        name += ending
    return name if len(name) <= 20 else None


class GeneratedNames:
    """Thread-safe stream of unique, clean-ish pronounceable names."""

    def __init__(self, style, prefix, suffix, clean_filter, seen, seed=None):
        self.style, self.prefix, self.suffix = style, prefix, suffix
        self.clean_filter = clean_filter
        self.seen = set(seen)
        self.rnd = random.Random(seed)
        self.lock = threading.Lock()

    def next(self) -> Optional[str]:
        with self.lock:
            for _ in range(300):
                cand = build_name(self.style, self.prefix, self.suffix, self.rnd)
                if cand and len(cand) >= 3 and cand not in self.seen and is_natural(cand, self.clean_filter):
                    self.seen.add(cand)
                    return cand
        return None


class ListedNames:
    def __init__(self, names: List[str]):
        self.queue: Deque[str] = deque(names)
        self.lock = threading.Lock()
        self.total = len(names)

    def next(self) -> Optional[str]:
        with self.lock:
            return self.queue.popleft() if self.queue else None


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class NetError(Exception):
    pass


@dataclass
class Response:
    status: int
    body: str
    headers: object
    url: str

    def header(self, key: str, default: str = "") -> str:
        try:
            return self.headers.get(key, default) or default
        except Exception:
            return default


def http_get(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 10.0,
             max_bytes: int = 400_000) -> Response:
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(max_bytes).decode("utf-8", "replace")
            return Response(r.status, body, r.headers, r.geturl())
    except urllib.error.HTTPError as e:
        try:
            body = e.read(max_bytes).decode("utf-8", "replace")
        except Exception:
            body = ""
        return Response(e.code, body, e.headers, url)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
        raise NetError(str(getattr(e, "reason", e))) from e


# --------------------------------------------------------------------------
# Platform checkers
# --------------------------------------------------------------------------

ORDER = ["roblox", "youtube", "neocities", "github"]  # cheap and unlimited first, GitHub last
ALIASES = {"yt": "youtube", "rblx": "roblox", "gh": "github", "neo": "neocities"}

VALID: Dict[str, Callable[[str], bool]] = {
    "youtube": lambda n: bool(re.fullmatch(r"[a-z0-9._-]{3,30}", n)),
    "roblox": lambda n: bool(re.fullmatch(r"[a-z0-9_]{3,20}", n))
    and not n.startswith("_") and not n.endswith("_") and n.count("_") <= 1,
    "github": lambda n: bool(re.fullmatch(r"[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}", n)),
    "neocities": lambda n: bool(re.fullmatch(r"[a-z0-9_-]{1,32}", n)),
}

PROFILE_URL = {
    "youtube": "https://www.youtube.com/@{}",
    "roblox": "https://www.roblox.com/search/users?keyword={}",
    "github": "https://github.com/{}",
    "neocities": "https://neocities.org/site/{}",
}


@dataclass
class Result:
    status: str  # available | taken | invalid | error
    note: str = ""
    retry_after: float = 0.0  # >0 means "rate limited, wait this long"
    fatal: bool = False


def check_roblox(name: str, ctx) -> Result:
    url = ("https://auth.roblox.com/v1/usernames/validate?request.username="
           f"{urllib.parse.quote(name)}&request.birthday=2000-01-01")
    r = http_get(url, timeout=ctx.timeout)
    if r.status == 429:
        return Result("error", "rate limited", retry_after=_retry_after(r, 15))
    if r.status >= 500:
        return Result("error", f"HTTP {r.status}")
    try:
        code = json.loads(r.body)["code"]
    except Exception:
        return Result("error", f"unexpected response (HTTP {r.status})")
    if code == 0:
        return Result("available")
    if code == 1:
        return Result("taken")
    if code in (2, 10):
        return Result("invalid", "blocked by Roblox's filter")
    return Result("invalid", f"rejected by Roblox rules (code {code})")


def check_youtube(name: str, ctx) -> Result:
    r = http_get(
        f"https://www.youtube.com/@{urllib.parse.quote(name)}",
        headers={"Cookie": "SOCS=CAI; CONSENT=YES+1"},
        timeout=ctx.timeout,
    )
    if r.status == 404:
        return Result("available")
    if r.status == 429 or "/sorry/" in r.url or "unusual traffic" in r.body[:5000]:
        return Result("error", "rate limited", retry_after=_retry_after(r, 60))
    if r.status >= 500:
        return Result("error", f"HTTP {r.status}")
    if "consent.youtube.com" in r.url:
        return Result("error", "hit the cookie consent wall")
    body = r.body
    if re.search(r'<link rel="canonical" href="https://www\.youtube\.com/(?:channel/|@)', body, re.I):
        return Result("taken")
    if re.search(r"This page isn(?:'|&#39;|&apos;|\\u0027|’)t available", body, re.I) \
            or re.search(r"<title>\s*404 Not Found", body, re.I):
        return Result("available")
    if re.search(r'"channelId"\s*:|"externalId"\s*:|"browseId"\s*:\s*"UC', body):
        return Result("taken")
    return Result("error", f"could not tell (HTTP {r.status})")


def check_neocities(name: str, ctx) -> Result:
    r = http_get(f"https://neocities.org/site/{urllib.parse.quote(name)}", timeout=ctx.timeout)
    if r.status == 429:
        return Result("error", "rate limited", retry_after=_retry_after(r, 30))
    if r.status == 404 or re.search(r"Site Not Found", r.body):
        return Result("available")
    if r.status == 200 and len(r.body) > 200:
        return Result("taken")
    return Result("error", f"could not tell (HTTP {r.status})")


def check_github(name: str, ctx) -> Result:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if ctx.github_token:
        headers["Authorization"] = f"Bearer {ctx.github_token}"
    r = http_get(f"https://api.github.com/users/{urllib.parse.quote(name)}", headers, ctx.timeout)
    if r.status == 404:
        return Result("available")
    if r.status == 200:
        return Result("taken")
    if r.status == 401:
        return Result("error", "GitHub rejected the token", fatal=True)
    if r.status in (403, 429):
        if r.header("X-RateLimit-Remaining") == "0":
            try:
                wait = max(1.0, int(r.header("X-RateLimit-Reset")) - time.time() + 2)
            except ValueError:
                wait = 60.0
        else:
            wait = _retry_after(r, 60)
        return Result("error", "rate limited", retry_after=wait)
    return Result("error", f"HTTP {r.status}")


def _retry_after(r: Response, default: float) -> float:
    try:
        return max(1.0, float(r.header("Retry-After")))
    except ValueError:
        return default


CHECKERS: Dict[str, Callable] = {
    "roblox": check_roblox,
    "youtube": check_youtube,
    "neocities": check_neocities,
    "github": check_github,
}


# --------------------------------------------------------------------------
# Rate gate: one per platform, shared by every worker
# --------------------------------------------------------------------------

class Gate:
    def __init__(self, interval: float, stop: threading.Event):
        self.interval = interval
        self.stop = stop
        self.next_slot = 0.0
        self.blocked_until = 0.0
        self.lock = threading.Lock()

    def wait(self) -> bool:
        """Block until a request is allowed. Returns False if we were told to stop."""
        while not self.stop.is_set():
            with self.lock:
                now = time.monotonic()
                ready = max(self.next_slot, self.blocked_until)
                if now >= ready:
                    self.next_slot = now + self.interval
                    return True
                nap = min(ready - now, 0.25)
            time.sleep(nap)
        return False

    def block_for(self, seconds: float) -> None:
        with self.lock:
            self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)


# --------------------------------------------------------------------------
# Terminal output
# --------------------------------------------------------------------------

class UI:
    def __init__(self, color: bool, live: bool):
        self.color = color
        self.live = live
        self.lock = threading.RLock()
        self.status = ""
        self._last_draw = 0.0

    def c(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def _clear(self) -> None:
        if self.live and self.status:
            sys.stderr.write("\r\033[K")

    def _draw(self) -> None:
        if self.live and self.status:
            width = shutil.get_terminal_size((100, 20)).columns - 1
            sys.stderr.write("\r\033[K" + self.status[:width])
            sys.stderr.flush()

    def line(self, text: str, err: bool = False) -> None:
        with self.lock:
            self._clear()
            stream = sys.stderr if err else sys.stdout
            stream.write(text + "\n")
            stream.flush()
            self._draw()

    def set_status(self, text: str, force: bool = False) -> None:
        with self.lock:
            self.status = text
            now = time.monotonic()
            if force or now - self._last_draw > 0.1:
                self._last_draw = now
                self._draw()

    def done(self) -> None:
        with self.lock:
            self._clear()
            self.status = ""
            sys.stderr.flush()


# --------------------------------------------------------------------------
# The scanner
# --------------------------------------------------------------------------

class Scanner:
    MAX_ATTEMPTS = 3

    def __init__(self, args, platforms: List[str], source, auto_mode: bool, ui: UI):
        self.args = args
        self.platforms = platforms
        self.source = source
        self.auto_mode = auto_mode
        self.ui = ui
        self.match_all = args.match == "all"
        self.target = args.count
        self.timeout = args.timeout
        self.github_token = args.github_token
        self.stop = threading.Event()
        self.exit_code = 0
        self.gates = {p: Gate(args.delay, self.stop) for p in platforms}
        self.lock = threading.Lock()
        self.checked = self.found = self.taken = self.errors = 0
        self.start = time.monotonic()
        self.found_names: List[str] = []
        self._rl_notice: Dict[str, float] = {}
        self.out_path = Path(args.out) if args.out else None
        self.csv_path = Path(args.csv) if args.csv else None

    # -- request layer -----------------------------------------------------

    def check_once(self, plat: str, name: str) -> Result:
        attempts = 0
        while not self.stop.is_set():
            if not self.gates[plat].wait():
                break
            try:
                res = CHECKERS[plat](name, self)
            except NetError as e:
                res = Result("error", f"network: {e}")
            if self.args.verbose:
                self.ui.line(f"    {plat:<9} {name:<22} {res.status} {res.note}".rstrip(), err=True)
            if res.fatal:
                self.ui.line(self.ui.c("31", f"Stopping: {res.note}"), err=True)
                self.exit_code = 2
                self.stop.set()
                break
            if res.status != "error":
                return res
            if res.retry_after:
                self.gates[plat].block_for(res.retry_after)
                self._announce_rate_limit(plat, res.retry_after)
                continue  # rate limits don't use up an attempt
            attempts += 1
            if attempts >= self.MAX_ATTEMPTS:
                return res
            self.gates[plat].block_for(min(2 ** attempts, 10))
        return Result("error", "stopped")

    def _announce_rate_limit(self, plat: str, wait: float) -> None:
        now = time.monotonic()
        if now - self._rl_notice.get(plat, 0) < 20:
            return
        self._rl_notice[plat] = now
        msg = f"{plat} is rate limiting us, pausing it for about {int(wait)}s"
        if plat == "github" and not self.github_token:
            msg += " (a --github-token raises the limit from 60 to 5000 per hour)"
        self.ui.line(self.ui.c("33", msg), err=True)

    # -- one name ----------------------------------------------------------

    def check_name(self, name: str) -> Optional[Dict[str, Result]]:
        results: Dict[str, Result] = {}
        for p in self.platforms:  # free local format check first
            if not VALID[p](name):
                results[p] = Result("invalid", "format")
        for p in self.platforms:
            if p in results:
                continue
            if self.match_all and any(r.status in ("taken", "invalid") for r in results.values()):
                break  # already can't match, save the requests
            results[p] = self.check_once(p, name)
            if self.stop.is_set():
                return None
        return results

    def worker(self) -> None:
        while not self.stop.is_set():
            if self.auto_mode and self.found >= self.target:
                self.stop.set()
                break
            name = self.source.next()
            if name is None:
                break
            results = self.check_name(name)
            if results is None:
                break
            self.record(name, results)

    def record(self, name: str, results: Dict[str, Result]) -> None:
        statuses = [r.status for r in results.values()]
        if self.match_all:
            is_match = all(results.get(p) and results[p].status == "available" for p in self.platforms)
        else:
            is_match = "available" in statuses
        has_error = "error" in statuses

        with self.lock:
            self.checked += 1
            if is_match:
                if self.auto_mode and self.found >= self.target:
                    return  # another worker got there first
                self.found += 1
                self.found_names.append(name)
            elif has_error and (not self.match_all or not any(s in ("taken", "invalid") for s in statuses)):
                self.errors += 1
            else:
                self.taken += 1
            found_now = self.found

        if is_match:
            self.save(name, results)
            detail = "  ".join(f"{p}={results[p].status}" for p in self.platforms if p in results)
            self.ui.line(f"{self.ui.c('32', '[+]')} {self.ui.c('1', name):<18} {detail}")
            if self.auto_mode and found_now >= self.target:
                self.stop.set()
        self.refresh_status()

    def refresh_status(self, force: bool = False) -> None:
        elapsed = max(time.monotonic() - self.start, 0.1)
        goal = f"/{self.target}" if self.auto_mode else f"/{self.source.total}" if hasattr(self.source, "total") else ""
        shown = self.found if self.auto_mode else self.checked
        label = "found" if self.auto_mode else "checked"
        self.ui.set_status(
            f"{label} {shown}{goal} | checked {self.checked} | taken/invalid {self.taken} "
            f"| errors {self.errors} | {self.checked / elapsed:.1f}/s",
            force,
        )

    # -- saving ------------------------------------------------------------

    def save(self, name: str, results: Dict[str, Result]) -> None:
        with self.lock:
            if self.out_path:
                with self.out_path.open("a", encoding="utf-8") as f:
                    f.write(name + "\n")
            if self.csv_path:
                new_file = not self.csv_path.exists() or self.csv_path.stat().st_size == 0
                with self.csv_path.open("a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if new_file:
                        w.writerow(["username", *ORDER, "found_at"])
                    safe = f"'{name}" if name[0] in "=+-@" else name  # spreadsheet formula guard
                    w.writerow([safe, *[results[p].status if p in results else "" for p in ORDER],
                                datetime.now(timezone.utc).isoformat(timespec="seconds")])

    # -- run ---------------------------------------------------------------

    def run(self) -> int:
        threads = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.args.workers)]
        for t in threads:
            t.start()
        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.2)
                self.refresh_status()
        except KeyboardInterrupt:
            self.stop.set()
            self.ui.line("\nStopping, finishing in-flight requests...", err=True)
            for t in threads:
                t.join(timeout=3)
            self.exit_code = self.exit_code or 130
        self.ui.done()
        return self.exit_code


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_platforms(raw: str) -> List[str]:
    if raw.strip().lower() == "all":
        return list(ORDER)
    chosen = []
    for part in re.split(r"[,\s+]+", raw.lower()):
        if not part:
            continue
        part = ALIASES.get(part, part)
        if part not in CHECKERS:
            raise SystemExit(f"Unknown platform '{part}'. Choose from: {', '.join(ORDER)}, all")
        chosen.append(part)
    if not chosen:
        raise SystemExit("No platforms selected.")
    return [p for p in ORDER if p in chosen]


def clean_token(s: str, extra: str = "") -> str:
    return re.sub(rf"[^a-z0-9{re.escape(extra)}]", "", s.lower())


def read_names(args) -> List[str]:
    raw: List[str] = list(args.names)
    if args.file:
        text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
        raw.extend(re.split(r"[\s,;]+", text))
    names, seen = [], set()
    for item in raw:
        n = clean_token(item.lstrip("@"), "._-")
        if n and n not in seen:
            seen.add(n)
            names.append(n)
    return names


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="handlecheck",
        description="Generate pronounceable usernames and check if they're free on YouTube, Roblox, GitHub and Neocities.",
        epilog="Examples:\n"
               "  python handlecheck.py --count 30 --platforms yt,rblx\n"
               "  python handlecheck.py --prefix lum --suffix al --platforms all --match any\n"
               "  python handlecheck.py --file ideas.txt --platforms youtube\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("names", nargs="*", help="specific names to check (skips the generator)")
    p.add_argument("-f", "--file", help="file with names to check, one per line or comma separated ('-' for stdin)")
    p.add_argument("-n", "--count", type=int, default=15, help="stop after this many available names (default: 15)")
    p.add_argument("-p", "--platforms", default="youtube,roblox",
                   help="comma list of youtube, roblox, github, neocities, or 'all' (default: youtube,roblox)")
    p.add_argument("-m", "--match", choices=("all", "any"), default="all",
                   help="keep a name only if free on ALL platforms, or on ANY of them (default: all)")
    p.add_argument("-s", "--style", choices=("brandable", "short", "classic"), default="brandable",
                   help="generator style (default: brandable)")
    p.add_argument("--prefix", default="", help="generated names start with this")
    p.add_argument("--suffix", default="", help="generated names end with this")
    p.add_argument("--no-clean-filter", action="store_true", help="don't filter out rude/awkward generated names")
    p.add_argument("-w", "--workers", type=int, default=4, help="parallel workers (default: 4)")
    p.add_argument("-d", "--delay", type=float, default=0.3,
                   help="minimum seconds between requests to the same site (default: 0.3)")
    p.add_argument("--timeout", type=float, default=10.0, help="per-request timeout in seconds (default: 10)")
    p.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN"),
                   help="optional GitHub token, also read from $GITHUB_TOKEN (60 -> 5000 requests/hour)")
    p.add_argument("-o", "--out", default="available_handles.txt",
                   help="append available names here (default: available_handles.txt, use '' to disable)")
    p.add_argument("--csv", help="also write a CSV with per-platform results")
    p.add_argument("--seed", type=int, help="seed the generator for repeatable output")
    p.add_argument("-v", "--verbose", action="store_true", help="print every request result")
    p.add_argument("--no-color", action="store_true", help="plain output")
    p.add_argument("--version", action="version", version=f"handlecheck {__version__}")
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.count < 1 or args.workers < 1 or args.delay < 0:
        raise SystemExit("--count and --workers must be at least 1, --delay can't be negative.")
    args.workers = min(args.workers, 32)

    if os.name == "nt":
        os.system("")  # turns on ANSI colors in modern Windows terminals
    use_color = not args.no_color and not os.environ.get("NO_COLOR") and sys.stdout.isatty()
    ui = UI(color=use_color, live=sys.stderr.isatty() and not args.no_color)

    platforms = parse_platforms(args.platforms)

    previously_found = set()
    if args.out and Path(args.out).exists():
        previously_found = {ln.strip() for ln in Path(args.out).read_text(encoding="utf-8").splitlines() if ln.strip()}

    names = read_names(args)
    auto_mode = not names
    if auto_mode:
        source = GeneratedNames(
            args.style, clean_token(args.prefix), clean_token(args.suffix),
            clean_filter=not args.no_clean_filter, seen=previously_found, seed=args.seed,
        )
        what = f"looking for {args.count} free name(s)"
    else:
        source = ListedNames(names)
        what = f"checking {len(names)} name(s)"

    ui.line(f"handlecheck {__version__}: {what} on {', '.join(platforms)} "
            f"(match {args.match}, {args.workers} workers)", err=True)
    if "github" in platforms and not args.github_token:
        ui.line("note: GitHub allows 60 unauthenticated checks per hour; "
                "set --github-token or $GITHUB_TOKEN for more.", err=True)

    scanner = Scanner(args, platforms, source, auto_mode, ui)
    code = scanner.run()

    elapsed = time.monotonic() - scanner.start
    summary = (f"\nDone in {elapsed:.0f}s: {scanner.found} available, {scanner.checked} checked, "
               f"{scanner.errors} with errors.")
    if scanner.found and args.out:
        summary += f" Saved to {args.out}."
    if auto_mode and scanner.found < args.count and code == 0:
        summary += " (The generator ran out of unique names for that pattern.)"
    ui.line(summary, err=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
