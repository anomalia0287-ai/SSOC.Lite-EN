# SSOC.Lite v4.0

A Slack bot that uses AI to automatically classify internal company notices into **RED / YELLOW / GREEN** grades,
delivering them as instant alerts, same-day threads, or weekly digests based on urgency.

---

## Key Features

| Grade | Meaning | Behavior |
|-------|---------|----------|
| RED | Immediate action required | @here mention + admin DM |
| YELLOW | Review today | Thread card |
| GREEN | Low priority | Batched into digest |

- **Two-stage AI classification** — Stage 1 (Haiku) for fast classification → Stage 2 (Sonnet) verification if confidence is low or grade is RED
- **Reclassification buttons** — Admins can manually upgrade or downgrade the grade, with the modifier's name displayed
- **Per-channel settings** — Customize sensitivity, digest time, and mention style via the `/notice-config` slash command
- **SQLite persistence** — Settings, GREEN buffer, classification stats, and audit logs are all stored in DB (no data loss on restart)
- **Weekly report** — Automatically sent every Monday at 9:00 AM UTC

---

## File Structure

```
├── bot.py                      # Main bot logic
├── db.py                       # SQLite data layer
├── migrate_json_to_sqlite.py   # v3.1 → v4.0 settings migration
├── Dockerfile                  # For Railway deployment
├── requirements.txt            # Python dependencies
├── env.example                 # Environment variable template
└── README.md
```

---

## Railway Deployment Guide

### 1. Add a Volume (Required)

A Volume is required so the SQLite DB file persists across redeployments.

1. Railway Dashboard → Project → Select bot service
2. **Settings** → **Volumes** → **Add Volume**
3. Mount Path: `/data`
4. Save

### 2. Set Environment Variables

Railway Dashboard → **Variables** tab:

```
SLACK_BOT_TOKEN=xoxb-...
SLACK_SIGNING_SECRET=...
ANTHROPIC_API_KEY=sk-ant-...
DB_PATH=/data/notice_bot.db
```

### 3. Migrate Existing Settings (when upgrading from v3.1)

If you have an existing `channel_configs.json`, run this in the Railway Shell after deployment:

```bash
python migrate_json_to_sqlite.py channel_configs.json
```

Alternatively, run it locally first and place the `notice_bot.db` file in the Volume.

### 4. Deploy

Connect your GitHub repository to Railway for automatic deployments.
For manual deployment:

```bash
git add .
git commit -m "v4.0: SQLite persistence"
git push
```

---

## Local Development

```bash
pip install -r requirements.txt

# Set environment variables
cp env.example .env
# Edit .env file

# Migrate existing settings (if applicable)
python migrate_json_to_sqlite.py

# Run
uvicorn bot:api --host 0.0.0.0 --port 3000
```

---

## API Endpoints

| Method | Path | Description |
|--------|------|-------------|
| POST | `/slack/events` | Receive Slack events |
| GET | `/health` | Health check |
| GET | `/config/{channel_id}` | Get channel configuration |
| POST | `/digest/now` | Send GREEN digest immediately |
| POST | `/report/now` | Send weekly report immediately |

---

## Acknowledgments

> *With respect to the developers whose code helped AI learn.*
>
> This project stands on the shoulders of the open-source ecosystem.
> Slack Bolt, FastAPI, APScheduler —
> and the countless contributors who build and maintain Python packages,
> this bot exists thanks to the code you've shared.
>
> This code was written with the assistance of **Anthropic Claude Opus**.

---

## License

[MIT License](LICENSE) — Free to use, modify, and distribute.
