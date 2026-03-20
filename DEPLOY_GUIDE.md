# Notice Classification Bot v4.0 — Complete Deployment Guide

## 📑 Table of Contents

1. [Slack App Setup](#1-slack-app-setup)
2. [Railway Deployment](#2-railway-deployment)
3. [Connecting Slack ↔ Railway](#3-connecting-slack--railway)
4. [Verification](#4-verification)
5. [Troubleshooting](#5-troubleshooting)

---

## 1. Slack App Setup

### 1-1. If You Already Have a Slack App

Go to https://api.slack.com/apps and select your existing app.
Verify that all the permissions below are configured.

### 1-2. OAuth & Permissions (Bot Token Scopes)

Navigate to **Sidebar → OAuth & Permissions → Scopes → Bot Token Scopes** and add these 7 scopes:

| Scope | Purpose |
|-------|---------|
| `chat:write` | Send classification cards, digests, and reports |
| `reactions:write` | Add 🔴🟡🟢 emoji reactions |
| `reactions:read` | Remove existing reactions during reclassification |
| `channels:history` | Read public channel messages (classification targets) |
| `groups:history` | Read private channel messages (if needed) |
| `users:read` | Display the name of the person who reclassified |
| `commands` | `/notice-config` slash command |

> ⚠️ After adding scopes, you **must click "Reinstall to Workspace"** for changes to take effect.

### 1-3. Event Subscriptions

**Sidebar → Event Subscriptions**

1. **Enable Events** → On
2. **Request URL** → `https://{railway-domain}/slack/events`
   (You'll get the URL after Railway deployment — leave blank for now)
3. Under **Subscribe to bot events**, add:
   - `message.channels` — Receive public channel messages
   - `message.groups` — Add this to support private channels

### 1-4. Interactivity & Shortcuts

**Sidebar → Interactivity & Shortcuts**

1. **Interactivity** → On
2. **Request URL** → `https://{railway-domain}/slack/events`
   (Same URL as Event Subscriptions)

> Without this setting, reclassification buttons and the /notice-config modal will not work.

### 1-5. Slash Commands

**Sidebar → Slash Commands → Create New Command**

| Field | Value |
|-------|-------|
| Command | `/notice-config` |
| Request URL | `https://{railway-domain}/slack/events` |
| Short Description | Notice bot channel settings |

### 1-6. Note Your Tokens

After setup, note down these two values:

- **Bot User OAuth Token** (OAuth & Permissions page)
  → Starts with `xoxb-`
- **Signing Secret** (Basic Information → App Credentials)
  → 32-character hex string

---

## 2. Railway Deployment

### 2-1. Prepare GitHub Repository

Create a project folder locally and arrange the files:

```
notice-bot/
├── bot.py
├── db.py
├── migrate_json_to_sqlite.py
├── Dockerfile
├── Procfile
├── requirements.txt
├── .gitignore
├── LICENSE
└── README.md
```

Push to GitHub:

```bash
cd notice-bot
git init
git add .
git commit -m "v4.0: Notice classification bot initial deployment"
git remote add origin https://github.com/{your-username}/{repo-name}.git
git push -u origin main
```

### 2-2. Create Railway Project

1. Go to https://railway.app/dashboard
2. **New Project** → Select **Deploy from GitHub repo**
3. Connect your repository (GitHub account linking required on first use)
4. Select the repository — build will start automatically

### 2-3. Add Volume (Required!)

A Volume is required for the SQLite file to persist across redeployments.

1. Click on the project service
2. Go to the **Settings** tab
3. Scroll down to **Volumes** → **Add Volume**
4. **Mount Path**: `/data`
5. Save

> ⚠️ Without a Volume, all settings and data will be reset on every redeployment.

### 2-4. Set Environment Variables

In the service's **Variables** tab, add these 4 variables:

| Variable | Value | Description |
|----------|-------|-------------|
| `SLACK_BOT_TOKEN` | `xoxb-...` | Bot Token from step 1-6 |
| `SLACK_SIGNING_SECRET` | `abc123...` | Signing Secret from step 1-6 |
| `ANTHROPIC_API_KEY` | `sk-ant-...` | Anthropic API key |
| `DB_PATH` | `/data/notice_bot.db` | Volume mount path |

Optional environment variables (defaults provided):

| Variable | Default | Description |
|----------|---------|-------------|
| `MODEL_STAGE1` | `claude-haiku-4-5-20251001` | Stage-1 classification model |
| `MODEL_STAGE2` | `claude-sonnet-4-6` | Stage-2 verification model |

> 💡 To save costs, you can change MODEL_STAGE2 to Haiku as well, but verification accuracy will decrease.

### 2-5. Confirm Domain

After deployment is complete:

1. Service → **Settings** tab
2. **Networking** → **Public Networking** → **Generate Domain**
3. A URL in the format `https://xxxxx.up.railway.app` will be generated

Note down this URL.

---

## 3. Connecting Slack ↔ Railway

Once you have the Railway domain, go back to Slack App settings and fill in the URLs.

Enter the same URL in all 3 locations:

| Setting Location | URL |
|-----------------|-----|
| Event Subscriptions → Request URL | `https://xxxxx.up.railway.app/slack/events` |
| Interactivity → Request URL | `https://xxxxx.up.railway.app/slack/events` |
| Slash Commands → /notice-config | `https://xxxxx.up.railway.app/slack/events` |

When you enter the Request URL in Event Subscriptions, Slack will automatically send a challenge request.
If "Verified ✓" appears, you're all set.

> If verification fails, check the Railway logs for errors.

### 3-1. Invite the Bot to a Channel

In the channel where you want classification:

```
/invite @botname
```

Or: Channel settings → Integrations → Apps → Add bot

---

## 4. Verification

### 4-1. Health Check

In your browser:
```
https://xxxxx.up.railway.app/health
```

Expected response:
```json
{"status": "ok", "configured_channels": 0}
```

### 4-2. First Classification Test

Send messages of 10+ characters in a channel where the bot has been invited:

- RED test: `URGENT: Security patch must be applied by tomorrow. Accounts will be locked if not applied.`
- YELLOW test: `Starting next Monday, the office parking zones will be reassigned. Please check.`
- GREEN test: `This Friday there will be a barista event at the company cafe.`

If 🔴/🟡/🟢 reactions appear on each message, it's working.

### 4-3. Channel Settings Test

In any channel:
```
/notice-config
```

If a modal appears, try adjusting the settings.

### 4-4. Manual Digest & Report Test

```bash
# Send GREEN digest immediately
curl -X POST https://xxxxx.up.railway.app/digest/now

# Send weekly report immediately
curl -X POST https://xxxxx.up.railway.app/report/now
```

---

## 5. Troubleshooting

### "Verified" doesn't appear

- Confirm the Railway service is deployed successfully (check Deployments tab for Active status)
- Confirm a Public Domain has been generated
- Confirm the URL ends with exactly `/slack/events`

### Reactions appear but no card is posted

- Check that `chat:write` scope is set
- Confirm the bot has been invited to the channel

### "not_in_channel" error

- Invite the bot to the channel with `/invite @botname`

### Reclassification buttons don't work

- Check that Interactivity is enabled
- Verify the Interactivity Request URL is correct

### Railway build failure

- Confirm Dockerfile exists
- Verify requirements.txt is valid
- Check Railway logs for error messages

### API cost concerns

Rough limits based on a $4 budget:
- Haiku stage-1 only: ~4,000+ classifications
- With Sonnet stage-2 verification: ~400 (if ~10% of total go to stage-2)
- At ~20 messages/day, usable for 2–3 weeks

Lowering the threshold (to 0.70) reduces stage-2 verifications and saves costs.
Select "Low — 70%" in `/notice-config`.

### Verify Railway Volume

In Railway Shell:
```bash
ls -la /data/
# If notice_bot.db exists, the volume is working
```

---

## 📎 Reference: Modified Files

| File | Changes |
|------|---------|
| `bot.py` | Removed debug prints, cleaned up duplicate imports |
| `Dockerfile` | Newly created (Python 3.12-slim based) |

All other files (db.py, requirements.txt, etc.) are used as-is.
