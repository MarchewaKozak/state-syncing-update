import json
import os
import smtplib
from datetime import datetime, timezone
from email.message import EmailMessage
from zoneinfo import ZoneInfo
import requests

DATA_DIR = os.environ.get("DATA_DIR", ".")
API_URL = os.environ["API_URL"]
HEADERS = json.loads(os.environ["API_HEADERS"])
PAYLOAD = json.loads(os.environ["API_PAYLOAD"])
LIST_KEY = os.environ.get("LIST_KEY", "items")
MAP_CFG = json.loads(os.environ["FIELD_MAP"])
LABELS = json.loads(os.environ["FIELD_LABELS"])
ALERT_TITLE = os.environ.get("ALERT_TITLE", "STATE UPDATE ALERT")
LOCAL_TZ = ZoneInfo(os.environ.get("LOCAL_TZ", "UTC"))

BASELINE_FILE = os.path.join(DATA_DIR, "state.json")
ALERTS_DIR = os.path.join(DATA_DIR, "alerts")
LATEST_FILE = os.path.join(ALERTS_DIR, "latest.txt")

def get_path(obj, path, default="N/A"):
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur

resp = requests.post(API_URL, headers=HEADERS, json=PAYLOAD, timeout=15)
resp.raise_for_status()
items = resp.json().get(LIST_KEY, [])

if os.path.exists(BASELINE_FILE):
    with open(BASELINE_FILE, "r", encoding="utf-8") as f:
        known = json.load(f)
else:
    known = {}

now_utc = datetime.now(timezone.utc)
now_local = now_utc.astimezone(LOCAL_TZ)
timestamp_iso = now_utc.isoformat()
timestamp_display = (
    f"{now_local.strftime('%d %b %Y, %H:%M %Z')} "
    f"({now_utc.strftime('%H:%M UTC')})"
)
timestamp_slug = now_local.strftime("%Y-%m-%d_%H-%M-%S")

new_items = []
for p in items:
    pid = get_path(p, MAP_CFG["id"], None)
    if pid and pid not in known:
        raw_types = get_path(p, MAP_CFG["k4"], [])
        pretty_types = (
            ", ".join(t.replace("_", " ").title() for t in raw_types)
            if isinstance(raw_types, list) and raw_types
            else "None"
        )
        new_items.append(
            {
                "id": pid,
                "name": get_path(p, MAP_CFG["name"], "Unnamed"),
                "k1": get_path(p, MAP_CFG["k1"]),
                "k2": get_path(p, MAP_CFG["k2"]),
                "k3a": get_path(p, MAP_CFG["k3a"]),
                "k3b": get_path(p, MAP_CFG["k3b"]),
                "k4": pretty_types,
            }
        )

if new_items:
    os.makedirs(ALERTS_DIR, exist_ok=True)
    archive_path = os.path.join(ALERTS_DIR, f"{timestamp_slug}.txt")

    if os.path.exists(LATEST_FILE):
        old_target = known.get("_last_archive")
        if not old_target or os.path.exists(old_target):
            old_target = os.path.join(ALERTS_DIR, f"archived_{timestamp_slug}.txt")
        os.rename(LATEST_FILE, old_target)

    divider = "-" * 40
    lines = [
        ALERT_TITLE,
        f"Detected: {timestamp_display}",
        f"New entries found: {len(new_items)}",
        "",
    ]

    for i, r in enumerate(new_items, start=1):
        lines.extend(
            [
                divider,
                f"{i}. {r['name']}",
                divider,
                f"{LABELS['k1']}: {r['k1']}",
                f"{LABELS['k2']}: {r['k2']}",
                f"{LABELS['k3']}: {r['k3a']}, {r['k3b']}",
                f"{LABELS['k4']}: {r['k4']}",
                f"{LABELS['id']}: {r['id']}",
                "",
            ]
        )
        known[r["id"]] = {
            "name": r["name"],
            "first_seen_utc": timestamp_iso,
            "data": {"a": r["k3a"], "b": r["k3b"]},
            "ref": r["k1"],
            "alert_file": archive_path,
        }

    report_text = "\n".join(lines).rstrip() + "\n"
    with open(LATEST_FILE, "w", encoding="utf-8") as f:
        f.write(report_text)

    known["_last_archive"] = archive_path
    with open(BASELINE_FILE, "w", encoding="utf-8") as f:
        json.dump(known, f, indent=2, ensure_ascii=False)

    summary_lines = "\n".join(f"- {r['name']} — {r['k1']}" for r in new_items)

    # Channel 1
    c1_url = os.environ.get("NOTIFY_C1_URL")
    c1_id = os.environ.get("NOTIFY_C1_ID")
    if c1_url:
        try:
            ping = f"<@{c1_id}> " if c1_id else ""
            requests.post(
                c1_url,
                json={
                    "content": f"{ping}{ALERT_TITLE} ({len(new_items)}):\n{summary_lines}",
                    "allowed_mentions": (
                        {"parse": [], "users": [c1_id]} if c1_id else {"parse": []}
                    ),
                },
                timeout=10,
            ).raise_for_status()
        except Exception:
            print("Channel 1 notification failed.")

    # Channel 2
    c2_token = os.environ.get("NOTIFY_C2_TOKEN")
    c2_target = os.environ.get("NOTIFY_C2_TARGET")
    c2_base = os.environ.get("NOTIFY_C2_BASE")
    if c2_token and c2_target and c2_base:
        try:
            requests.post(
                f"{c2_base}{c2_token}/sendMessage",
                json={"chat_id": c2_target, "text": report_text[:4000]},
                timeout=10,
            ).raise_for_status()
        except Exception:
            print("Channel 2 notification failed.")

    # Channel 3
    c3_from = os.environ.get("NOTIFY_C3_FROM")
    c3_to = os.environ.get("NOTIFY_C3_TO")
    c3_pass = os.environ.get("NOTIFY_C3_PASS")
    c3_host = os.environ.get("NOTIFY_C3_HOST")
    if c3_from and c3_to and c3_pass and c3_host:
        try:
            msg = EmailMessage()
            msg["Subject"] = f"{ALERT_TITLE}: {len(new_items)} new entry/entries"
            msg["From"] = c3_from
            msg["To"] = c3_to
            msg.set_content(report_text)
            with smtplib.SMTP(c3_host, 587, timeout=15) as server:
                server.starttls()
                server.login(c3_from, c3_pass)
                server.send_message(msg)
        except Exception:
            print("Channel 3 notification failed.")

    print("Updates detected and recorded.")
else:
    print("Check completed. No changes.")
