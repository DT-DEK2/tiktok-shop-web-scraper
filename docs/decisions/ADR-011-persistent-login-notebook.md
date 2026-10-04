# ADR-011: A login notebook keeps Chrome alive; the CLI attaches to it

## Status

Accepted

## Date

2026-10-03

## Context

TikTok risk control answers a flagged session with the forced login wall
(`www.tiktok.com/login/?enter_method=waf_force_login`); scraping needs a
logged-in profile. Profiles already persist under `browser_data/`
(`KEEP_PROFILE=true`), but every CLI run closes its Chrome and the next run
launches a new one, so a manual login cannot be kept warm. Keeping one Chrome
alive from a long-running process is the natural fix, and a Jupyter kernel is
exactly that: the login notebook starts the browser and does not close it.

The catch: Chrome locks `--user-data-dir`. A CLI run that launches its own
Chrome on the same profile is forwarded to the live instance and exits, so the
new `--remote-debugging-port` never opens and the run fails with "Could not
connect to Chrome DevTools". The CLI must therefore connect CDP to the live
browser instead of launching.

## Decision

- `ChromeBrowser` gains `attach_to=<port>`: it connects to
  `127.0.0.1:<port>`, never launches, never touches the profile, and `close()`
  only drops the websocket (there is no owned process to kill). `CDPBrowser`
  gains `attach_port`, skips the local proxy middleware (the live browser owns
  its transport) and exposes `attached`.
- `notebooks/login.ipynb` starts one headed `CDPBrowser` with the project
  profile and proxy, navigates to `https://www.tiktok.com/login`, polls
  `Network.getAllCookies` for `sessionid`/`sid_tt`, verifies a real PDP and
  stays open.
- The notebook records `{cdp_port, pid, profile}` in
  `<profile_dir>/live_browser.json` (`save_json_atomic`, gitignored). `main.py`
  reads it (the port must still answer `/json/version`), attaches automatically
  for `scrape` and `capture`, and `--no-attach` forces a fresh Chrome.
- While attached, `PROXY_ROTATE_EVERY` is a no-op: restarting would only
  reconnect CDP without changing the proxy IP.

## Alternatives Considered

### Launch Chrome manually with `--remote-debugging-port` and log in

- Pros: no notebook, no code.
- Cons: `--proxy-server` cannot carry `user:pass`, so a manual launch loses the
  authenticated proxy middleware (ADR-007). Rejected.

### Log in during a short-lived `capture` run, then rely on the persisted profile

- Pros: no new code.
- Cons: the browser closes at the end of the command, and every later run
  launches a fresh Chrome whose fingerprint/session has to re-earn trust.
  Rejected as fragile.

### Run every scrape from notebook cells only

- Pros: one process, no attach plumbing.
- Cons: the owner wants the existing CLI (flags, logging, exit codes) to keep
  working while the logged-in browser is warm. Rejected.

## Consequences

- The session lives only while the notebook kernel runs. If the kernel dies,
  Chrome stays open without the proxy transport; close the window and start the
  notebook again.
- One CDP client should drive a tab at a time: do not run CLI commands and
  notebook cells against the same page simultaneously.
- Attach mode pins the proxy/IP to the one the notebook started with.
- `browser_data/live_browser.json` is local state under a gitignored directory;
  a stale file is ignored because the port probe fails.
