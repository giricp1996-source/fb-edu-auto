import json
import os
import time
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlparse
from zoneinfo import ZoneInfo

import requests
from google import genai
from google.genai import types

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"].strip()
FB_PAGE_ID = os.environ["FB_PAGE_ID"].strip()
FB_PAGE_TOKEN = os.environ["FB_PAGE_TOKEN"].strip()
PEXELS_API_KEY = os.getenv("PEXELS_API_KEY", "").strip()
APIFY_TOKEN = os.getenv("APIFY_TOKEN", "").strip()
SLOT = os.getenv("SLOT", "WATCH").strip()

COOLDOWN_SECONDS = int(os.getenv("COOLDOWN_SECONDS", "2400"))  # 40 minutes
MAX_REGULAR_POSTS = int(os.getenv("MAX_REGULAR_POSTS", "4"))
MAX_WATCH_POSTS = int(os.getenv("MAX_WATCH_POSTS", "3"))

GRAPH_BASE = "https://facebook.com"
APIFY_ENDPOINT = (
    "https://apify.com"
    "socialscrapers~facebook-profile-posts-scraper/"
    "run-sync-get-dataset-items"
)
PEXELS_SEARCH_URL = "https://pexels.com"
GOOGLE_NEWS_RSS_BASE = "https://google.com"

DEFAULT_RSS_QUERIES = [
    (
        "site:shikshakmasik.com OR site:edukhabar.com OR site:edusanjal.com "
        "OR site:educationsamachar.com.np OR site:khabareducation.com "
        "OR site:collegenp.com OR site:educationpati.com",
        "ne",
        "NP",
        "NP:ne",
    ),
    (
        "site:moest.gov.np OR site:tsc.gov.np OR site:moecdc.gov.np "
        "OR site:cehrd.gov.np OR site:neb.gov.np OR site:tu.edu.np",
        "ne",
        "NP",
        "NP:ne",
    ),
    (
        "site:edutopia.org OR site:edweek.org OR site:hechingerreport.org "
        "OR site:chalkbeat.org OR site:eschoolnews.com OR site:universityworldnews.com",
        "en-US",
        "US",
        "US:en",
    ),
]

PLAN_FILE = Path("content_plan.json")
STATE_FILE = Path("state.json")
DRAFTS_FILE = Path("drafts.json")
NEPAL_TZ = ZoneInfo("Asia/Kathmandu")

MASTER_PROMPT = """तपाईं नेपालको शिक्षा क्षेत्रका विशेषज्ञ, अनुभवी शिक्षक, शैक्षिक अनुसन्धानकर्ता, शिक्षा पत्रकार, Social Media Content Strategist र Professional Graphic Designer हुनुहुन्छ।

हरेक पोस्टको अनिवार्य Caption Formula:
1. HOOK: पहिलो १–२ वाक्यमै ध्यान खिच्ने जिज्ञासामूलक शीर्षक र सुरुवात।
2. PROBLEM: नेपालको विद्यालय, शिक्षक, विद्यार्थी वा अभिभावकले भोगिरहेको वास्तविक समस्या।
3. VALUE: प्रमाणित, व्यावहारिक र तुरुन्त लागू गर्न सकिने छोटा बुँदाहरू (Bullet Points)।
4. EXAMPLE: नेपालको स्थानीय कक्षाकोठा वा दैनिक जीवनसँग जोडिएको १ ठोस उदाहरण।
5. QUESTION: जबर्जस्ती Like/Share नमागी वास्तविक छलफल सुरु गर्ने १ प्रश्न र सान्दर्भिक Hashtags (#EducationNepal #TeachingMethods #TeacherDevelopment #QualityEducation)।

कडा Content र Fact Rules:
- एउटा पोस्टमा एउटा मात्र स्पष्ट मुख्य विषय राख।
- स्रोतमा स्पष्ट नलेखिएको मिति, ऐनको दफा, प्रतिशत वा सूचना नम्बर कहिल्यै अनुमान नगर्नु।
- भाषा सरल, शुद्ध र स्वाभाविक नेपाली होस्; आवश्यक ठाउँमा अंग्रेजी प्राविधिक शब्द कोष्ठकमा राख।
- अरूको सामग्री नक्कल नगर्नु; समाचारमा स्रोतको क्रेडिट स्पष्ट लेख।
- डिजाइन सुझाव (design_note) सफा, मोबाइल-मैत्री, स्पष्ट visual hierarchy भएको, पेजको नाम/लोगो राख्ने ठाउँसहित र कालो रङबिनाको उज्यालो शैक्षिक रङमा देऊ।"""

client = genai.Client(api_key=GEMINI_API_KEY)


def load_json(path: Path, default):
    if not path.exists():
        return default
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return default
    return json.loads(raw)


def save_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_share_url(url: str) -> str:
    try:
        res = requests.head(url, allow_redirects=True, timeout=15)
        return res.url or url
    except Exception:
        return url


def fetch_public_profile_post(profile_url: str, posted_links: list[str]) -> dict | None:
    if not APIFY_TOKEN:
        return None
    try:
        res = requests.post(
            APIFY_ENDPOINT,
            params={"token": APIFY_TOKEN},
            json={"startUrls": [{"url": profile_url}], "resultsLimit": 3},
            timeout=60,
        )
        if not res.ok:
            return None
        items = res.json()
        if not isinstance(items, list):
            return None
        for post in items:
            post_url = str(post.get("url") or post.get("postId") or "").strip()
            text = str(post.get("text") or "").strip()
            if post_url and text and post_url not in posted_links:
                return {
                    "tier": "tier1_given_facebook",
                    "title": text[:90],
                    "link": post_url,
                    "desc": text[:1400],
                }
    except Exception:
        return None
    return None


def parse_rss_url(url: str, posted_links: list[str], tier: str) -> dict | None:
    if not url or "/rss/" not in url:
        return None
    try:
        res = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        if res.status_code != 200:
            return None
        root = ET.fromstring(res.text)
        for item in root.findall(".//item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = (item.findtext("description") or "").strip()
            if title and link and link not in posted_links:
                return {
                    "tier": tier,
                    "title": title,
                    "link": link,
                    "desc": desc[:1200],
                }
    except Exception:
        return None
    return None


def build_rss_search_url(query: str, hl: str, gl: str, ceid: str) -> str:
    return (
        f"{GOOGLE_NEWS_RSS_BASE}?q={quote_plus(query)}"
        f"&hl={hl}&gl={gl}&ceid={ceid}"
    )


def find_verified_source(plan: dict, state: dict) -> dict | None:
    posted_links = state.get("posted_links", [])

    # Tier 1: Given Facebook paths and RSS feeds
    paths = plan.get("facebook_paths", [])
    if paths:
        host = plan.get("facebook_host", "facebook.com").strip("/")
        if host == "facebook.com":
            host = "facebook.com"
        idx = state.get("profile_index", 0) % len(paths)
        state["profile_index"] = (idx + 1) % len(paths)
        full_url = f"https://{host}/{paths[idx].lstrip('/')}"
        fb_item = fetch_public_profile_post(resolve_share_url(full_url), posted_links)
        if fb_item:
            return fb_item

    for rss_url in plan.get("rss_feeds", []):
        rss_item = parse_rss_url(rss_url, posted_links, "tier1_given_rss")
        if rss_item:
            return rss_item

    for q, hl, gl, ceid in DEFAULT_RSS_QUERIES:
        rss_item = parse_rss_url(
            build_rss_search_url(q, hl, gl, ceid),
            posted_links,
            "tier1_default_rss",
        )
        if rss_item:
            return rss_item

    # Tier 2: Rotating batch of 5 sites from domains + open Google News search
    domains = plan.get("domains", [])
    if domains:
        batch_size = min(5, len(domains))
        start = state.get("domain_index", 0) % len(domains)
        batch = [domains[(start + i) % len(domains)] for i in range(batch_size)]
        state["domain_index"] = (start + batch_size) % len(domains)
        hosts = [urlparse(d).netloc.removeprefix("www.") or d for d in batch]
        site_query = " OR ".join(f"site:{h}" for h in hosts)
        item = parse_rss_url(
            build_rss_search_url(site_query, "en-US", "NP", "NP:en"),
            posted_links,
            "tier2_domain_batch",
        )
        if item:
            return item

    return parse_rss_url(
        build_rss_search_url(
            "Nepal education OR SEE OR NEB OR TSC when:2d",
            "en-US",
            "NP",
            "NP:en",
        ),
        posted_links,
        "tier2_google_search",
    )


def extract_json_object(raw_text: str) -> dict:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return json.loads(cleaned)


def build_engaging_post(
    instruction: str,
    post_format: str = "Knowledge Post",
    source: dict | None = None,
) -> dict:
    source_block = ""
    if source:
        source_block = (
            f"\nप्रमाणित स्रोत ({source['tier']} | लिंक: {source['link']}):\n"
            f"शीर्षक: {source['title']}\n"
            f"विवरण: {source['desc']}\n"
            "माथिको स्रोतका प्रमाणित तथ्य मात्र प्रयोग गरी मौलिक नेपाली पोस्ट लेख र अन्त्यमा स्रोत क्रेडिट उल्लेख गर।"
        )

    prompt = f"""{MASTER_PROMPT}

छानिएको Format: {post_format}
कार्य निर्देशन: {instruction}
{source_block}

यदि Format 'Carousel' हो भने 'extra_draft' मा Slide 1 देखि Slide 7 सम्मको छोटो नेपाली पाठ राख।
यदि Format 'Reels' हो भने 'extra_draft' मा ३०–४५ सेकेन्डको Reels स्क्रिप्ट (पहिलो २–३ सेकेन्डको Hook सहित) राख।
यदि Format 'Quiz' हो भने 'quiz_answer' मा सही उत्तर र १ वाक्यको व्याख्या राख।

केवल JSON मात्र फर्काऊ:
{{
  "caption": "HOOK, PROBLEM, VALUE, EXAMPLE, QUESTION र Hashtags सहितको पूरा Facebook पोस्ट",
  "needs_image": true,
  "image_keyword": "bright clean classroom students teacher learning",
  "design_note": "मोबाइल-मैत्री सफा शैक्षिक ग्राफिक लेआउट र लोगो प्लेसमेन्ट नोट",
  "quiz_answer": "",
  "extra_draft": ""
}}"""

    response = client.models.generate_content(
        model="gemini-2.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(response_mime_type="application/json"),
    )
    return extract_json_object(response.text)


def can_post_now(
    state: dict, now_ts: float, today_nepal: str, is_watch: bool
) -> tuple[bool, str]:
    if state.get("daily_date") != today_nepal:
        state["daily_date"] = today_nepal
        state["regular_count"] = 0
        state["watch_count"] = 0

    if is_watch:
        if state.get("watch_count", 0) >= MAX_WATCH_POSTS:
            return False, f"आजका ताजा समाचार पोस्टको सीमा ({MAX_WATCH_POSTS}) पूरा भइसक्यो।"
        last_ts = float(state.get("last_posted_at", 0))
        elapsed = now_ts - last_ts
        if last_ts > 0 and elapsed < COOLDOWN_SECONDS:
            wait_min = int((COOLDOWN_SECONDS - elapsed) // 60) + 1
            return False, f"पछिल्लो पोस्टको ४० मिनेट पूरा भएको छैन ({wait_min} मिनेट बाँकी)।"
    else:
        if state.get("regular_count", 0) >= MAX_REGULAR_POSTS:
            return False, f"आजका नियमित पोस्टको सीमा ({MAX_REGULAR_POSTS}) पूरा भइसक्यो।"

    return True, ""


def find_image(keyword: str) -> str | None:
    if not PEXELS_API_KEY:
        return None
    try:
        res = requests.get(
            PEXELS_SEARCH_URL,
            params={"query": keyword, "per_page": 1, "orientation": "landscape"},
            headers={"Authorization": PEXELS_API_KEY},
            timeout=20,
        )
        if res.status_code != 200:
            return None
        photos = res.json().get("photos", [])
        return photos[0]["src"]["large"] if photos else None
    except Exception:
        return None


def publish_post(caption: str, image_url: str | None) -> str:
    if image_url:
        url = f"{GRAPH_BASE}/{FB_PAGE_ID}/photos"
        payload = {"url": image_url, "caption": caption, "access_token": FB_PAGE_TOKEN}
    else:
        url = f"{GRAPH_BASE}/{FB_PAGE_ID}/feed"
        payload = {"message": caption, "access_token": FB_PAGE_TOKEN}

    res = requests.post(url, json=payload, timeout=30)
    data = res.json()
    if not res.ok or "error" in data:
        raise RuntimeError(json.dumps(data.get("error", data), ensure_ascii=False))
    return data.get("post_id") or data["id"]


def post_comment(post_id: str, message: str) -> None:
    if not message.strip():
        return
    requests.post(
        f"{GRAPH_BASE}/{post_id}/comments",
        json={"message": message.strip(), "access_token": FB_PAGE_TOKEN},
        timeout=20,
    )


def save_draft_if_present(post_data: dict, today_str: str) -> None:
    extra = str(post_data.get("extra_draft") or "").strip()
    if not extra:
        return
    drafts = load_json(DRAFTS_FILE, [])
    drafts.append(
        {
            "slot": SLOT,
            "date": today_str,
            "draft": extra,
            "design": post_data.get("design_note", ""),
        }
    )
    save_json(DRAFTS_FILE, drafts[-30:])


def main() -> None:
    plan = load_json(PLAN_FILE, {})
    state = load_json(
        STATE_FILE,
        {
            "category_index": 0,
            "profile_index": 0,
            "domain_index": 0,
            "posted_links": [],
            "last_posted_at": 0,
            "daily_date": "",
            "regular_count": 0,
            "watch_count": 0,
        },
    )

    is_watch = SLOT == "WATCH"
    now_dt = datetime.now(NEPAL_TZ)
    today_str = now_dt.strftime("%Y-%m-%d")

    allowed, reason = can_post_now(state, now_dt.timestamp(), today_str, is_watch)
    if not allowed:
        print(reason)
        save_json(STATE_FILE, state)
        return

    weekday = now_dt.strftime("%A")
    source = find_verified_source(plan, state)

    if is_watch:
        if not source:
            print("प्रमाणित नयाँ शिक्षा समाचार नभेटिएकाले पोस्ट गरिएन।")
            save_json(STATE_FILE, state)
            return
        post_data = build_engaging_post(
            "Education Update Nepal सिरिजका लागि ९०–१२० शब्दको ताजा र तथ्यपरक समाचार सार लेख।",
            post_format="Education News Update",
            source=source,
        )
    elif SLOT == "06:00":
        post_data = build_engaging_post(
            "शिक्षक र विद्यार्थीका लागि ५०–७० शब्दको प्रेरणादायी भनाइ वा सर्वमान्य शैक्षिक तथ्य लेख।",
            post_format="Knowledge Post",
            source=source,
        )
    elif SLOT == "10:05":
        weekly = plan.get("weekly_theme", {})
        theme = weekly.get(weekday, "आधुनिक शिक्षण विधि र विद्यार्थी सिकाइ")
        length = (
            "२२०–२८० शब्दको विश्लेषणात्मक लेख"
            if weekday == "Friday"
            else "११०–१५० शब्दको व्यावहारिक पोस्ट"
        )
        post_data = build_engaging_post(
            f"आजको विषय '{theme}' मा आधारित {length} लेख।",
            post_format="Problem vs Solution",
            source=source,
        )
    elif SLOT == "14:10":
        post_data = build_engaging_post(
            "Education Update Nepal सिरिजका लागि ९०–१२० शब्दको उपयोगी शिक्षा अपडेट लेख।",
            post_format="Education News Update",
            source=source,
        )
    else:
        categories = plan.get("categories") or ["आधुनिक शिक्षण विधि"]
        cat_index = state.get("category_index", 0) % len(categories)
        category = categories[cat_index]
        state["category_index"] = (cat_index + 1) % len(categories)

        if weekday == "Saturday":
            post_data = build_engaging_post(
                "नेपालको शिक्षा, विज्ञान वा शिक्षण विधिसँग सम्बन्धित १ प्रमाणित बहुवैकल्पिक Quiz (A, B, C, D विकल्पसहित) बनाऊ र सही उत्तर + १ वाक्यको व्याख्या 'quiz_answer' मा राख।",
                post_format="Quiz",
                source=source,
            )
        elif weekday == "Wednesday":
            post_data = build_engaging_post(
                f"श्रेणी '{category}' अन्तर्गत ७-स्लाइड Educational Carousel सहित ९०–१३० शब्दको पोस्ट लेख।",
                post_format="Carousel",
                source=source,
            )
        elif weekday == "Friday":
            post_data = build_engaging_post(
                f"श्रेणी '{category}' अन्तर्गत ३०–४५ सेकेन्डको Educational Reels स्क्रिप्ट सहित ९०–१३० शब्दको पोस्ट लेख।",
                post_format="Reels",
                source=source,
            )
        else:
            post_data = build_engaging_post(
                f"श्रेणी '{category}' अन्तर्गत शिक्षक, विद्यार्थी वा अभिभावकलाई तुरुन्त काम लाग्ने ९०–१३० शब्दको पोस्ट लेख।",
                post_format="Knowledge Post",
                source=source,
            )

    image_url = (
        find_image(post_data.get("image_keyword", "bright classroom students learning"))
        if post_data.get("needs_image")
        else None
    )
    post_id = publish_post(post_data["caption"], image_url)

    if post_data.get("quiz_answer"):
        post_comment(post_id, f"सही उत्तर: {post_data['quiz_answer']}")

    save_draft_if_present(post_data, today_str)

    if source and source.get("link"):
        state["posted_links"] = (state.get("posted_links", []) + [source["link"]])[-200:]

    if is_watch:
        state["watch_count"] = state.get("watch_count", 0) + 1
    else:
        state["regular_count"] = state.get("regular_count", 0) + 1

    state["last_posted_at"] = time.time()
    save_json(STATE_FILE, state)
    print(
        f"प्रकाशित ({SLOT}): {post_id} | नियमित: {state['regular_count']}/{MAX_REGULAR_POSTS}, "
        f"ताजा: {state['watch_count']}/{MAX_WATCH_POSTS}"
    )


if __name__ == "__main__":
    main()
