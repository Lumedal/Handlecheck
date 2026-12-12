#!/usr/bin/env python3
"""
HandleCheck - generate pronounceable usernames and check which ones are free.

Checks YouTube (@handles), Roblox, GitHub and Neocities straight from your own
machine, so there is no CORS or proxy nonsense. Standard library only.

    python handlecheck.py                 # opens the app window
    python handlecheck.py --wizard        # step-by-step questions in the terminal
    python handlecheck.py --cli -n 30     # plain command line (see --help)
    python handlecheck.py --test          # check that each site is reachable
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import queue
import random
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Deque, Dict, List, Optional

__version__ = "2.0.0"

APP_DIR = Path(__file__).resolve().parent
SETTINGS_PATH = Path.home() / ".handlecheck.json"
DEFAULT_OUT = str(APP_DIR / "available_handles.txt")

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
STYLES = ("brandable", "short", "classic")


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
        self.total = 0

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


def clean_token(s: str, extra: str = "") -> str:
    return re.sub(rf"[^a-z0-9{re.escape(extra)}]", "", s.lower())


def parse_names(text: str) -> List[str]:
    names, seen = [], set()
    for item in re.split(r"[\s,;]+", text):
        n = clean_token(item.lstrip("@"), "._-")
        if n and n not in seen:
            seen.add(n)
            names.append(n)
    return names


def load_seen(path: str) -> set:
    try:
        p = Path(path)
        if path and p.exists():
            return {ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()}
    except OSError:
        pass
    return set()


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
LABELS = {"youtube": "YouTube", "roblox": "Roblox", "github": "GitHub", "neocities": "Neocities"}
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


def _retry_after(r: Response, default: float) -> float:
    try:
        return max(1.0, float(r.header("Retry-After")))
    except ValueError:
        return default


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


CHECKERS: Dict[str, Callable] = {
    "roblox": check_roblox,
    "youtube": check_youtube,
    "neocities": check_neocities,
    "github": check_github,
}

KNOWN_TAKEN = {"roblox": "roblox", "youtube": "youtube", "github": "github", "neocities": "neocities"}
PROBABLY_FREE = "zqxjvkwpm7h2"


def run_diagnostics(platforms: List[str], timeout: float = 10.0, token: Optional[str] = None) -> List[dict]:
    """Ask each site about one name that must exist and one that almost certainly doesn't."""
    ctx = SimpleNamespace(timeout=timeout, github_token=token)
    rows = []
    for p in platforms:
        row = {"platform": p, "ok": False, "note": ""}
        try:
            taken = CHECKERS[p](KNOWN_TAKEN[p], ctx)
            free = CHECKERS[p](PROBABLY_FREE, ctx)
            if taken.status == "error" or free.status == "error":
                bad = taken if taken.status == "error" else free
                row["note"] = f"couldn't get a clear answer: {bad.note}"
            elif taken.status == "taken" and free.status == "available":
                row["ok"], row["note"] = True, "working"
            else:
                row["note"] = f"unexpected answers (known name: {taken.status}, random name: {free.status})"
        except NetError as e:
            row["note"] = f"can't reach the site: {e}"
        rows.append(row)
    return rows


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
# The scanner (UI-agnostic: talks to the outside world through Events)
# --------------------------------------------------------------------------

@dataclass
class Config:
    platforms: List[str]
    match: str = "all"
    count: int = 15
    workers: int = 4
    delay: float = 0.3
    timeout: float = 10.0
    github_token: Optional[str] = None
    out: str = ""
    csv: str = ""
    verbose: bool = False


class Events:
    """Override these to get notified. Called from worker threads."""

    def log(self, text: str, level: str = "info") -> None:  # info | warn | error | verbose
        pass

    def found(self, name: str, results: Dict[str, Result]) -> None:
        pass


class Scanner:
    MAX_ATTEMPTS = 3

    def __init__(self, cfg: Config, source, auto_mode: bool, events: Events):
        self.cfg = cfg
        self.platforms = [p for p in ORDER if p in cfg.platforms]
        self.source = source
        self.auto_mode = auto_mode
        self.events = events
        self.match_all = cfg.match == "all"
        self.target = cfg.count
        self.timeout = cfg.timeout
        self.github_token = cfg.github_token
        self.stop = threading.Event()
        self.paused = threading.Event()
        self.exit_code = 0
        self.gates = {p: Gate(cfg.delay, self.stop) for p in self.platforms}
        self.lock = threading.Lock()
        self.checked = self.found = self.taken = self.errors = 0
        self.start_time = time.monotonic()
        self.threads: List[threading.Thread] = []
        self._rl_notice: Dict[str, float] = {}
        self._save_warned = False
        self.out_path = Path(cfg.out) if cfg.out else None
        self.csv_path = Path(cfg.csv) if cfg.csv else None

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> None:
        self.start_time = time.monotonic()
        self.threads = [threading.Thread(target=self.worker, daemon=True) for _ in range(self.cfg.workers)]
        for t in self.threads:
            t.start()

    def is_running(self) -> bool:
        return any(t.is_alive() for t in self.threads)

    def rate(self) -> float:
        return self.checked / max(time.monotonic() - self.start_time, 0.1)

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
            if self.cfg.verbose:
                self.events.log(f"{plat:<9} {name:<22} {res.status} {res.note}".rstrip(), "verbose")
            if res.fatal:
                self.events.log(f"Stopping: {res.note}", "error")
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
        msg = f"{LABELS[plat]} is rate limiting us, pausing it for about {int(wait)}s"
        if plat == "github" and not self.github_token:
            msg += " (add a GitHub token to raise the limit from 60 to 5000 per hour)"
        self.events.log(msg, "warn")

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
            while self.paused.is_set() and not self.stop.is_set():
                time.sleep(0.2)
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
            elif has_error and (not self.match_all or not any(s in ("taken", "invalid") for s in statuses)):
                self.errors += 1
            else:
                self.taken += 1
            found_now = self.found

        if is_match:
            self.save(name, results)
            self.events.found(name, results)
            if self.auto_mode and found_now >= self.target:
                self.stop.set()

    def save(self, name: str, results: Dict[str, Result]) -> None:
        with self.lock:
            try:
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
            except OSError as e:
                if not self._save_warned:
                    self._save_warned = True
                    self.events.log(f"Couldn't write to the output file: {e}", "error")


# --------------------------------------------------------------------------
# Command line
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

    def set_status(self, text: str) -> None:
        with self.lock:
            self.status = text
            now = time.monotonic()
            if now - self._last_draw > 0.1:
                self._last_draw = now
                self._draw()

    def done(self) -> None:
        with self.lock:
            self._clear()
            self.status = ""
            sys.stderr.flush()


class CliEvents(Events):
    def __init__(self, ui: UI):
        self.ui = ui

    def log(self, text: str, level: str = "info") -> None:
        code = {"warn": "33", "error": "31", "verbose": "2"}.get(level)
        self.ui.line(self.ui.c(code, text) if code else text, err=True)

    def found(self, name: str, results: Dict[str, Result]) -> None:
        detail = "  ".join(f"{p}={results[p].status}" for p in ORDER if p in results)
        self.ui.line(f"{self.ui.c('32', '[+]')} {self.ui.c('1', name):<18} {detail}")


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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="handlecheck",
        description="Generate pronounceable usernames and check if they're free on YouTube, Roblox, GitHub and Neocities. "
                    "Run with no arguments to open the app window.",
        epilog="Examples:\n"
               "  python handlecheck.py                       open the app\n"
               "  python handlecheck.py --wizard              answer a few questions\n"
               "  python handlecheck.py --cli -n 30 -p yt,rblx\n"
               "  python handlecheck.py --prefix lum --suffix al -p all --match any\n"
               "  python handlecheck.py --file ideas.txt -p youtube\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("names", nargs="*", help="specific names to check (skips the generator)")
    mode = p.add_argument_group("how to run")
    mode.add_argument("--gui", action="store_true", help="open the app window (default with no arguments)")
    mode.add_argument("--wizard", action="store_true", help="answer a few questions in the terminal")
    mode.add_argument("--cli", action="store_true", help="run straight from the command line with the defaults/options")
    mode.add_argument("--test", action="store_true", help="check that each selected site is reachable and answering sensibly")
    p.add_argument("-f", "--file", help="file with names to check, one per line or comma separated ('-' for stdin)")
    p.add_argument("-n", "--count", type=int, default=15, help="stop after this many available names (default: 15)")
    p.add_argument("-p", "--platforms", default="youtube,roblox",
                   help="comma list of youtube, roblox, github, neocities, or 'all' (default: youtube,roblox)")
    p.add_argument("-m", "--match", choices=("all", "any"), default="all",
                   help="keep a name only if free on ALL platforms, or on ANY of them (default: all)")
    p.add_argument("-s", "--style", choices=STYLES, default="brandable", help="generator style (default: brandable)")
    p.add_argument("--prefix", default="", help="generated names start with this")
    p.add_argument("--suffix", default="", help="generated names end with this")
    p.add_argument("--no-clean-filter", action="store_true", help="don't filter out rude/awkward generated names")
    p.add_argument("-w", "--workers", type=int, default=4, help="parallel workers (default: 4)")
    p.add_argument("-d", "--delay", type=float, default=0.3,
                   help="minimum seconds between requests to the same site (default: 0.3)")
    p.add_argument("--timeout", type=float, default=10.0, help="per-request timeout in seconds (default: 10)")
    p.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN"),
                   help="optional GitHub token, also read from $GITHUB_TOKEN (60 -> 5000 requests/hour)")
    p.add_argument("-o", "--out", default=DEFAULT_OUT,
                   help="append available names here (default: available_handles.txt next to the script, '' to disable)")
    p.add_argument("--csv", help="also write a CSV with per-platform results")
    p.add_argument("--seed", type=int, help="seed the generator for repeatable output")
    p.add_argument("-v", "--verbose", action="store_true", help="print every request result")
    p.add_argument("--no-color", action="store_true", help="plain output")
    p.add_argument("--version", action="version", version=f"handlecheck {__version__}")
    return p


def make_ui(args) -> UI:
    if os.name == "nt":
        os.system("")  # turns on ANSI colors in modern Windows terminals
    use_color = not args.no_color and not os.environ.get("NO_COLOR") and sys.stdout.isatty()
    return UI(color=use_color, live=sys.stderr.isatty() and not args.no_color)


def status_line(s: Scanner) -> str:
    if s.auto_mode:
        head = f"found {s.found}/{s.target}"
    else:
        head = f"checked {s.checked}/{s.source.total}"
    return (f"{head} | checked {s.checked} | taken/invalid {s.taken} | errors {s.errors} | {s.rate():.1f}/s")


def run_test(args) -> int:
    ui = make_ui(args)
    platforms = parse_platforms(args.platforms) if args.platforms != "youtube,roblox" else list(ORDER)
    ui.line("Checking each site with one name that exists and one that shouldn't...", err=True)
    bad = 0
    for row in run_diagnostics(platforms, args.timeout, args.github_token):
        mark = ui.c("32", "OK  ") if row["ok"] else ui.c("31", "FAIL")
        ui.line(f"  {mark} {LABELS[row['platform']]:<10} {row['note']}")
        bad += 0 if row["ok"] else 1
    return 1 if bad else 0


def run_cli(args) -> int:
    if args.count < 1 or args.workers < 1 or args.delay < 0:
        raise SystemExit("--count and --workers must be at least 1, --delay can't be negative.")
    args.workers = min(args.workers, 32)
    ui = make_ui(args)
    platforms = parse_platforms(args.platforms)

    raw = list(args.names)
    if args.file:
        raw.append(sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8"))
    names = parse_names(" ".join(raw))
    auto_mode = not names
    if auto_mode:
        source = GeneratedNames(
            args.style, clean_token(args.prefix), clean_token(args.suffix),
            clean_filter=not args.no_clean_filter, seen=load_seen(args.out), seed=args.seed,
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

    cfg = Config(platforms=platforms, match=args.match, count=args.count, workers=args.workers,
                 delay=args.delay, timeout=args.timeout, github_token=args.github_token,
                 out=args.out or "", csv=args.csv or "", verbose=args.verbose)
    scanner = Scanner(cfg, source, auto_mode, CliEvents(ui))
    scanner.start()
    try:
        while scanner.is_running():
            time.sleep(0.2)
            ui.set_status(status_line(scanner))
    except KeyboardInterrupt:
        scanner.stop.set()
        ui.line("\nStopping, finishing in-flight requests...", err=True)
        for t in scanner.threads:
            t.join(timeout=3)
        scanner.exit_code = scanner.exit_code or 130
    ui.done()

    elapsed = time.monotonic() - scanner.start_time
    summary = (f"\nDone in {elapsed:.0f}s: {scanner.found} available, {scanner.checked} checked, "
               f"{scanner.errors} with errors.")
    if scanner.found and args.out:
        summary += f" Saved to {args.out}."
    if auto_mode and scanner.found < args.count and scanner.exit_code == 0:
        summary += " (The generator ran out of unique names for that pattern.)"
    ui.line(summary, err=True)
    return scanner.exit_code


# --------------------------------------------------------------------------
# Terminal wizard
# --------------------------------------------------------------------------

def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default != "" else ""
    try:
        ans = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        raise SystemExit(1)
    return ans or default


def _ask_int(prompt: str, default: int, lo: int, hi: int) -> int:
    while True:
        raw = _ask(prompt, str(default))
        try:
            val = int(raw)
            if lo <= val <= hi:
                return val
        except ValueError:
            pass
        print(f"  Please enter a number between {lo} and {hi}.")


def _ask_choice(prompt: str, options: List[str], default_idx: int = 0) -> str:
    print(prompt)
    for i, o in enumerate(options, 1):
        print(f"  {i}) {o}")
    while True:
        raw = _ask("Choose", str(default_idx + 1))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        print("  Pick one of the numbers above.")


def run_wizard(parser: argparse.ArgumentParser) -> int:
    args = parser.parse_args([])
    print(f"\nHandleCheck {__version__}  (press Enter to accept the value in brackets)\n")

    kind = _ask_choice("What do you want to do?", ["Generate new names and find free ones", "Check names I already have"])
    if kind.startswith("Check"):
        raw = _ask("Type your names separated by commas, or a path to a text file")
        p = Path(raw.strip('"'))
        text = p.read_text(encoding="utf-8") if raw and p.is_file() else raw
        args.names = parse_names(text)
        if not args.names:
            print("No names to check.")
            return 1
    else:
        args.style = _ask_choice("Name style?", ["brandable (6-7 letters, ends like a product name)",
                                                  "short (5-6 letters)", "classic (6-8 letters)"]).split()[0]
        args.prefix = _ask("Names should start with (blank for anything)", "")
        args.suffix = _ask("Names should end with (blank for anything)", "")
        args.count = _ask_int("How many free names do you want?", 15, 1, 1000)

    print("\nWhich sites should they be free on?")
    for i, p in enumerate(ORDER, 1):
        print(f"  {i}) {LABELS[p]}")
    raw = _ask("Numbers separated by commas, or 'all'", "1,2")
    if raw.lower() == "all":
        args.platforms = "all"
    else:
        picks = [ORDER[int(x) - 1] for x in re.split(r"[,\s]+", raw) if x.isdigit() and 1 <= int(x) <= len(ORDER)]
        args.platforms = ",".join(picks) or "roblox,youtube"
    if len(parse_platforms(args.platforms)) > 1:
        args.match = "all" if _ask_choice("Free on every site you picked, or at least one?",
                                          ["Every site", "At least one"]).startswith("Every") else "any"
    if "github" in args.platforms or args.platforms == "all":
        tok = _ask("GitHub token (optional, raises the limit from 60 to 5000/hour)", args.github_token or "")
        args.github_token = tok or None

    speed = _ask_choice("How fast?", ["Gentle (2 workers, slower, fewest errors)",
                                      "Normal (4 workers)", "Fast (8 workers, may get rate limited)"], 1)
    args.workers = 2 if speed.startswith("Gentle") else 8 if speed.startswith("Fast") else 4
    args.delay = 0.6 if args.workers == 2 else 0.2 if args.workers == 8 else 0.3
    args.out = _ask("Save free names to", args.out)
    print()
    return run_cli(args)


# --------------------------------------------------------------------------
# Desktop app (tkinter, ships with Python on Windows and macOS)
# --------------------------------------------------------------------------

def launch_gui() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError:
        print("tkinter isn't available in this Python, falling back to the terminal wizard.\n"
              "(On Debian/Ubuntu: sudo apt install python3-tk)")
        return run_wizard(build_parser())

    BG, SURFACE, CARD, BORDER = "#0d1117", "#12161c", "#1b2129", "#262e38"
    FG, MUTED = "#e6edf3", "#8b949e"
    GREEN, GREEN_D, AMBER, RED = "#10b981", "#059669", "#f59e0b", "#ef4444"
    STATUS_TEXT = {"available": "free", "taken": "taken", "invalid": "n/a", "error": "error"}

    class GuiEvents(Events):
        def __init__(self, q: "queue.Queue"):
            self.q = q

        def log(self, text, level="info"):
            self.q.put(("log", text, level))

        def found(self, name, results):
            self.q.put(("found", name, results))

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title(f"HandleCheck {__version__}")
            self.geometry("1220x800")
            self.minsize(1040, 660)
            self.q: "queue.Queue" = queue.Queue()
            self.scanner: Optional[Scanner] = None
            self.running = False
            self.results: Dict[str, Dict[str, Result]] = {}
            self.order: List[str] = []
            self.favs: set = set()
            self.sort_col: Optional[str] = None
            self.sort_rev = False
            self.last_warn = ""

            self._make_vars()
            self._load_settings()
            self._style()
            self._build()
            self._update_mode_state()
            self._refresh_tree()
            self.protocol("WM_DELETE_WINDOW", self._on_close)
            self.after(150, self._poll)

        # ---------------- setup ----------------

        def _make_vars(self):
            self.v_mode = tk.StringVar(value="generate")
            self.v_plat = {p: tk.BooleanVar(value=p in ("youtube", "roblox")) for p in ORDER}
            self.v_match = tk.StringVar(value="all")
            self.v_style = tk.StringVar(value="brandable")
            self.v_prefix = tk.StringVar()
            self.v_suffix = tk.StringVar()
            self.v_count = tk.IntVar(value=15)
            self.v_clean = tk.BooleanVar(value=True)
            self.v_workers = tk.DoubleVar(value=4)
            self.v_delay = tk.DoubleVar(value=0.3)
            self.v_timeout = tk.IntVar(value=10)
            self.v_token = tk.StringVar(value=os.environ.get("GITHUB_TOKEN", ""))
            self.v_out = tk.StringVar(value=DEFAULT_OUT)
            self.v_csv = tk.BooleanVar(value=False)
            self.v_filter = tk.StringVar()
            self.v_favonly = tk.BooleanVar(value=False)
            self.lbl_workers = tk.StringVar()
            self.lbl_delay = tk.StringVar()
            self.stat = {k: tk.StringVar(value="0") for k in ("found", "checked", "taken", "errors", "rate")}
            self.v_status = tk.StringVar(value="Ready. Pick your options and press Start.")
            self.v_filter.trace_add("write", lambda *_: self._refresh_tree())

        def _settings_keys(self) -> dict:
            return {
                "mode": self.v_mode.get(), "match": self.v_match.get(), "style": self.v_style.get(),
                "prefix": self.v_prefix.get(), "suffix": self.v_suffix.get(), "clean": self.v_clean.get(),
                "count": self._int(self.v_count, 15), "workers": round(self.v_workers.get()),
                "delay": round(self.v_delay.get(), 2), "timeout": self._int(self.v_timeout, 10),
                "out": self.v_out.get(), "csv": self.v_csv.get(),
                "plats": {p: self.v_plat[p].get() for p in ORDER}, "favs": sorted(self.favs),
            }

        def _load_settings(self):
            try:
                s = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                s = {}
            if not isinstance(s, dict):
                return
            try:
                if s.get("mode") in ("generate", "list"):
                    self.v_mode.set(s["mode"])
                if s.get("match") in ("all", "any"):
                    self.v_match.set(s["match"])
                if s.get("style") in STYLES:
                    self.v_style.set(s["style"])
                self.v_prefix.set(str(s.get("prefix", "")))
                self.v_suffix.set(str(s.get("suffix", "")))
                self.v_clean.set(bool(s.get("clean", True)))
                self.v_count.set(max(1, min(1000, int(s.get("count", 15)))))
                self.v_workers.set(max(1, min(16, int(s.get("workers", 4)))))
                self.v_delay.set(max(0.0, min(2.0, float(s.get("delay", 0.3)))))
                self.v_timeout.set(max(3, min(60, int(s.get("timeout", 10)))))
                self.v_out.set(str(s.get("out", DEFAULT_OUT)))
                self.v_csv.set(bool(s.get("csv", False)))
                for p, v in (s.get("plats") or {}).items():
                    if p in self.v_plat:
                        self.v_plat[p].set(bool(v))
                self.favs = {f for f in s.get("favs", []) if isinstance(f, str)}
            except (TypeError, ValueError):
                pass

        def _save_settings(self):
            try:
                SETTINGS_PATH.write_text(json.dumps(self._settings_keys(), indent=2), encoding="utf-8")
            except OSError:
                pass  # token is never written

        @staticmethod
        def _int(var, default):
            try:
                return int(var.get())
            except (tk.TclError, ValueError):
                return default

        def _style(self):
            self.configure(bg=BG)
            st = ttk.Style(self)
            st.theme_use("clam")
            st.configure(".", background=BG, foreground=FG, fieldbackground=SURFACE, bordercolor=BORDER,
                         lightcolor=BORDER, darkcolor=BORDER, troughcolor=SURFACE, focuscolor=BG,
                         font=("Segoe UI", 10))
            st.configure("TFrame", background=BG)
            st.configure("TLabel", background=BG, foreground=FG)
            st.configure("Muted.TLabel", foreground=MUTED)
            st.configure("Big.TLabel", font=("Consolas", 15, "bold"))
            st.configure("TLabelframe", background=BG, bordercolor=BORDER)
            st.configure("TLabelframe.Label", background=BG, foreground=MUTED, font=("Segoe UI", 9, "bold"))
            st.configure("TButton", background=CARD, foreground=FG, padding=(10, 5), borderwidth=1)
            st.map("TButton", background=[("active", BORDER), ("disabled", SURFACE)],
                   foreground=[("disabled", MUTED)])
            st.configure("Accent.TButton", background=GREEN_D, foreground="white", font=("Segoe UI", 10, "bold"))
            st.map("Accent.TButton", background=[("active", GREEN), ("disabled", SURFACE)],
                   foreground=[("disabled", MUTED)])
            st.configure("Danger.TButton", foreground=RED)
            for w in ("TCheckbutton", "TRadiobutton"):
                st.configure(w, background=BG, foreground=FG)
                st.map(w, background=[("active", BG)], indicatorcolor=[("selected", GREEN), ("!selected", SURFACE)],
                       foreground=[("disabled", MUTED)])
            st.configure("TEntry", fieldbackground=SURFACE, foreground=FG, insertcolor=FG, padding=4)
            st.map("TEntry", fieldbackground=[("disabled", BG)], foreground=[("disabled", MUTED)])
            st.configure("TCombobox", fieldbackground=SURFACE, background=CARD, foreground=FG, arrowcolor=FG,
                         padding=4)
            st.map("TCombobox", fieldbackground=[("readonly", SURFACE), ("disabled", BG)],
                   foreground=[("disabled", MUTED)])
            st.configure("TSpinbox", fieldbackground=SURFACE, foreground=FG, arrowcolor=FG, insertcolor=FG, padding=4)
            st.configure("TNotebook", background=BG, borderwidth=0)
            st.configure("TNotebook.Tab", background=CARD, foreground=MUTED, padding=(14, 6))
            st.map("TNotebook.Tab", background=[("selected", SURFACE)], foreground=[("selected", FG)])
            st.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=FG, rowheight=26,
                         borderwidth=0)
            st.configure("Treeview.Heading", background=CARD, foreground=FG, relief="flat", padding=5)
            st.map("Treeview", background=[("selected", "#1f6f54")], foreground=[("selected", "white")])
            st.map("Treeview.Heading", background=[("active", BORDER)])
            st.configure("Horizontal.TProgressbar", troughcolor=SURFACE, background=GREEN, bordercolor=BORDER)
            st.configure("Horizontal.TScale", background=BG, troughcolor=SURFACE)
            st.configure("TScrollbar", background=CARD, troughcolor=SURFACE, arrowcolor=FG, bordercolor=BORDER)
            self.option_add("*TCombobox*Listbox.background", SURFACE)
            self.option_add("*TCombobox*Listbox.foreground", FG)
            self.option_add("*TCombobox*Listbox.selectBackground", GREEN_D)
            self.option_add("*Menu.background", CARD)
            self.option_add("*Menu.foreground", FG)
            self.option_add("*Menu.activeBackground", GREEN_D)

        # ---------------- layout ----------------

        def _build(self):
            self.columnconfigure(1, weight=1)
            self.rowconfigure(0, weight=1)

            left = ttk.Frame(self, padding=(12, 12, 6, 12))
            left.grid(row=0, column=0, sticky="ns")
            right = ttk.Frame(self, padding=(6, 12, 12, 12))
            right.grid(row=0, column=1, sticky="nsew")
            right.columnconfigure(0, weight=1)
            right.rowconfigure(2, weight=1)

            # ----- left: tabs + buttons
            ttk.Label(left, text="HandleCheck", font=("Segoe UI", 16, "bold")).pack(anchor="w")
            ttk.Label(left, text="Find usernames that are actually free.", style="Muted.TLabel").pack(anchor="w", pady=(0, 8))
            nb = ttk.Notebook(left)
            nb.pack(fill="both", expand=True)
            tab1 = ttk.Frame(nb, padding=10)
            tab2 = ttk.Frame(nb, padding=10)
            nb.add(tab1, text="Names & sites")
            nb.add(tab2, text="Speed & output")
            self._build_tab_names(tab1)
            self._build_tab_speed(tab2)

            btns = ttk.Frame(left)
            btns.pack(fill="x", pady=(10, 0))
            btns.columnconfigure((0, 1), weight=1)
            self.btn_start = ttk.Button(btns, text="Start", style="Accent.TButton", command=self._on_start)
            self.btn_start.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
            self.btn_pause = ttk.Button(btns, text="Pause", command=self._on_pause, state="disabled")
            self.btn_pause.grid(row=1, column=0, sticky="ew", padx=(0, 3))
            self.btn_stop = ttk.Button(btns, text="Stop", style="Danger.TButton", command=self._on_stop, state="disabled")
            self.btn_stop.grid(row=1, column=1, sticky="ew", padx=(3, 0))
            self.btn_test = ttk.Button(btns, text="Test connection", command=self._on_test)
            self.btn_test.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(6, 0))

            # ----- right: stats
            stats = ttk.Frame(right)
            stats.grid(row=0, column=0, sticky="ew")
            for i, (key, label) in enumerate((("found", "FOUND"), ("checked", "CHECKED"), ("taken", "TAKEN"),
                                              ("errors", "ERRORS"), ("rate", "PER SEC"))):
                box = ttk.Frame(stats, padding=(10, 6))
                box.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0))
                stats.columnconfigure(i, weight=1)
                ttk.Label(box, text=label, style="Muted.TLabel", font=("Segoe UI", 8)).pack(anchor="w")
                ttk.Label(box, textvariable=self.stat[key], style="Big.TLabel").pack(anchor="w")
            prog = ttk.Frame(right)
            prog.grid(row=1, column=0, sticky="ew", pady=(8, 8))
            prog.columnconfigure(0, weight=1)
            self.progress = ttk.Progressbar(prog, mode="determinate", maximum=100)
            self.progress.grid(row=0, column=0, sticky="ew")
            ttk.Label(prog, textvariable=self.v_status, style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=(4, 0))

            # ----- right: results / log tabs
            rn = ttk.Notebook(right)
            rn.grid(row=2, column=0, sticky="nsew")
            res_tab = ttk.Frame(rn, padding=8)
            log_tab = ttk.Frame(rn, padding=8)
            rn.add(res_tab, text="Available names")
            rn.add(log_tab, text="Log")
            self._build_results(res_tab)
            self._build_log(log_tab)

        def _build_tab_names(self, f):
            f.columnconfigure(0, weight=1)
            mode = ttk.LabelFrame(f, text="WHAT TO CHECK", padding=8)
            mode.grid(row=0, column=0, sticky="ew")
            mode.columnconfigure(0, weight=1)
            ttk.Radiobutton(mode, text="Generate new names for me", value="generate", variable=self.v_mode,
                            command=self._update_mode_state).grid(row=0, column=0, sticky="w")
            ttk.Radiobutton(mode, text="Check names I already have", value="list", variable=self.v_mode,
                            command=self._update_mode_state).grid(row=1, column=0, sticky="w")
            self.txt_list = tk.Text(mode, height=5, width=34, bg=SURFACE, fg=FG, insertbackground=FG, relief="flat",
                                    highlightthickness=1, highlightbackground=BORDER, highlightcolor=GREEN,
                                    font=("Consolas", 10), wrap="word")
            self.txt_list.grid(row=2, column=0, sticky="ew", pady=(6, 4))
            self.btn_load = ttk.Button(mode, text="Load from file...", command=self._on_load_file)
            self.btn_load.grid(row=3, column=0, sticky="w")

            plat = ttk.LabelFrame(f, text="FREE ON THESE SITES", padding=8)
            plat.grid(row=1, column=0, sticky="ew", pady=(8, 0))
            plat.columnconfigure((0, 1), weight=1)
            notes = {"youtube": "YouTube @handle", "roblox": "Roblox", "github": "GitHub (60/hour w/o token)",
                     "neocities": "Neocities"}
            for i, p in enumerate(("youtube", "roblox", "github", "neocities")):
                ttk.Checkbutton(plat, text=notes[p], variable=self.v_plat[p]).grid(row=i // 2, column=i % 2, sticky="w", pady=1)
            pre = ttk.Frame(plat)
            pre.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
            ttk.Button(pre, text="YT + Roblox", command=lambda: self._preset(("youtube", "roblox"))).pack(side="left", padx=(0, 4))
            ttk.Button(pre, text="All 4", command=lambda: self._preset(ORDER)).pack(side="left", padx=(0, 4))
            ttk.Button(pre, text="Clear", command=lambda: self._preset(())).pack(side="left")

            rule = ttk.LabelFrame(f, text="MATCH RULE", padding=8)
            rule.grid(row=2, column=0, sticky="ew", pady=(8, 0))
            ttk.Radiobutton(rule, text="Free on ALL chosen sites", value="all", variable=self.v_match).pack(anchor="w")
            ttk.Radiobutton(rule, text="Free on ANY chosen site", value="any", variable=self.v_match).pack(anchor="w")

            gen = ttk.LabelFrame(f, text="GENERATOR", padding=8)
            gen.grid(row=3, column=0, sticky="ew", pady=(8, 0))
            gen.columnconfigure((1, 3), weight=1)
            ttk.Label(gen, text="Style").grid(row=0, column=0, sticky="w")
            self.cb_style = ttk.Combobox(gen, textvariable=self.v_style, values=STYLES, state="readonly", width=12)
            self.cb_style.grid(row=0, column=1, columnspan=3, sticky="ew", pady=2)
            ttk.Label(gen, text="Starts").grid(row=1, column=0, sticky="w")
            self.e_prefix = ttk.Entry(gen, textvariable=self.v_prefix, width=8)
            self.e_prefix.grid(row=1, column=1, sticky="ew", pady=2, padx=(0, 6))
            ttk.Label(gen, text="Ends").grid(row=1, column=2, sticky="w")
            self.e_suffix = ttk.Entry(gen, textvariable=self.v_suffix, width=8)
            self.e_suffix.grid(row=1, column=3, sticky="ew", pady=2)
            ttk.Label(gen, text="Find").grid(row=2, column=0, sticky="w")
            self.sp_count = ttk.Spinbox(gen, from_=1, to=1000, textvariable=self.v_count, width=8)
            self.sp_count.grid(row=2, column=1, sticky="w", pady=2)
            ttk.Label(gen, text="free names").grid(row=2, column=2, columnspan=2, sticky="w")
            self.ck_clean = ttk.Checkbutton(gen, text="Filter rude/awkward names", variable=self.v_clean)
            self.ck_clean.grid(row=3, column=0, columnspan=4, sticky="w", pady=(4, 0))

        def _build_tab_speed(self, f):
            f.columnconfigure(0, weight=1)
            sp = ttk.LabelFrame(f, text="SPEED", padding=8)
            sp.grid(row=0, column=0, sticky="ew")
            sp.columnconfigure(0, weight=1)
            ttk.Label(sp, text="Names checked at once").grid(row=0, column=0, sticky="w")
            ttk.Label(sp, textvariable=self.lbl_workers, foreground=AMBER).grid(row=0, column=1, sticky="e")
            ttk.Scale(sp, from_=1, to=16, variable=self.v_workers, command=self._sync_labels).grid(
                row=1, column=0, columnspan=2, sticky="ew")
            ttk.Label(sp, text="Pause between requests to a site").grid(row=2, column=0, sticky="w", pady=(8, 0))
            ttk.Label(sp, textvariable=self.lbl_delay, foreground=AMBER).grid(row=2, column=1, sticky="e", pady=(8, 0))
            ttk.Scale(sp, from_=0, to=2, variable=self.v_delay, command=self._sync_labels).grid(
                row=3, column=0, columnspan=2, sticky="ew")
            ttk.Label(sp, text="More workers and shorter pauses are faster, but sites may rate limit you.\n"
                               "Errors piling up? Slow it down.", style="Muted.TLabel", wraplength=300,
                      justify="left").grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 0))
            tm = ttk.Frame(sp)
            tm.grid(row=5, column=0, columnspan=2, sticky="w", pady=(8, 0))
            ttk.Label(tm, text="Request timeout").pack(side="left")
            ttk.Spinbox(tm, from_=3, to=60, textvariable=self.v_timeout, width=5).pack(side="left", padx=6)
            ttk.Label(tm, text="seconds").pack(side="left")

            out = ttk.LabelFrame(f, text="OUTPUT", padding=8)
            out.grid(row=1, column=0, sticky="ew", pady=(8, 0))
            out.columnconfigure(0, weight=1)
            ttk.Label(out, text="Save free names to").grid(row=0, column=0, sticky="w")
            ttk.Entry(out, textvariable=self.v_out).grid(row=1, column=0, sticky="ew", padx=(0, 4))
            ttk.Button(out, text="Browse", command=self._on_browse_out).grid(row=1, column=1)
            ttk.Checkbutton(out, text="Also write a CSV next to it", variable=self.v_csv).grid(
                row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
            ttk.Label(out, text="Names already in this file are never suggested again.",
                      style="Muted.TLabel", wraplength=300, justify="left").grid(row=3, column=0, columnspan=2, sticky="w")

            gh = ttk.LabelFrame(f, text="GITHUB TOKEN (OPTIONAL)", padding=8)
            gh.grid(row=2, column=0, sticky="ew", pady=(8, 0))
            gh.columnconfigure(0, weight=1)
            ttk.Entry(gh, textvariable=self.v_token, show="*").grid(row=0, column=0, sticky="ew")
            ttk.Label(gh, text="Raises GitHub's limit from 60 to 5000 checks an hour. No scopes needed. "
                               "Never saved to disk.", style="Muted.TLabel", wraplength=300, justify="left").grid(
                row=1, column=0, sticky="w", pady=(4, 0))
            self._sync_labels()

        def _build_results(self, f):
            f.columnconfigure(0, weight=1)
            f.rowconfigure(1, weight=1)
            bar = ttk.Frame(f)
            bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
            ttk.Label(bar, text="Filter").pack(side="left")
            ttk.Entry(bar, textvariable=self.v_filter, width=16).pack(side="left", padx=6)
            ttk.Checkbutton(bar, text="Favorites only", variable=self.v_favonly, command=self._refresh_tree).pack(side="left")
            ttk.Button(bar, text="Clear list", command=self._on_clear).pack(side="right")
            ttk.Button(bar, text="Export...", command=self._on_export).pack(side="right", padx=4)
            ttk.Button(bar, text="Copy all", command=lambda: self._copy(self._visible_names())).pack(side="right")
            ttk.Button(bar, text="Copy selected", command=lambda: self._copy(self._selected())).pack(side="right", padx=4)
            ttk.Button(bar, text="Star / unstar", command=self._toggle_fav).pack(side="right")

            cols = ("fav", "name", *ORDER)
            self.tree = ttk.Treeview(f, columns=cols, show="headings", selectmode="extended")
            heads = {"fav": ("★", 40), "name": ("Name", 190), "roblox": ("Roblox", 90), "youtube": ("YouTube", 90),
                     "neocities": ("Neocities", 90), "github": ("GitHub", 90)}
            for c in cols:
                text, width = heads[c]
                self.tree.heading(c, text=text, command=lambda col=c: self._sort_by(col))
                self.tree.column(c, width=width, anchor="center" if c != "name" else "w", stretch=(c == "name"))
            self.tree.grid(row=1, column=0, sticky="nsew")
            sb = ttk.Scrollbar(f, orient="vertical", command=self.tree.yview)
            sb.grid(row=1, column=1, sticky="ns")
            self.tree.configure(yscrollcommand=sb.set)
            self.tree.tag_configure("fav", foreground=AMBER)
            self.lbl_empty = ttk.Label(f, text="Nothing here yet. Press Start and free names will show up as they're found.\n"
                                               "Double-click a name to copy it, right-click for more.",
                                       style="Muted.TLabel", justify="center")
            self.tree.bind("<Double-1>", lambda e: self._copy(self._selected()))
            self.tree.bind("<Button-3>", self._on_context)
            self.tree.bind("<Button-2>", self._on_context)
            self.tree.bind("<Control-c>", lambda e: self._copy(self._selected()))
            self.tree.bind("<Delete>", lambda e: self._remove_selected())
            self.menu = tk.Menu(self, tearoff=0)
            self.menu.add_command(label="Copy name", command=lambda: self._copy(self._selected()))
            self.menu.add_command(label="Star / unstar", command=self._toggle_fav)
            self.menu.add_separator()
            for p in ORDER:
                self.menu.add_command(label=f"Open on {LABELS[p]}", command=lambda pl=p: self._open_profile(pl))
            self.menu.add_separator()
            self.menu.add_command(label="Remove from list", command=self._remove_selected)

        def _build_log(self, f):
            f.columnconfigure(0, weight=1)
            f.rowconfigure(0, weight=1)
            self.log = tk.Text(f, bg=SURFACE, fg=MUTED, relief="flat", font=("Consolas", 9), wrap="word",
                               highlightthickness=0, state="disabled")
            self.log.grid(row=0, column=0, sticky="nsew")
            sb = ttk.Scrollbar(f, orient="vertical", command=self.log.yview)
            sb.grid(row=0, column=1, sticky="ns")
            self.log.configure(yscrollcommand=sb.set)
            self.log.tag_configure("warn", foreground=AMBER)
            self.log.tag_configure("error", foreground=RED)
            self.log.tag_configure("ok", foreground=GREEN)
            self.log.tag_configure("info", foreground=FG)

        # ---------------- small helpers ----------------

        def _sync_labels(self, *_):
            w = round(self.v_workers.get())
            self.lbl_workers.set(f"{w} {'worker' if w == 1 else 'workers'}")
            self.lbl_delay.set(f"{self.v_delay.get():.2f} s")

        def _preset(self, plats):
            for p in ORDER:
                self.v_plat[p].set(p in plats)

        def _update_mode_state(self):
            gen = self.v_mode.get() == "generate"
            for w in (self.cb_style, self.e_prefix, self.e_suffix, self.sp_count, self.ck_clean):
                w.state(["!disabled"] if gen else ["disabled"])
            self.txt_list.configure(state="disabled" if gen else "normal",
                                    bg=BG if gen else SURFACE)
            self.btn_load.state(["disabled"] if gen else ["!disabled"])

        def _add_log(self, text, level="info"):
            self.log.configure(state="normal")
            stamp = datetime.now().strftime("%H:%M:%S")
            self.log.insert("end", f"[{stamp}] {text}\n", level if level in ("warn", "error", "ok") else "info")
            if int(self.log.index("end-1c").split(".")[0]) > 1500:
                self.log.delete("1.0", "300.0")
            self.log.configure(state="disabled")
            self.log.see("end")

        def _copy(self, names):
            if not names:
                self.v_status.set("Nothing to copy.")
                return
            self.clipboard_clear()
            self.clipboard_append("\n".join(names))
            self.v_status.set(f"Copied {len(names)} name(s) to the clipboard.")

        # ---------------- results table ----------------

        def _visible_names(self) -> List[str]:
            q = self.v_filter.get().strip().lower()
            names = [n for n in self.order
                     if (not q or q in n) and (not self.v_favonly.get() or n in self.favs)]
            if self.sort_col == "name":
                names.sort(reverse=self.sort_rev)
            elif self.sort_col == "fav":
                names.sort(key=lambda n: n in self.favs, reverse=not self.sort_rev)
            elif self.sort_col in ORDER:
                rank = {"available": 0, "taken": 1, "invalid": 2, "error": 3, None: 4}
                names.sort(key=lambda n: rank.get(self.results[n][self.sort_col].status
                                                  if self.sort_col in self.results[n] else None, 4),
                           reverse=self.sort_rev)
            else:
                names.reverse()  # newest first
            return names

        def _refresh_tree(self):
            sel = set(self.tree.selection()) if hasattr(self, "tree") else set()
            if not hasattr(self, "tree"):
                return
            self.tree.delete(*self.tree.get_children())
            for n in self._visible_names():
                res = self.results[n]
                vals = ["★" if n in self.favs else "", n]
                for p in ORDER:
                    vals.append(STATUS_TEXT.get(res[p].status, "?") if p in res else "-")
                self.tree.insert("", "end", iid=n, values=vals, tags=("fav",) if n in self.favs else ())
            keep = [n for n in sel if self.tree.exists(n)]
            if keep:
                self.tree.selection_set(keep)
            if self.order:
                self.lbl_empty.place_forget()
            else:
                self.lbl_empty.place(relx=0.5, rely=0.45, anchor="center")

        def _sort_by(self, col):
            if self.sort_col == col:
                self.sort_rev = not self.sort_rev
            else:
                self.sort_col, self.sort_rev = col, False
            self._refresh_tree()

        def _selected(self) -> List[str]:
            return list(self.tree.selection())

        def _toggle_fav(self):
            for n in self._selected():
                self.favs.symmetric_difference_update({n})
            self._refresh_tree()

        def _remove_selected(self):
            for n in self._selected():
                self.results.pop(n, None)
                self.favs.discard(n)
                if n in self.order:
                    self.order.remove(n)
            self._refresh_tree()

        def _open_profile(self, plat):
            for n in self._selected()[:5]:
                webbrowser.open(PROFILE_URL[plat].format(n))

        def _on_context(self, event):
            row = self.tree.identify_row(event.y)
            if row:
                if row not in self.tree.selection():
                    self.tree.selection_set(row)
                self.menu.tk_popup(event.x_root, event.y_root)

        def _on_clear(self):
            if self.order and not messagebox.askyesno("Clear list", "Remove all names from this list?\n"
                                                      "(Your saved output file isn't touched.)"):
                return
            self.results.clear()
            self.order.clear()
            self._refresh_tree()

        def _on_export(self):
            names = self._visible_names()
            if not names:
                messagebox.showinfo("Export", "There's nothing to export yet.")
                return
            path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile="available_handles",
                                                filetypes=[("Text file", "*.txt"), ("CSV file", "*.csv")])
            if not path:
                return
            try:
                if path.lower().endswith(".csv"):
                    with open(path, "w", newline="", encoding="utf-8") as f:
                        w = csv.writer(f)
                        w.writerow(["username", *ORDER, "favorite"])
                        for n in names:
                            safe = f"'{n}" if n[0] in "=+-@" else n
                            w.writerow([safe, *[self.results[n][p].status if p in self.results[n] else "" for p in ORDER],
                                        "yes" if n in self.favs else "no"])
                else:
                    Path(path).write_text("\n".join(names) + "\n", encoding="utf-8")
                self.v_status.set(f"Exported {len(names)} name(s) to {path}")
            except OSError as e:
                messagebox.showerror("Export failed", str(e))

        # ---------------- actions ----------------

        def _on_load_file(self):
            path = filedialog.askopenfilename(filetypes=[("Text files", "*.txt *.csv *.lst"), ("All files", "*.*")])
            if not path:
                return
            try:
                text = Path(path).read_text(encoding="utf-8", errors="replace")
            except OSError as e:
                messagebox.showerror("Couldn't read file", str(e))
                return
            self.txt_list.configure(state="normal")
            self.txt_list.delete("1.0", "end")
            self.txt_list.insert("1.0", text)

        def _on_browse_out(self):
            path = filedialog.asksaveasfilename(defaultextension=".txt", initialfile=Path(self.v_out.get()).name or "available_handles.txt",
                                                confirmoverwrite=False)
            if path:
                self.v_out.set(path)

        def _selected_platforms(self) -> List[str]:
            return [p for p in ORDER if self.v_plat[p].get()]

        def _on_start(self):
            if self.running:
                return
            plats = self._selected_platforms()
            if not plats:
                messagebox.showwarning("Pick a site", "Tick at least one site to check.")
                return
            out = self.v_out.get().strip()
            csv_path = str(Path(out).with_suffix(".csv")) if (out and self.v_csv.get()) else ""
            names: List[str] = []
            auto = self.v_mode.get() == "generate"
            if not auto:
                names = parse_names(self.txt_list.get("1.0", "end"))
                if not names:
                    messagebox.showwarning("No names", "Type or load some names to check first.")
                    return
            cfg = Config(
                platforms=plats, match=self.v_match.get(),
                count=max(1, min(1000, self._int(self.v_count, 15))),
                workers=max(1, min(16, round(self.v_workers.get()))),
                delay=max(0.0, float(self.v_delay.get())),
                timeout=max(3, self._int(self.v_timeout, 10)),
                github_token=self.v_token.get().strip() or None,
                out=out, csv=csv_path,
            )
            if auto:
                source = GeneratedNames(self.v_style.get(), clean_token(self.v_prefix.get()),
                                        clean_token(self.v_suffix.get()), self.v_clean.get(),
                                        seen=load_seen(out) | set(self.order))
            else:
                source = ListedNames(names)
            self.scanner = Scanner(cfg, source, auto, GuiEvents(self.q))
            self.scanner.start()
            self.running = True
            self.last_warn = ""
            for k in self.stat:
                self.stat[k].set("0")
            self.progress["value"] = 0
            self.btn_start.state(["disabled"])
            self.btn_pause.state(["!disabled"])
            self.btn_pause.configure(text="Pause")
            self.btn_stop.state(["!disabled"])
            what = f"looking for {cfg.count} free name(s)" if auto else f"checking {len(names)} name(s)"
            self._add_log(f"Started: {what} on {', '.join(LABELS[p] for p in plats)} (match {cfg.match}).", "ok")
            if "github" in plats and not cfg.github_token:
                self._add_log("GitHub allows 60 unauthenticated checks per hour. Add a token on the Speed & output tab for more.", "warn")
            self.v_status.set("Scanning...")
            self._save_settings()

        def _on_pause(self):
            s = self.scanner
            if not s or not self.running:
                return
            if s.paused.is_set():
                s.paused.clear()
                self.btn_pause.configure(text="Pause")
                self.v_status.set("Scanning...")
            else:
                s.paused.set()
                self.btn_pause.configure(text="Resume")
                self.v_status.set("Paused. In-flight requests will finish first.")

        def _on_stop(self):
            if self.scanner and self.running:
                self.scanner.paused.clear()
                self.scanner.stop.set()
                self.v_status.set("Stopping...")

        def _on_test(self):
            plats = self._selected_platforms() or list(ORDER)
            self.btn_test.state(["disabled"])
            self.v_status.set("Testing connection to " + ", ".join(LABELS[p] for p in plats) + "...")
            timeout = max(3, self._int(self.v_timeout, 10))
            token = self.v_token.get().strip() or None

            def job():
                self.q.put(("diag", run_diagnostics(plats, timeout, token)))
            threading.Thread(target=job, daemon=True).start()

        def _show_diag(self, rows):
            self.btn_test.state(["!disabled"])
            lines = []
            for r in rows:
                self._add_log(f"{LABELS[r['platform']]}: {'OK' if r['ok'] else 'PROBLEM'} - {r['note']}",
                              "ok" if r["ok"] else "error")
                lines.append(f"{'OK     ' if r['ok'] else 'PROBLEM'}  {LABELS[r['platform']]}: {r['note']}")
            good = all(r["ok"] for r in rows)
            self.v_status.set("All sites answering normally." if good else "Some sites had problems, see the Log tab.")
            (messagebox.showinfo if good else messagebox.showwarning)("Connection test", "\n".join(lines))

        def _add_result(self, name, results):
            if name not in self.results:
                self.order.append(name)
            self.results[name] = results
            self._refresh_tree()

        # ---------------- polling ----------------

        def _poll(self):
            try:
                while True:
                    item = self.q.get_nowait()
                    if item[0] == "log":
                        self._add_log(item[1], item[2])
                        if item[2] in ("warn", "error"):
                            self.last_warn = item[1]
                            if self.running:
                                self.v_status.set(item[1])
                    elif item[0] == "found":
                        self._add_result(item[1], item[2])
                        self._add_log(f"Free: {item[1]}", "ok")
                    elif item[0] == "diag":
                        self._show_diag(item[1])
            except queue.Empty:
                pass

            s = self.scanner
            if s:
                self.stat["found"].set(str(s.found))
                self.stat["checked"].set(str(s.checked))
                self.stat["taken"].set(str(s.taken))
                self.stat["errors"].set(str(s.errors))
                self.stat["rate"].set(f"{s.rate():.1f}")
                if s.auto_mode:
                    self.progress["value"] = min(100, s.found / max(1, s.target) * 100)
                else:
                    self.progress["value"] = min(100, s.checked / max(1, s.source.total) * 100)
                if self.running and not s.is_running():
                    self._on_finished(s)
            self.after(150, self._poll)

        def _on_finished(self, s: Scanner):
            self.running = False
            self.btn_start.state(["!disabled"])
            self.btn_pause.state(["disabled"])
            self.btn_pause.configure(text="Pause")
            self.btn_stop.state(["disabled"])
            stopped_by_user = s.stop.is_set() and not (s.auto_mode and s.found >= s.target) and s.exit_code == 0
            if s.exit_code == 2:
                msg = "Stopped: GitHub rejected the token."
            elif stopped_by_user:
                msg = f"Stopped. {s.found} available, {s.checked} checked."
            elif s.auto_mode and s.found < s.target:
                msg = f"Finished with {s.found} found: the generator ran out of unique names for that pattern."
            else:
                msg = f"Done. {s.found} available out of {s.checked} checked."
            self.v_status.set(msg)
            self._add_log(msg, "ok")
            if s.out_path and s.found:
                self._add_log(f"Saved to {s.out_path}", "info")

        def _on_close(self):
            if self.running and not messagebox.askyesno("Quit", "A scan is still running. Quit anyway?"):
                return
            if self.scanner:
                self.scanner.stop.set()
            self._save_settings()
            self.destroy()

    try:
        app = App()
    except tk.TclError as e:
        print(f"Couldn't open a window ({e}). Falling back to the terminal wizard.\n")
        return run_wizard(build_parser())
    app.mainloop()
    return 0


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if not argv:
        return launch_gui()
    args = parser.parse_args(argv)
    if args.gui:
        return launch_gui()
    if args.wizard:
        return run_wizard(parser)
    if args.test:
        return run_test(args)
    return run_cli(args)


if __name__ == "__main__":
    sys.exit(main())
