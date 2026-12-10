# ACE — BR Rank Glory Automation System

ACE is a rebranded, hardened web control panel and automation engine for Free Fire
BR Rank Glory (squad/clan) tracking. It ships with a coupon/credit system where the
administrator generates redeem codes that grant bot slots to users.

## Branding & Access

| Item | Value |
|------|-------|
| Brand | **ACE** |
| Telegram contact | [@ace_vvxx](https://t.me/ace_vvxx) |
| Admin code / password | `ace33321` |
| Bot nickname prefix | `ACE` |
| Squad/account file prefix | `ACE_*.json` |

## Code / Credit System

- **1 squad = 4 bots**
- Admin generates a code for **1 squad (4 bots)** or **3 squads (12 bots)**.
- Codes look like `ACE-XXXXXXXX`.
- Users redeem a code in the dashboard to receive credits; each credit = one bot slot.

Admin flow: `/admin-panel` → enter admin code `ace33321` → *Coupon Generator* →
choose **Squad Package** (1 or 3 squads) and **Quantity** (1–20) → Generate.

## Local Run

```bash
pip install -r requirements.txt
python app.py            # serves on http://0.0.0.0:20000
```

Then open `http://localhost:20000/`.

## Deploy to Vercel

The project is pre-wired for Vercel serverless:

- `api/index.py` — ASGI entrypoint that bridges ASGI ↔ the aiohttp app.
- `vercel.json` — builds `api/index.py` with `@vercel/python` and bundles
  `templates/`, `assets/`, and all Python modules via `includeFiles`.
- `requirements.txt` — pinned dependencies (protobuf 7.35.1).

### Steps

```bash
npm i -g vercel      # or use npx vercel
vercel login
vercel               # deploy a preview
vercel --prod        # deploy to production
```

Or import the repository at <https://vercel.com/new>.

### Environment variables (optional)

| Variable | Default | Purpose |
|----------|---------|---------|
| `ADMIN_PASSWORD` | `ace33321` | Admin panel code |
| `ACE_DATA_DIR` | `/tmp/ace_data` on Vercel | Writable data directory |

> **Note on serverless:** Vercel's filesystem is ephemeral/read-only except `/tmp`.
> ACE automatically stores users, coupons, squads, and history in `ACE_DATA_DIR`
> (defaults to `/tmp/ace_data`). Because `/tmp` is per-instance and not shared,
> long-running bot workers and persistent data are best hosted on a persistent
> server (VPS / Docker). The web UI, auth, coupon generation, and redemption all
> work on Vercel.

## Project Layout

```
app.py                 # aiohttp app + automation core + all routes
br_engine.py           # encrypted engine (do not edit — integrity checked)
guest_generator.py     # guest account generation
ACEFF_pb2.py           # protobuf messages (StartMatch)
ACETeam_pb2.py         # protobuf messages (team/clan)
JXE_X.py / JXE_XT.py   # compatibility aliases required by br_engine
templates/             # login, dashboard, admin (HTML)
assets/                # guild emblem and static assets
api/index.py           # Vercel ASGI entrypoint
vercel.json            # Vercel build/routes config
requirements.txt       # Python dependencies
```

## Security Notes

- Admin password is read from `ADMIN_PASSWORD` (default `ace33321`).
- User passwords are stored as SHA-256 hashes.
- Sessions use signed cookies.
- `br_engine.py` performs an integrity check at import time; editing its bytes will
  break the engine. Keep the `JXE_X.py` / `JXE_XT.py` alias modules in place.

---

## Telegram Bot

ACE ships with a private Telegram bot (`telegram_bot.py`):

- **One code = one squad (4 bots)**
- Developer: [@ace_vvxx](https://t.me/ace_vvxx)
- Admin Telegram ID: `8378737863`
- **Clash Squad mode** — the bot now farms **Clash Squad (CS Ranked)** instead
  of Battle Royale, and every squad is configured to reach **1,000,000 GLORY**.
- **Squad control panel** — after a squad launches the bot shows the game mode,
  the clan name, the 4 bot names, live status, and the **GLORY collected**
  (progress toward 1,000,000), with inline
  **Stop / Start / Restart / Refresh GLORY** buttons.
- Bilingual (Arabic / English), fully button-driven, private-chat only, with a
  complete in-bot admin panel (users, codes, balances, statistics, broadcast).

### Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `TELEGRAM_BOT_TOKEN` | — | Bot token from @BotFather (required) |
| `TELEGRAM_ADMIN_ID` | `8378737863` | Admin numeric id |
| `TELEGRAM_DEV` | `@ace_vvxx` | Developer handle |
| `GAME_MODE` | `CLASH_SQUAD` | Game mode label |
| `CS_MODE_ID` | `3` | Clash Squad mode id |
| `CS_MATCH_MODE` | `1` | 1 = Ranked |
| `CS_MAP_ID` | `1` | Clash Squad map id |
| `GLORY_PER_MATCH` | `2500` | Glory credited per completed match |
| `TARGET_GLORY_PER_SQUAD` | `1000000` | Glory goal per squad |

### Modes

- **Polling** — persistent hosts (VPS / Pterodactyl). Runs automatically when
  `python3 app.py` starts. This is the only mode that can actually launch squads.
- **Webhook** — serverless (Vercel). Set it once:
  `https://api.telegram.org/bot<TOKEN>/setWebhook?url=https://YOUR-APP.vercel.app/api/telegram/webhook`

See `TELEGRAM_AR.md` for the full Arabic guide.
