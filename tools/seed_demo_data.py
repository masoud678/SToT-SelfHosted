"""Insert CLEARLY LABELLED SYNTHETIC demo data (accounts demo_hvac, demo_ai, demo_biz) so the ILIE dashboard and the JSON
exports can be tried without any Instagram connection:

    python tools/seed_demo_data.py you@example.com        # the email of an existing local account

The rows are fabricated text and numbers, not real posts, and are only created by running this command.
Remove them again with:  python tools/seed_demo_data.py --remove"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import db, init_db  # noqa: E402

TOPICS = [
    ("hvac", "Why does your air conditioner freeze up? Because the refrigerant is low and the evaporator coil cannot absorb heat. Let me show you the pressure readings on the gauge. Follow for more HVAC tips.", "Why does your AC freeze? Learn the 3 causes. Save this for later #hvac #engineering"),
    ("ai", "Today I fine tuned a local language model and the prompt format mattered more than the training steps. The benchmark results show quantization costs little quality. Comment which model you want next.", "Local LLM test results. What do you think? #ai #llm"),
    ("biz", "Your startup needs one customer segment. The founder doubled revenue after changing the pricing and focusing on sales. Share this with a founder.", "Pricing story. Link in bio #business"),
    ("fa", "امروز می‌خواهم توضیح بدهم که شبکه عصبی چطور از داده آموزشی یاد می‌گیرد و چرا مدل زبانی گاهی اشتباه می‌کند", "آموزش هوش مصنوعی #ai"),
]
ACCOUNTS = [("demo_hvac", 20000), ("demo_ai", 150000), ("demo_biz", 800000)]


def seed_rows(uid, per_account=14, with_second_obs=True):
    """3 accounts x per_account posts; each post observed in two jobs (day 1 and day 10). Topic hvac performs best within its group."""
    with db() as conn:
        for ai, (uname, fol) in enumerate(ACCOUNTS):
            for jn, (jday, fscale) in enumerate((("2026-12-01", 1.0), ("2026-12-10", 1.02))[: 2 if with_second_obs else 1]):
                jid = f"demo-job{ai}{jn}"
                conn.execute("INSERT INTO jobs(id,user_id,quota_key,quota_day,source_type,source_label,source_ref,max_videos,language,model,status,created_at) "
                             "VALUES(?,?,'k','2026-12-01','discover',?,?,?,'auto','base','completed',?)", (jid, uid, f"instagram.com/{uname}", uname, per_account, f"{jday}T10:00:00+00:00"))
                for i in range(per_account):
                    k = i % len(TOPICS)
                    key, text, caption = TOPICS[k]
                    ratio = (0.5 + (i % 5) * 0.02) if key == "hvac" else (0.1 + (i % 7) * 0.01)
                    views = int(fol * ratio * (1 if jn == 0 else 1.6))
                    meta = {"caption": caption, "view_count": views, "like_count": int(views * 0.05), "comments_count": int(views * 0.004),
                            "timestamp": f"2026-11-{1 + (i * 2) % 28:02d}T{8 + i % 10:02d}:00:00+0000", "shortcode": f"{uname[5:].upper()}{i:04d}", "media_type": "VIDEO",
                            "account": {"username": uname, "name": uname.title(), "followers_count": int(fol * fscale), "follows_count": 100, "media_count": 400}}
                    conn.execute("INSERT INTO transcripts(id,job_id,user_id,idx,source_label,language,duration_s,status,text,created_at,meta_json) VALUES(?,?,?,?,?,?,?,'completed',?,?,?)",
                                 (f"demo-t{ai}{jn}{i}", jid, uid, i, f"instagram.com/reel/x{i}/", "fa" if key == "fa" else "en", 20 + i * 3, text, f"{jday}T10:{i:02d}:00+00:00", json.dumps(meta, ensure_ascii=False)))


def remove() -> None:
    with db() as conn:
        conn.execute("DELETE FROM transcripts WHERE id LIKE 'demo-t%'")
        conn.execute("DELETE FROM jobs WHERE id LIKE 'demo-job%'")
    print("Synthetic demo rows removed. Open the ILIE dashboard and press Refresh to reconcile.")


def main() -> None:
    init_db()
    if sys.argv[1:] == ["--remove"]:
        return remove()
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    with db() as conn:
        row = conn.execute("SELECT id FROM users WHERE email=?", (sys.argv[1].strip().lower(),)).fetchone()
    if not row:
        sys.exit("No local account with that email. Create it first (open /setup or tools/stot_admin.py).")
    seed_rows(row["id"])
    print("Inserted synthetic demo data for 3 accounts (demo_hvac, demo_ai, demo_biz). Open /admin -> ILIE and press Refresh.")


if __name__ == "__main__":
    main()
