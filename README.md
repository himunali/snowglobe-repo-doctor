# 🎄 Snowglobe Repo Doctor

A personal agent living on a **Fly.io Sprite** that audits my GitHub repos
through the **Sprites GitHub connector** — the token never enters the Sprite —
and turns the findings into a fix-it report (free-model summary via a
Custom API connector when configured; deterministic summary otherwise), all wrapped in a gloriously tacky
Christmas-sweater UI. Built for Fly.io Hack-mas 2026.

**Live demo:** https://snowglobe-carru.sprites.app

## How it works

1. You give it `owner/repo`.
2. The agent discovers its connectors from the Sprites gateway
   (`/v1/gateway/list`) — no credentials in the Sprite, ever.
3. It pulls repo metadata, the full file tree, and a sample of text files
   through the GitHub connector, then checks: README, license, tests, CI,
   committed `.env`, lockfiles, staleness, issue pile-up, and secret patterns.
4. A free model writes the summary when a model connector is configured.
   Otherwise a deterministic report is produced — the demo never comes
   back empty, and the source is labelled honestly.
5. Output: sweater UI report + downloadable markdown (`/report.md`).

## Run it

On a Sprite (port 8080 is the Sprite's public HTTP port):

```sh
python3 app.py            # PORT env overrides 8080
```

Or `./run.sh` (the Sprite's `http` service on port 8080 runs this).

Locally it also works: without connectors it falls back to the public GitHub
API and labels the source honestly in the report.

## Connectors to set up (org dashboard → Connectors)

- **GitHub** (OAuth, read-only is enough) — grant access to this Sprite
  (name prefix `snowglobe`).
- **OpenRouter** is not a native Sprites connector (checked 2026-12-30);
  it can be added as a Custom API connector if desired. The agent only
  ever requests the `openrouter/free` model.

Stdlib-only Python, no dependencies, no secrets in the repo or the Sprite.
