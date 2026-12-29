import hashlib
import json
import os
import sqlite3
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
FB_PAGE_ID = os.environ.get("FB_PAGE_ID", "").strip()
FB_PAGE_TOKEN = os.environ.get("FB_PAGE_TOKEN", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
GRAPH_VERSION = os.getenv("GRAPH_VERSION", "v26.0").strip()
SLOT = os.getenv("SLOT", "AUTO").strip()

GRAPH_BASE = f"https://graph.facebook.com/{GRAPH_VERSION}"
GOOGLE_NEWS_RSS = "https://news.google.com/rss/search"
NEPAL_TZ = ZoneInfo("Asia/Kathmandu")

DB_PATH = Path("education_auto.db")
STATE_FILE = Path("state.json")

DAILY_SLOTS = {
    "06:00": ("शिक्षा प्रेरणा र उद्धरण", "motivational"),
    "08:05": ("नेपालको शिक्षा समाचार", "news"),
    "10:05": ("आधुनिक शिक्षण विधि", "teaching"),
    "12:10": ("विद्यार्थी सिकाइ र परीक्षा तयारी", "student"),
    "14:10": ("विज्ञान, प्रविधि र शिक्षामा AI", "stem_ai"),
    "16:15": ("शिक्षक पेसागत विकास र अनुसन्धान", "teacher"),
    "18:15": ("अभिभावक, समाज र शैक्षिक Quiz", "parent_quiz"),
}

SYSTEM_PROMPT = (
    "तपाईं नेपालको शिक्षा क्षेत्रका अनुभवी शिक्षक, अनुसन्धानकर्ता र सम्पादक हुनुहुन्छ। "
    "शुद्ध, स्वाभाविक Unicode नेपालीमा मौलिक Facebook पोस्ट लेख्नुहोस्। "
    "आवश्यक प्राविधिक शब्द मात्र कोष्ठकमा अंग्रेजीमा राख्नुहोस्। "
    "संरचना: आकर्षक शीर्षक, बलियो सुरुवात (hook), स्पष्ट बुँदागत जानकारी, "
    "नेपालको विद्यालय परिवेशको व्यावहारिक उदाहरण, अन्त्यमा छलफल जगाउने प्रश्न, र ३–४ नेपाली/शैक्षिक ह्यासट्याग। "
    "स्रोतमा स्पष्ट नलेखिएको मिति, नतिजा, ऐनको दफा वा सरकारी सूचना नम्बर कहिल्यै अनुमान नगर्नुहोस्।"
)


def init_db(db_path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS posts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            schedule_date TEXT NOT NULL,
            slot_time TEXT NOT NULL,
            category TEXT NOT NULL,
            headline TEXT NOT NULL,
            caption TEXT NOT NULL,
            source_url TEXT DEFAULT '',
            dedup_hash TEXT NOT NULL UNIQUE,
            fb_post_id TEXT DEFAULT '',
            status TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            last_error TEXT DEFAULT '',
            created_at INTEGER NOT NULL,
            published_at INTEGER,
            UNIQUE(schedule_date, slot_time)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS error_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            stage TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def log_error(conn: sqlite3.Connection, stage: str, message: str) -> None:
    conn.execute(
        "INSERT INTO error_logs (stage, message, created_at) VALUES (?, ?, ?)",
        (stage, message[:1500], int(time.time())),
    )
    conn.commit()


def normalize_hash(text: str) -> str:
    cleaned = " ".join(text.lower().split())
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def fetch_verified_news(conn: sqlite3.Connection) -> dict | None:
    queries = [
        ("site:moest.gov.np OR site:neb.gov.np OR site:tsc.gov.np OR site:moecdc.gov.np", "ne", "NP", "NP:ne"),
        ("site:shikshakmasik.com OR site:edukhabar.com OR site:edusanjal.com", "ne", "NP", "NP:ne"),
        ("Nepal education OR SEE OR NEB OR TSC when:3d", "en-US", "NP", "NP:en"),
    ]
    used_urls = {
        row[0]
        for row in conn.execute("SELECT source_url FROM posts WHERE source_url != ''").fetchall()
    }
    for query, hl, gl, ceid in queries:
        url = f"{GOOGLE_NEWS_RSS}?q={quote_plus(query)}&hl={hl}&gl={gl}&ceid={ceid}"
        try:
            res = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
            if res.status_code != 200:
                continue
            root = ET.fromstring(res.text)
            for item in root.findall(".//item"):
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                pub_date = (item.findtext("pubDate") or "").strip()
                if title and link and link not in used_urls:
                    return {"title": title, "link": link, "pub_date": pub_date}
        except Exception as exc:
            log_error(conn, "rss_fetch", str(exc))
    return None


def parse_json_payload(raw_text: str) -> dict:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    data = json.loads(text)
    if not isinstance(data, dict) or not str(data.get("caption", "")).strip():
        raise ValueError("Gemini JSON output missing required caption field")
    return data


def generate_nepali_post(
    client: genai.Client,
    category_label: str,
    category_key: str,
    recent_headlines: list[str],
    news_item: dict | None = None,
) -> dict:
    avoid_block = "\n".join(f"- {h}" for h in recent_headlines[:15])
    source_block = ""
    if news_item:
        source_block = (
            f"\nप्रमाणित समाचार स्रोत:\n"
            f"शीर्षक: {news_item['title']}\n"
            f"प्रकाशन मिति: {news_item['pub_date']}\n"
            f"लिंक: {news_item['link']}\n"
            "यही स्रोतका प्रमाणित तथ्य मात्र प्रयोग गरी मौलिक नेपाली सार लेख्नुहोस् र अन्त्यमा स्रोत उल्लेख गर्नुहोस्।"
        )

    quiz_note = (
        " आज बहुवैकल्पिक Quiz (A, B, C, D विकल्पसहित) बनाउनुहोस् र सही उत्तर तथा १ वाक्यको व्याख्या 'first_comment' मा राख्नुहोस्।"
        if category_key == "parent_quiz"
        else ""
    )

    prompt = (
        f"श्रेणी: {category_label}।{quiz_note}\n"
        f"{source_block}\n"
        f"पहिले प्रयोग भएका शीर्षकहरू (नदोहोर्‍याउनुहोस्):\n{avoid_block or 'कुनै छैन'}\n\n"
        "केवल शुद्ध JSON मात्र फर्काउनुहोस्:\n"
        "{\n"
        '  "headline": "आकर्षक छोटो नेपाली शीर्षक",\n'
        '  "caption": "१०० देखि १६० शब्दको पूरा नेपाली Facebook पोस्ट र अन्त्यमा ३–४ ह्यासट्याग",\n'
        '  "first_comment": ""\n'
        "}"
    )

    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=SYSTEM_PROMPT,
            response_mime_type="application/json",
            temperature=0.7,
        ),
    )
    return parse_json_payload(response.text)


def publish_to_facebook_page(message: str, first_comment: str = "") -> str:
    if not FB_PAGE_ID or not FB_PAGE_TOKEN:
        raise RuntimeError("FB_PAGE_ID or FB_PAGE_TOKEN is missing")

    endpoint = f"{GRAPH_BASE}/{FB_PAGE_ID}/feed"
    last_err = ""
    for attempt in range(1, 4):
        res = requests.post(
            endpoint,
            data={"message": message, "access_token": FB_PAGE_TOKEN},
            timeout=30,
        )
        data = res.json()
        if res.ok and "id" in data:
            post_id = str(data["id"])
            if first_comment.strip():
                requests.post(
                    f"{GRAPH_BASE}/{post_id}/comments",
                    data={"message": first_comment.strip(), "access_token": FB_PAGE_TOKEN},
                    timeout=20,
                )
            return post_id
        err = data.get("error", data)
        last_err = json.dumps(err, ensure_ascii=False)
        code = err.get("code") if isinstance(err, dict) else None
        if code in (190, 200, 104):
            break
        time.sleep(attempt * 2)
    raise RuntimeError(f"Facebook API publish failed: {last_err}")


def resolve_slot(now_dt: datetime) -> str:
    if SLOT in DAILY_SLOTS:
        return SLOT
    hhmm = now_dt.strftime("%H:%M")
    if hhmm in DAILY_SLOTS:
        return hhmm
    return min(
        DAILY_SLOTS.keys(),
        key=lambda s: abs(
            (int(s[:2]) * 60 + int(s[3:])) - (now_dt.hour * 60 + now_dt.minute)
        ),
    )


def sync_state_summary(conn: sqlite3.Connection, today_str: str) -> None:
    published_today = conn.execute(
        "SELECT COUNT(*) FROM posts WHERE schedule_date = ? AND status = 'published'",
        (today_str,),
    ).fetchone()[0]
    STATE_FILE.write_text(
        json.dumps(
            {
                "daily_date": today_str,
                "published_today": published_today,
                "daily_target": 7,
                "updated_at": int(time.time()),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def main() -> None:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is missing")

    conn = init_db()
    now_dt = datetime.now(NEPAL_TZ)
    today_str = now_dt.strftime("%Y-%m-%d")
    slot_time = resolve_slot(now_dt)

    existing = conn.execute(
        "SELECT status, fb_post_id FROM posts WHERE schedule_date = ? AND slot_time = ?",
        (today_str, slot_time),
    ).fetchone()
    if existing and existing[0] == "published":
        print(f"Slot {slot_time} ({today_str}) पहिले नै प्रकाशित भइसकेको छ: {existing[1]}")
        sync_state_summary(conn, today_str)
        return

    category_label, category_key = DAILY_SLOTS[slot_time]
    news_item = None
    if category_key == "news":
        news_item = fetch_verified_news(conn)
        if not news_item:
            category_label, category_key = ("नेपालको विद्यालय शिक्षा सुधार", "teaching")

    recent_headlines = [
        row[0]
        for row in conn.execute(
            "SELECT headline FROM posts ORDER BY id DESC LIMIT 15"
        ).fetchall()
    ]

    client = genai.Client(api_key=GEMINI_API_KEY)
    generated = generate_nepali_post(
        client=client,
        category_label=category_label,
        category_key=category_key,
        recent_headlines=recent_headlines,
        news_item=news_item,
    )

    headline = str(generated.get("headline", category_label)).strip()
    caption = str(generated["caption"]).strip()
    first_comment = str(generated.get("first_comment", "")).strip()
    source_url = news_item["link"] if news_item else ""
    dedup_hash = normalize_hash(f"{headline} {caption[:120]}")

    try:
        fb_post_id = publish_to_facebook_page(caption, first_comment)
        conn.execute(
            """
            INSERT INTO posts (
                schedule_date, slot_time, category, headline, caption,
                source_url, dedup_hash, fb_post_id, status, attempts,
                last_error, created_at, published_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'published', 1, '', ?, ?)
            ON CONFLICT(schedule_date, slot_time) DO UPDATE SET
                fb_post_id = excluded.fb_post_id,
                status = 'published',
                attempts = posts.attempts + 1,
                last_error = '',
                published_at = excluded.published_at
            """,
            (
                today_str,
                slot_time,
                category_label,
                headline,
                caption,
                source_url,
                dedup_hash,
                fb_post_id,
                int(time.time()),
                int(time.time()),
            ),
        )
        conn.commit()
        sync_state_summary(conn, today_str)
        print(f"PUBLISHED {today_str} {slot_time} -> {fb_post_id}")
    except Exception as exc:
        log_error(conn, f"publish_{slot_time}", str(exc))
        raise


if __name__ == "__main__":
    main()
