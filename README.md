# HandleCheck

A small command-line tool that makes up pronounceable usernames and checks whether they're free on YouTube, Roblox, GitHub and Neocities. One Python file, no dependencies.

I wrote it because picking a handle that's free on several sites at once is tedious. You think of a name, find out it's taken on one of them, and start over. This does the guessing and the checking for you and just hands you the names that are actually open.

It started life as a web page. That didn't work out: browsers won't let a page on one site read responses from Roblox or YouTube (CORS), and the free proxy services you'd use to get around that are flaky or have started asking for accounts. Running it on your own computer skips the whole problem.

## What you need

Python 3.8 or newer. That's it, there's nothing to `pip install`.

## Quick start

```
git clone https://github.com/YOUR-USERNAME/handlecheck.git
cd handlecheck
python handlecheck.py
```

With no arguments it generates names until it finds 15 that are free on both YouTube and Roblox, prints them as it goes, and appends them to `available_handles.txt`. Hit Ctrl+C whenever you've seen enough.

## Things you'll probably want to do

Find 50 names free on all four sites:

```
python handlecheck.py --count 50 --platforms all
```

Names that start with "lum" and end with "al", free on at least one platform:

```
python handlecheck.py --prefix lum --suffix al --match any
```

Check names you already thought of:

```
python handlecheck.py lumedal kovaren velorin
python handlecheck.py --file my_ideas.txt --platforms youtube
```

Short names, saved to a CSV as well:

```
python handlecheck.py --style short --csv results.csv
```

## Options

| Option | What it does |
| --- | --- |
| `names...` | Check these names instead of generating any |
| `-f, --file` | Read names from a file (one per line or comma separated, `-` for stdin) |
| `-n, --count` | Stop after this many free names. Default 15 |
| `-p, --platforms` | `youtube`, `roblox`, `github`, `neocities`, or `all`. Shorthands `yt`, `rblx`, `gh`, `neo` work too. Default `youtube,roblox` |
| `-m, --match` | `all` keeps a name only if it's free everywhere you picked. `any` keeps it if it's free on at least one. Default `all` |
| `-s, --style` | `brandable` (6 to 7 letters, ends like a product name), `short` (5 to 6), or `classic` (6 to 8) |
| `--prefix`, `--suffix` | Force how generated names start or end |
| `--no-clean-filter` | Turn off the filter that drops rude or awkward-sounding names |
| `-w, --workers` | How many names to check at once. Default 4 |
| `-d, --delay` | Minimum seconds between requests to the same site. Default 0.3 |
| `--timeout` | Seconds to wait on a single request. Default 10 |
| `--github-token` | Optional GitHub token (also read from `$GITHUB_TOKEN`) |
| `-o, --out` | Where to save free names. Default `available_handles.txt`. Pass `''` to not save |
| `--csv` | Also write per-platform results to a CSV |
| `--seed` | Make the generator repeatable |
| `-v, --verbose` | Print every single request result |

Names already in your output file are never generated again, so you can run it a few times without getting repeats.

## How it decides a name is free

It's all best effort. None of these sites has an official "is this handle free?" endpoint that works for everyone, so each check is a bit of a workaround:

- **Roblox** has a public username validation endpoint. It tells us if a name is free, taken, or rejected by their rules or filter. This is the most reliable of the four.
- **YouTube** is checked by loading `youtube.com/@name`. A 404 means nobody has it. A channel page means it's taken.
- **GitHub** uses the normal API (`/users/name`). A 404 means free. Unauthenticated, you get 60 checks an hour, which goes fast. Pass a token (no scopes needed) and you get 5000.
- **Neocities** is checked by loading `neocities.org/site/name`.

Before any request, the script checks the name against each site's own format rules (length, allowed characters), so it doesn't waste requests on names that could never be valid. GitHub is always checked last, since it's the scarce one.

A few honest caveats. "Free" here means "nothing is using it right now". A site can still refuse a name at signup because it's reserved, banned, or belonged to a deleted account. Always click through and try to claim the one you actually want. And since YouTube and Neocities are checked by reading web pages, a redesign on their end can break the check until it's updated. If results suddenly look odd, run with `-v` and open an issue.

## Rate limits

Every site gets its own throttle shared across all workers, and the tool backs off on its own when a site says to slow down. When GitHub's limit runs out it tells you and waits for the reset instead of failing. If you're getting a lot of errors, lower `--workers` or raise `--delay`.

Please don't point this at anything with thousands of names and 32 workers. Be a decent guest.

## Troubleshooting

**Lots of "rate limited" messages.** Slow it down with `--delay 1` or fewer workers. YouTube in particular gets grumpy when it sees a lot of traffic from one address.

**Everything on YouTube comes back as an error.** You may be getting a consent or captcha page. Try again in a bit, or from a different network.

**Weird characters instead of colors on Windows.** Use Windows Terminal or pass `--no-color`.

**It says the generator ran out of names.** Your prefix and suffix are boxing it in. Loosen them or use a different style.

## Contributing

Bug reports and pull requests are welcome, especially fixes for a check that stopped working. If you add a platform, the pattern is in the script: a format rule, a `check_something` function that returns available, taken, invalid or error, and one line to register it.

## License

Pick whatever you like and add a `LICENSE` file. MIT is the usual choice for something like this.
