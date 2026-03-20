"""
migrate_json_to_sqlite.py
─────────────────────────────────────────────
Migration script: existing channel_configs.json → SQLite.

Usage:
  python migrate_json_to_sqlite.py

Or specify the JSON file path directly:
  python migrate_json_to_sqlite.py /path/to/channel_configs.json

For Railway deployments, run this once after deployment.
If the same channel_id already exists in the DB, it will be overwritten with the JSON values.
"""

import sys, json, os

# Assumes execution from the same directory as db.py
import db


def migrate(json_path: str) -> None:
    if not os.path.exists(json_path):
        print(f"❌ File not found: {json_path}")
        sys.exit(1)

    with open(json_path, encoding="utf-8") as f:
        configs = json.load(f)

    if not configs:
        print("⚠️  JSON file is empty. No data to migrate.")
        return

    # Initialize DB (create tables)
    db.init_db()

    migrated = 0
    for channel_id, cfg in configs.items():
        db.update_channel_config(channel_id, {
            "threshold":   cfg.get("threshold", 0.85),
            "digest_hour": cfg.get("digest_hour", 18),
            "red_mention": cfg.get("red_mention", "here"),
            "admin_users": cfg.get("admin_users", []),
        })
        migrated += 1
        print(f"  ✅ {channel_id} — threshold={cfg.get('threshold')}, "
              f"digest_hour={cfg.get('digest_hour')}, "
              f"red_mention={cfg.get('red_mention')}")

    print(f"\n🎉 Migration complete: {migrated} channel configs saved to SQLite.")
    print(f"   DB path: {db.DB_PATH}")
    print(f"\n💡 You can back up and delete the old channel_configs.json file.")


if __name__ == "__main__":
    json_path = sys.argv[1] if len(sys.argv) > 1 else "channel_configs.json"
    print(f"📦 Starting migration: {json_path} → SQLite")
    print(f"   DB path: {db.DB_PATH}")
    print()
    migrate(json_path)
