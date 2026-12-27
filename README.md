# LilPki Reset Board & Model Arena

Live monochrome dashboard tracking:

1. **Reset Radar (`#reset`)** — Public quota resets, banked resets, and temporary usage promos across Claude, Codex / ChatGPT, Antigravity (Gemini), and Grok, with a filterable multi-month calendar and honest source timestamps.
2. **Model Arena (`#arena`)** — Daily-synced LMArena official leaderboard across Overall, Coding, WebDev, Hard Prompts, and Vision (`lmarena-ai/leaderboard-dataset`), with 95% CI, votes, open-weight filter, and snapshot-over-snapshot rank deltas.
3. **Recovery (`recovery.html`)** — Minimalist local-only break & night-shutdown timer.

## Live Site & Static JSON API

- Dashboard: <https://lilpki.github.io/reset-board/>
- Reset Radar JSON: <https://lilpki.github.io/reset-board/status.json>
- Model Arena JSON: <https://lilpki.github.io/reset-board/arena.json>
- Combined Mini-Program Feed JSON: <https://lilpki.github.io/reset-board/feed.json>

## Automated Refresh

GitHub Actions (`.github/workflows/auto-refresh.yml`) runs every 3 hours (`15 */3 * * *`) using Python 3.12 standard library only (zero third-party pip dependencies), updates snapshots, and deploys the static `web/` bundle to GitHub Pages.

## Local Development & Tests

```bash
python3 monitor/refresh.py
python3 -m http.server 47852 --bind 127.0.0.1 --directory web
python3 -m unittest discover -s monitor -p 'test_*.py'
node --test monitor/test_recovery.mjs
```
