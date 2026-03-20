"""
Notice Classification Bot v4.0 — SQLite Persistence + Bug Fixes
─────────────────────────────────────────────
With respect to the developers whose code helped AI learn.
This code was written with the assistance of Anthropic Claude Opus.
─────────────────────────────────────────────
v3.1 → v4.0 Changelog:

  [BREAKING] In-memory → SQLite migration
    - channel_configs : JSON file → channel_configs table
    - green_buffer    : dict      → green_buffer table
    - stats           : dict      → classification_stats table
    - New: classification_log audit log table

  [BUG FIX] Reclassification reaction target mismatch
    - Include original message_ts in button value for correct emoji replacement
  [BUG FIX] Prevent button value exceeding 2,000 characters
    - Store only channel + message_ts instead of original text; re-fetch in handler
  [BUG FIX] Threshold label inversion
    - Corrected: 0.95 = High (more stage-2 checks), 0.70 = Low (fewer stage-2 checks)
  [BUG FIX] send_green_digest ignoring per-channel digest_hour
    - Now only sends to channels matching the current execution hour
  [BUG FIX] send_weekly_report stats data race
    - Atomic processing via DB UPSERT/SUM, race condition eliminated
  [BUG FIX] Prevent sending report for channels with zero classifications
    - Channels with 0 classifications are skipped

  [REFACTOR] Global state removal
    - All threading locks removed (DB handles concurrency)
    - Global variables replaced with db module function calls

Environment Variables (new):
  DB_PATH  — SQLite file path (default: /data/notice_bot.db)
"""
import os, json, re, time, logging
from datetime import date
from dotenv import load_dotenv

import anthropic
from apscheduler.schedulers.background import BackgroundScheduler
from fastapi import FastAPI, Request
from slack_bolt import App
from slack_bolt.adapter.fastapi import SlackRequestHandler

import db  # ← SQLite data layer

load_dotenv()
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

# ── Client initialization ─────────────────────────
claude  = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
bolt    = App(token=os.environ["SLACK_BOT_TOKEN"],
              signing_secret=os.environ["SLACK_SIGNING_SECRET"])
handler = SlackRequestHandler(bolt)
api     = FastAPI()

# ── Constants ─────────────────────────────────────
MODEL_STAGE1 = os.getenv("MODEL_STAGE1", "claude-haiku-4-5-20251001")
MODEL_STAGE2 = os.getenv("MODEL_STAGE2", "claude-sonnet-4-6")

DEFAULT_CONFIDENCE_THRESHOLD = 0.85
DEFAULT_DIGEST_HOUR          = 18
DEFAULT_RED_MENTION          = "here"

EMOJI  = {"RED": "red_circle", "YELLOW": "large_yellow_circle", "GREEN": "large_green_circle"}
LABEL  = {"RED": "🔴 Immediate Action Required", "YELLOW": "🟡 Review Today", "GREEN": "🟢 Weekly Digest"}
COLOR  = {"RED": "#E53E3E", "YELLOW": "#D69E2E", "GREEN": "#38A169"}

# ── DB initialization (once at app start) ─────────
db.init_db()


# ── Prompts ──────────────────────────────────────
STAGE1_SYSTEM = """You are an expert at classifying internal company notices. Respond in JSON only.

■ RED (Immediate Action) — Assign RED only when one or more of the following apply:
  · A mandatory action with an explicit deadline within 24 hours or already past
  · An urgent matter involving potential legal or regulatory violations
  · An ongoing or imminent security incident (ransomware, phishing attack, data breach, etc.)
  · A document requiring immediate signature or approval (failure to act causes legal/financial loss)
  · A critical emergency causing business disruption, such as a full system outage

■ YELLOW (Review Today) — Important but no immediate action needed:
  · Work instructions with a deadline between 24 hours and 7 days
  · Preventive security notices such as regular security training, password changes, or software update recommendations
  · Scheduled system maintenance, schedule changes, or personnel announcements
  · Security measures with ample lead time, such as VPN/security solution updates
  · Informational legal notices such as privacy policy revision announcements

■ GREEN (For Reference) — No immediate review needed:
  · General company information, welfare/event/club announcements, cultural news
  · Optional participation announcements with deadlines beyond 7 days or no deadline
  · Reference security information such as security newsletters, security tips, or external trend sharing

⚠️ Classification Principles:
  · Do NOT assign RED based solely on the keyword "security." The key criteria are "time urgency" and "whether failure to act causes actual harm."
  · Regular/recurring security notices generally fall under YELLOW or GREEN.

emoji field: A single emoji that best represents the notice content (e.g., 📅 🔒 💻 🏢 🎉 ⚠️ 📢)

Response format (strictly this format only):
{"grade":"RED","confidence":0.95,"reason":"Classification rationale","emoji":"⚠️"}"""

STAGE2_SYSTEM = """You are an expert at verifying notice classifications.

⚠️ Important: A stage-1 analysis may be provided below for reference, but you must make an independent judgment based solely on the original text.
If your conclusion differs from the stage-1 analysis, prioritize your own judgment.

■ RED (Immediate Action) — Assign RED only when one or more of the following apply:
  · A mandatory action with an explicit deadline within 24 hours or already past
  · An urgent matter involving potential legal or regulatory violations
  · An ongoing or imminent security incident (ransomware, phishing attack, data breach, etc.)
  · A document requiring immediate signature or approval (failure to act causes legal/financial loss)
  · A critical emergency causing business disruption, such as a full system outage

■ YELLOW (Review Today) — Important but no immediate action needed:
  · Work instructions with a deadline between 24 hours and 7 days
  · Preventive security notices such as regular security training, password changes, or software update recommendations
  · Scheduled system maintenance, schedule changes, or personnel announcements
  · Security measures with ample lead time, such as VPN/security solution updates
  · Informational legal notices such as privacy policy revision announcements

■ GREEN (For Reference) — No immediate review needed:
  · General company information, welfare/event/club announcements, cultural news
  · Optional participation announcements with deadlines beyond 7 days or no deadline
  · Reference security information such as security newsletters, security tips, or external trend sharing

⚠️ Classification Principles:
  · Do NOT assign RED based solely on the keyword "security." The key criteria are "time urgency" and "whether failure to act causes actual harm."
  · Regular/recurring security notices generally fall under YELLOW or GREEN.
  · Even if the stage-1 analysis assigned RED, reclassify as YELLOW or GREEN if the above criteria are not met.

emoji field: A single emoji that best represents the notice content (e.g., 📅 🔒 💻 🏢 🎉 ⚠️ 📢)

Response format (strictly this format only):
{"grade":"RED","confidence":0.95,"reason":"Classification rationale","emoji":"⚠️","overridden":false,"override_reason":null}"""


# ── AI Classification Pipeline ────────────────────

def extract_json(raw: str) -> dict:
    """Safely extract a JSON object from LLM response (depth-counting)."""
    raw = re.sub(r"```(?:json)?", "", raw).strip()

    depth = 0
    start = None
    for i, ch in enumerate(raw):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                candidate = raw[start : i + 1]
                try:
                    return json.loads(candidate)
                except json.JSONDecodeError:
                    start = None

    raise ValueError(f"No valid JSON object found: {raw[:200]}")


def call_llm(model: str, system: str, content: str) -> tuple[dict, int]:
    t0   = time.monotonic()
    resp = claude.messages.create(
        model=model, max_tokens=300, system=system,
        messages=[{"role": "user", "content": content}],
    )
    ms  = int((time.monotonic() - t0) * 1000)
    raw = resp.content[0].text.strip()
    return extract_json(raw), ms


def classify(text: str, channel: str = "") -> dict:
    cfg       = db.get_channel_config(channel) if channel else db.DEFAULT_CONFIG.copy()
    threshold = cfg["threshold"]

    notice   = f"Notice content:\n{text}"
    r1, l1   = call_llm(MODEL_STAGE1, STAGE1_SYSTEM, notice)
    logger.info(f"Stage 1: {r1['grade']} ({r1['confidence']:.2f}) {l1}ms")

    needs_verify = r1["grade"] == "RED" or r1["confidence"] < threshold
    if not needs_verify:
        return {
            "grade":       r1["grade"],
            "reason":      r1["reason"],
            "emoji":       r1.get("emoji", "📢"),
            "stage2_used": False,
        }

    prompt2  = (
        f"{notice}\n\n---\n"
        f"Stage-1 analysis reference (confidence {r1['confidence']:.0%}): {r1['reason']}\n"
        f"※ Regardless of the above reference, make an independent judgment based on the original text."
    )
    r2, l2   = call_llm(MODEL_STAGE2, STAGE2_SYSTEM, prompt2)
    logger.info(
        f"Stage 2: {r2['grade']} ({r2['confidence']:.2f}) {l2}ms"
        + (" <- overridden" if r2.get("overridden") else "")
    )
    return {
        "grade":           r2["grade"],
        "reason":          r2["reason"],
        "emoji":           r2.get("emoji", r1.get("emoji", "📢")),
        "stage2_used":     True,
        "overridden":      r2.get("overridden", False),
        "override_reason": r2.get("override_reason"),
    }


# ── Block Kit Card ────────────────────────────────
GRADE_ORDER = ["RED", "YELLOW", "GREEN"]


def build_card(
    grade: str,
    result: dict,
    text: str,
    *,
    channel: str = "",
    original_ts: str = "",
    reclassified_by: str = None,
) -> list:
    preview    = text[:80] + ("..." if len(text) > 80 else "")
    stage_info = "⚡ Stage-2 AI verification complete" if result.get("stage2_used") else "✓ Stage-1 high-confidence pass"
    if result.get("overridden"):
        stage_info += " (grade modified)"

    grade_emoji = {"RED": "🚨", "YELLOW": "📌", "GREEN": "📗"}.get(grade, "")
    ai_emoji    = result.get("emoji", "")
    title_text  = f"{grade_emoji} {ai_emoji}  {LABEL[grade]}"

    blocks = [
        {"type": "divider"},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{title_text}*"}},
        {"type": "section", "text": {"type": "mrkdwn", "text": f"_{preview}_"}},
        {"type": "context", "elements": [
            {"type": "mrkdwn", "text": f"📋 {result['reason']}"},
            {"type": "mrkdwn", "text": stage_info},
        ]},
    ]

    if reclassified_by:
        blocks.append({
            "type": "context", "elements": [
                {"type": "mrkdwn", "text": f"🔄 Grade changed by *{reclassified_by}*"}
            ]
        })

    current_idx = GRADE_ORDER.index(grade)
    buttons = []
    btn_payload_base = {
        "channel": channel,
        "original_ts": original_ts,
        "current": grade,
    }

    if current_idx > 0:
        higher = GRADE_ORDER[current_idx - 1]
        buttons.append({
            "type": "button",
            "text": {"type": "plain_text", "text": f"⬆️ Change to {LABEL[higher]}"},
            "action_id": "reclassify_up",
            "style": "danger",
            "value": json.dumps({**btn_payload_base, "target": higher}),
        })

    if current_idx < len(GRADE_ORDER) - 1:
        lower = GRADE_ORDER[current_idx + 1]
        buttons.append({
            "type": "button",
            "text": {"type": "plain_text", "text": f"⬇️ Change to {LABEL[lower]}"},
            "action_id": "reclassify_down",
            "value": json.dumps({**btn_payload_base, "target": lower}),
        })

    if buttons:
        blocks.append({"type": "actions", "elements": buttons})

    blocks.append({"type": "divider"})
    return blocks


# ── Reclassification Button Action Handler ───────

def _handle_reclassify(body, client, action_id):
    action  = next(a for a in body["actions"] if a["action_id"] == action_id)
    payload = json.loads(action["value"])

    target      = payload["target"]
    current     = payload["current"]
    channel     = payload["channel"]
    original_ts = payload["original_ts"]
    msg_ts      = body["container"]["message_ts"]
    user_id     = body["user"]["id"]

    admin_users = db.get_channel_config(channel).get("admin_users", [])
    if admin_users and user_id not in admin_users:
        client.chat_postEphemeral(
            channel=channel, user=user_id,
            text="⛔ You do not have permission to change the grade. Please contact a channel admin.",
        )
        return

    text = ""
    try:
        history = client.conversations_history(
            channel=channel, latest=original_ts,
            inclusive=True, limit=1,
        )
        if history["messages"]:
            text = history["messages"][0].get("text", "")
    except Exception as e:
        logger.warning(f"Failed to retrieve original message: {e}")

    try:
        user_info = client.users_info(user=user_id)
        user_name = (
            user_info["user"]["profile"].get("display_name")
            or user_info["user"]["real_name"]
            or "Unknown"
        )
    except Exception:
        user_name = "Unknown"

    result = {
        "reason":      f"Manual reclassification by '{user_name}' ({current} → {target})",
        "stage2_used": False,
        "overridden":  True,
    }

    try:
        new_blocks = build_card(
            target, result, text,
            channel=channel, original_ts=original_ts,
            reclassified_by=user_name,
        )
        client.chat_update(
            channel=channel, ts=msg_ts,
            text=LABEL[target],
            blocks=new_blocks,
            attachments=[{"color": COLOR[target], "fallback": LABEL[target]}],
        )
    except Exception as e:
        logger.error(f"Failed to update reclassification message: {e}")

    try:
        client.reactions_remove(channel=channel, timestamp=original_ts, name=EMOJI[current])
    except Exception:
        pass
    try:
        client.reactions_add(channel=channel, timestamp=original_ts, name=EMOJI[target])
    except Exception:
        pass

    db.adjust_stat(channel, current, target)
    db.insert_log(
        channel=channel, message_ts=original_ts, text=text,
        grade=target, reason=result["reason"],
        reclassified_by=user_name,
    )
    logger.info(f"Reclassified: {current} → {target} by {user_name} ({channel})")


@bolt.action("reclassify_up")
def handle_reclassify_up(ack, body, client):
    ack()
    _handle_reclassify(body, client, "reclassify_up")


@bolt.action("reclassify_down")
def handle_reclassify_down(ack, body, client):
    ack()
    _handle_reclassify(body, client, "reclassify_down")


# ── Scheduled Tasks ───────────────────────────────

def send_green_digest(target_hour: int = None, target_channel: str = None):
    if target_channel:
        snapshot = db.pop_green_items(channel=target_channel)
    elif target_hour is not None:
        channels = db.get_channels_by_digest_hour(target_hour)
        if target_hour == DEFAULT_DIGEST_HOUR:
            snapshot = db.pop_green_items()
            restore = {
                ch: items for ch, items in snapshot.items()
                if ch not in channels
                and db.get_channel_config(ch)["digest_hour"] != DEFAULT_DIGEST_HOUR
            }
            for ch, items in restore.items():
                db.restore_green_items(ch, items)
                del snapshot[ch]
        else:
            snapshot = {}
            for ch in channels:
                ch_items = db.pop_green_items(channel=ch)
                snapshot.update(ch_items)
    else:
        snapshot = db.pop_green_items()

    if not snapshot:
        return

    slack_client = bolt.client
    today        = date.today().strftime("%m/%d")

    for channel, items in snapshot.items():
        if not items:
            continue
        try:
            lines  = "\n".join(f"• {reason}  ({text[:40]}...)" for text, reason, _ in items)
            blocks = [
                {"type": "header", "text": {"type": "plain_text",
                    "text": f"🟢 {today} GREEN Notice Summary ({len(items)} items)"}},
                {"type": "section", "text": {"type": "mrkdwn", "text": lines}},
                {"type": "context", "elements": [
                    {"type": "mrkdwn", "text": "Low-priority notice digest"}
                ]},
            ]
            slack_client.chat_postMessage(
                channel=channel,
                text=f"🟢 {today} GREEN Notice Summary",
                blocks=blocks,
            )
        except Exception as e:
            logger.error(f"Failed to send GREEN digest ({channel}): {e}")
            db.restore_green_items(channel, items)


def send_weekly_report():
    weekly = db.get_weekly_stats()
    if not weekly:
        return

    slack_client = bolt.client

    for channel, totals in weekly.items():
        r = totals.get("RED", 0)
        y = totals.get("YELLOW", 0)
        g = totals.get("GREEN", 0)
        grand = r + y + g
        if grand == 0:
            continue

        try:
            blocks = [
                {"type": "header", "text": {"type": "plain_text", "text": "📊 Weekly Notice Classification Report"}},
                {"type": "section", "text": {"type": "mrkdwn", "text":
                    f"*{grand} notices classified in the last 7 days*\n"
                    f"🔴 RED: *{r}* ({r/grand*100:.0f}%)\n"
                    f"🟡 YELLOW: *{y}* ({y/grand*100:.0f}%)\n"
                    f"🟢 GREEN: *{g}* ({g/grand*100:.0f}%)"
                }},
            ]
            slack_client.chat_postMessage(
                channel=channel,
                text="📊 Weekly Notice Classification Report",
                blocks=blocks,
            )
        except Exception as e:
            logger.error(f"Failed to send weekly report ({channel}): {e}")

    deleted = db.delete_old_stats(days=30)
    if deleted:
        logger.info(f"Cleaned up {deleted} old stat records")


# ── Scheduler initialization ──────────────────────
scheduler = BackgroundScheduler(timezone="UTC")
scheduler.add_job(
    send_green_digest, "cron",
    hour=DEFAULT_DIGEST_HOUR, minute=0,
    id=f"digest_{DEFAULT_DIGEST_HOUR}",
    kwargs={"target_hour": DEFAULT_DIGEST_HOUR},
)
scheduler.add_job(send_weekly_report, "cron", day_of_week="mon", hour=9, minute=0)
scheduler.start()


def _reschedule_digest():
    hours: set[int] = {DEFAULT_DIGEST_HOUR}
    hours.update(db.get_all_digest_hours())

    for job in scheduler.get_jobs():
        if job.id.startswith("digest_"):
            scheduler.remove_job(job.id)

    for h in hours:
        scheduler.add_job(
            send_green_digest, "cron",
            hour=h, minute=0,
            id=f"digest_{h}",
            replace_existing=True,
            kwargs={"target_hour": h},
        )
    logger.info(f"Digest schedule updated: {sorted(hours)}h")


# ── Slash Command: /notice-config ─────────────────

def _threshold_option(value: float) -> dict:
    label_map = {
        0.70: "Low — Stage-2 if below 70%",
        0.85: "Default — Stage-2 if below 85%",
        0.95: "High — Stage-2 if below 95%",
    }
    label = label_map.get(value, f"Custom ({value})")
    return {"text": {"type": "plain_text", "text": label}, "value": str(value)}


def _mention_option(value: str) -> dict:
    label_map = {
        "here":    "@here (online members)",
        "channel": "@channel (all members)",
        "none":    "No mention",
    }
    label = label_map.get(value, value)
    return {"text": {"type": "plain_text", "text": label}, "value": value}


@bolt.command("/notice-config")
def handle_config_command(ack, body, client):
    ack()
    channel = body["channel_id"]
    cfg     = db.get_channel_config(channel)

    client.views_open(
        trigger_id=body["trigger_id"],
        view={
            "type":             "modal",
            "callback_id":      "notice_config_modal",
            "private_metadata": channel,
            "title":  {"type": "plain_text", "text": "Notice Bot Settings"},
            "submit": {"type": "plain_text", "text": "Save"},
            "close":  {"type": "plain_text", "text": "Cancel"},
            "blocks": [
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": f"*<#{channel}> Channel Settings*"},
                },
                {"type": "divider"},
                {
                    "type":     "input",
                    "block_id": "threshold_block",
                    "label":    {"type": "plain_text", "text": "🎯 Stage-2 Verification Sensitivity"},
                    "hint":     {"type": "plain_text",
                                 "text": "Higher values mean more notices go through stage-2 AI verification."},
                    "element": {
                        "type":           "static_select",
                        "action_id":      "threshold_select",
                        "initial_option": _threshold_option(cfg["threshold"]),
                        "options": [
                            _threshold_option(0.70),
                            _threshold_option(0.85),
                            _threshold_option(0.95),
                        ],
                    },
                },
                {
                    "type":     "input",
                    "block_id": "digest_hour_block",
                    "label":    {"type": "plain_text", "text": "🕐 GREEN Digest Send Time"},
                    "hint":     {"type": "plain_text", "text": "Integer between 0–23. Example: 18 → sends at 6:00 PM"},
                    "element": {
                        "type":          "plain_text_input",
                        "action_id":     "digest_hour_input",
                        "initial_value": str(cfg["digest_hour"]),
                        "placeholder":   {"type": "plain_text", "text": "18"},
                    },
                },
                {
                    "type":     "input",
                    "block_id": "red_mention_block",
                    "label":    {"type": "plain_text", "text": "🔔 RED Notice Mention Style"},
                    "element": {
                        "type":           "static_select",
                        "action_id":      "red_mention_select",
                        "initial_option": _mention_option(cfg["red_mention"]),
                        "options": [
                            _mention_option("here"),
                            _mention_option("channel"),
                            _mention_option("none"),
                        ],
                    },
                },
                {
                    "type":     "input",
                    "block_id": "admin_users_block",
                    "label":    {"type": "plain_text", "text": "🔑 Reclassification Allowed User IDs"},
                    "hint":     {"type": "plain_text",
                                 "text": "Comma-separated Slack user IDs. Example: U12345678, U87654321  |  Leave empty to allow everyone"},
                    "optional": True,
                    "element": {
                        "type":          "plain_text_input",
                        "action_id":     "admin_users_input",
                        "initial_value": ", ".join(cfg.get("admin_users", [])),
                        "placeholder":   {"type": "plain_text", "text": "U12345678, U87654321"},
                    },
                },
            ],
        },
    )


@bolt.view("notice_config_modal")
def handle_config_submit(ack, body, view, client):
    channel = view["private_metadata"]
    values  = view["state"]["values"]

    threshold   = float(
        values["threshold_block"]["threshold_select"]["selected_option"]["value"]
    )
    digest_str  = values["digest_hour_block"]["digest_hour_input"]["value"].strip()
    red_mention = values["red_mention_block"]["red_mention_select"]["selected_option"]["value"]
    admin_raw   = (values["admin_users_block"]["admin_users_input"].get("value") or "").strip()
    admin_users = [uid.strip() for uid in admin_raw.split(",") if uid.strip()]

    if not digest_str.isdigit() or not (0 <= int(digest_str) <= 23):
        ack(response_action="errors", errors={
            "digest_hour_block": "Please enter a number between 0 and 23."
        })
        return

    ack()
    digest_hour = int(digest_str)

    db.update_channel_config(channel, {
        "threshold":   threshold,
        "digest_hour": digest_hour,
        "red_mention": red_mention,
        "admin_users": admin_users,
    })
    _reschedule_digest()

    admin_info = ", ".join(f"`{u}`" for u in admin_users) if admin_users else "Everyone allowed"
    client.chat_postMessage(
        channel=channel,
        text=(
            f"✅ Settings saved.\n"
            f"• Stage-2 verification sensitivity: `{threshold}`\n"
            f"• GREEN digest schedule: daily at `{digest_hour:02d}:00`\n"
            f"• RED mention style: `{red_mention}`\n"
            f"• Reclassification allowed: {admin_info}"
        ),
    )


# ── Slack Event Handler ───────────────────────────
@bolt.event("message")
def handle_message(event, client):
    if event.get("bot_id") or event.get("subtype"):
        return

    text    = event.get("text", "").strip()
    channel = event["channel"]
    ts      = event["ts"]

    if len(text) < 10:
        return

    try:
        result = classify(text, channel=channel)
        grade  = result["grade"]

        db.increment_stat(channel, grade)
        db.insert_log(
            channel=channel, message_ts=ts, text=text,
            grade=grade, reason=result["reason"],
            emoji=result.get("emoji", ""),
            stage2_used=result.get("stage2_used", False),
            overridden=result.get("overridden", False),
            override_reason=result.get("override_reason"),
        )

        try:
            client.reactions_add(channel=channel, timestamp=ts, name=EMOJI[grade])
        except Exception as e:
            logger.warning(f"Failed to add reaction (ignored): {e}")

        cfg         = db.get_channel_config(channel)
        mention_tag = {
            "here":    "<!here> ",
            "channel": "<!channel> ",
            "none":    "",
        }.get(cfg["red_mention"], "<!here> ")

        if grade == "GREEN":
            db.add_green_item(channel, text, result["reason"], ts)

        elif grade == "YELLOW":
            client.chat_postMessage(
                channel=channel, thread_ts=ts,
                text=LABEL[grade],
                blocks=build_card(grade, result, text, channel=channel, original_ts=ts),
                attachments=[{"color": COLOR[grade], "fallback": LABEL[grade]}],
            )

        elif grade == "RED":
            client.chat_postMessage(
                channel=channel, thread_ts=ts,
                text=f"{mention_tag}{LABEL[grade]}",
                blocks=[
                    {"type": "section", "text": {
                        "type": "mrkdwn",
                        "text": f"{mention_tag}*{LABEL[grade]}*",
                    }},
                    *build_card(grade, result, text, channel=channel, original_ts=ts)[1:],
                ],
                attachments=[{"color": COLOR[grade], "fallback": LABEL[grade]}],
            )

            admin_users = cfg.get("admin_users", [])
            if admin_users:
                preview = text[:60] + ("..." if len(text) > 60 else "")
                for admin_id in admin_users:
                    try:
                        client.chat_postMessage(
                            channel=admin_id,
                            text=(
                                f"🚨 *RED Notice Alert* — <#{channel}>\n"
                                f"_{preview}_"
                            ),
                        )
                    except Exception as e:
                        logger.warning(f"Failed to send admin DM ({admin_id}): {e}")

    except Exception as e:
        logger.error(f"Classification failed: {e}", exc_info=True)
        try:
            client.reactions_add(channel=channel, timestamp=ts, name="warning")
        except Exception:
            pass


# ── FastAPI Routes ────────────────────────────────
@api.post("/slack/events")
async def slack_events(req: Request):
    return await handler.handle(req)


@api.get("/health")
def health():
    return {
        "status": "ok",
        "configured_channels": db.get_configured_channel_count(),
    }


@api.get("/config/{channel_id}")
def get_config(channel_id: str):
    return db.get_channel_config(channel_id)


@api.post("/digest/now")
def trigger_digest():
    send_green_digest()
    return {"status": "sent"}


@api.post("/report/now")
def trigger_report():
    send_weekly_report()
    return {"status": "sent"}
