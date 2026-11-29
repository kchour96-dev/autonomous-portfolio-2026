import os
import re
import json
import html
import requests
from datetime import datetime, timezone, timedelta

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
}

SITE_URL = "https://autonomous-portfolio-2026.live"
TELEGRAM_CHANNEL = os.getenv("TELEGRAM_CHAT_ID", "@AII2026futher")
TELEGRAM_BOT_TOKEN = os.getenv("8756167860:AAG8I6z_rHWRdYYXaPZcIks9NV9iLpQnKRU", "")

MAX_GAMES = 12

# Hand-edited data files (optional, same folder as this script):
#   codes.json     -> list of promo / redeem codes (see load_codes)
#   events.json    -> list of {"name": "...", "at": "2026-12-02T04:00:00Z"}
#   game_tags.json -> {"lowercase game title": ["lowend", "coop", "high", "deck"]}
CODES_FILE = "codes.json"
EVENTS_FILE = "events.json"
TAGS_FILE = "game_tags.json"


def now_utc():
    return datetime.now(timezone.utc)


def today_iso():
    return now_utc().strftime("%Y-%m-%d")


def load_json_file(path, default):
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"Notice: could not read {path} ({e})")
        return default


def parse_date(value):
    """GamerPower gives 'YYYY-MM-DD HH:MM:SS' or 'N/A'. Returns 'YYYY-MM-DD' or None."""
    if not value or not isinstance(value, str):
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", value.strip())
    return m.group(1) if m else None


def is_expired(end_iso):
    if not end_iso:
        return False
    return end_iso < today_iso()


def to_json_block(data):
    """JSON safe to embed inside <script type="application/json"> (no </script> or <!-- breakouts)."""
    text = json.dumps(data, ensure_ascii=False, indent=1)
    return text.replace("<", "\\u003c").replace(">", "\\u003e")


# ─────────────────────────────────────────────
# 1. FREE GAMES, DROPS & STEAM DEALS (JSON for the site)
# ─────────────────────────────────────────────
def get_games():
    """
    Returns a list of game dicts matching the fields index.html expects:
    title, url, type (free|deal|drop), platform, price, was, discount,
    img, end (YYYY-MM-DD or None), checked, tags
    """
    games = []
    checked = today_iso()

    # A) GamerPower: free games + loot drops
    try:
        r = requests.get("https://www.gamerpower.com/api/giveaways?platform=pc", headers=HEADERS, timeout=10)
        if r.status_code == 200:
            for item in r.json():
                if item.get("status") and item["status"].lower() != "active":
                    continue
                end = parse_date(item.get("end_date"))
                if is_expired(end):
                    continue
                kind = (item.get("type") or "").lower()
                if kind == "beta":
                    continue
                worth = item.get("worth", "N/A")
                is_drop = kind == "loot"
                games.append({
                    "title": item.get("title", "Free Claim"),
                    "url": item.get("open_giveaway_url") or item.get("gamerpower_url"),
                    "type": "drop" if is_drop else "free",
                    "platform": item.get("platforms") or "PC",
                    "price": "Free" if not is_drop else "Free loot",
                    "was": worth if worth and worth != "N/A" else None,
                    "img": item.get("image") or item.get("thumbnail"),
                    "end": end,
                    "checked": checked,
                    "tags": [],
                })
    except Exception as e:
        print(f"Notice: GamerPower feed skipped ({e})")

    # B) Steam specials
    try:
        r = requests.get("https://store.steampowered.com/api/featuredcategories/?l=english", headers=HEADERS, timeout=10)
        if r.status_code == 200:
            data = r.json()
            for item in data.get("specials", {}).get("items", []):
                discount = item.get("discount_percent", 0)
                if discount <= 0:
                    continue
                app_id = item.get("id")
                exp = item.get("discount_expiration")
                end = None
                if exp:
                    end = datetime.fromtimestamp(int(exp), tz=timezone.utc).strftime("%Y-%m-%d")
                    if is_expired(end):
                        continue
                games.append({
                    "title": item.get("name"),
                    "url": f"https://store.steampowered.com/app/{app_id}",
                    "type": "deal",
                    "platform": "Steam",
                    "price": f"${item.get('final_price', 0) / 100:.2f}",
                    "was": None,
                    "discount": f"-{discount}%",
                    "img": item.get("header_image") or f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/header.jpg",
                    "end": end,
                    "checked": checked,
                    "tags": [],
                })
    except Exception as e:
        print(f"Notice: Steam specials feed skipped ({e})")

    # De-duplicate by title, apply tag overrides
    overrides = {k.lower(): v for k, v in load_json_file(TAGS_FILE, {}).items()}
    seen, unique = set(), []
    for g in games:
        key = (g["title"] or "").strip().lower()
        if not key or not g["url"] or key in seen:
            continue
        seen.add(key)
        g["tags"] = overrides.get(key, g["tags"])
        unique.append(g)

    # Order: free first, then drops, then deals; soonest-ending first inside each group
    order = {"free": 0, "drop": 1, "deal": 2}
    unique.sort(key=lambda g: (order[g["type"]], g["end"] or "9999-12-31"))

    # Keep a balanced mix so deals don't crowd out free games
    free = [g for g in unique if g["type"] == "free"][:6]
    drops = [g for g in unique if g["type"] == "drop"][:3]
    deals = [g for g in unique if g["type"] == "deal"][:3]
    return (free + drops + deals)[:MAX_GAMES]


# ─────────────────────────────────────────────
# 2. PROMO CODES & EVENTS (from your own JSON files)
# ─────────────────────────────────────────────
def load_codes():
    """
    codes.json example:
    [{"game": "Delta Force", "reward": "500 Coins", "code": "ABC123",
      "verified": "2026-11-29", "expires": null, "status": "active",
      "url": "https://..."}]
    Expired codes (status=expired or past expires date) stay in the file and
    show up in the site's archive. Only add codes you have verified yourself.
    """
    codes = load_json_file(CODES_FILE, [])
    clean = []
    for c in codes:
        if not isinstance(c, dict) or not c.get("code") or not c.get("game"):
            continue
        exp = c.get("expires")
        if exp and is_expired(exp):
            c["status"] = "expired"
        c.setdefault("status", "active")
        c.setdefault("reward", "")
        c.setdefault("verified", None)
        c.setdefault("expires", None)
        c.setdefault("url", None)
        clean.append(c)
    return clean


def load_events():
    """events.json: only keep future events."""
    events = load_json_file(EVENTS_FILE, [])
    future = []
    for e in events:
        try:
            at = datetime.fromisoformat(str(e["at"]).replace("Z", "+00:00"))
            if at > now_utc():
                future.append({"name": e["name"], "at": e["at"]})
        except Exception:
            continue
    return future


# ─────────────────────────────────────────────
# 3. LIVE GAME ECONOMY (WOW TOKEN)
# ─────────────────────────────────────────────
def get_wow_token():
    urls = [
        "https://wowtokenprice.com/api/v1/tokens/prices",
        "https://data.wowtoken.app/snapshot/us.json",
    ]
    for url in urls:
        try:
            r = requests.get(url, headers=HEADERS, timeout=6)
            if r.status_code == 200:
                data = r.json()
                price = data.get("price")
                if not price and ("us" in data or "US" in data):
                    sub = data.get("us") or data.get("US")
                    price = sub.get("price") if isinstance(sub, dict) else sub
                if price:
                    clean = int(float(str(price).replace(",", "")))
                    return f"{clean:,} Gold"
        except Exception:
            continue
    return None  # keep whatever is already on the page


# ─────────────────────────────────────────────
# 4. DAILY GAMING NEWS
# ─────────────────────────────────────────────
def get_live_game_news():
    feeds = [
        ("PC Gamer", "https://www.pcgamer.com/rss/"),
        ("Steam News", "https://store.steampowered.com/news/rss"),
    ]
    news_items = []
    for source_name, feed_url in feeds:
        try:
            r = requests.get(feed_url, headers=HEADERS, timeout=6)
            if r.status_code == 200:
                titles = re.findall(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", r.text)
                links = re.findall(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", r.text)
                for t, l in zip(titles[1:4], links[1:4]):
                    clean_title = re.sub(r"<[^>]+>", "", t).strip()
                    clean_link = l.strip()
                    if clean_title and clean_link.startswith("http"):
                        news_items.append({"title": clean_title, "link": clean_link, "source": source_name})
                    if len(news_items) >= 4:
                        break
        except Exception:
            continue
        if len(news_items) >= 4:
            break

    if not news_items:
        return ""

    cards = []
    for item in news_items[:4]:
        title = html.escape(item["title"][:70])
        link = html.escape(item["link"], quote=True)
        cards.append(
            f"                    <div class='p-3.5 rounded-xl bg-slate-900/60 hover:bg-slate-900 border border-slate-800 transition'>\n"
            f"                        <a href='{link}' target='_blank' rel='noopener noreferrer' class='font-bold text-white hover:text-cyan-400 transition text-xs block leading-snug'>\n"
            f"                            {title}...\n"
            f"                        </a>\n"
            f"                        <div class='flex items-center justify-between mt-2 text-[10px] text-slate-400 font-mono'>\n"
            f"                            <span class='text-cyan-400 font-semibold'>● {html.escape(item['source'])}</span>\n"
            f"                            <span>Daily Feed</span>\n"
            f"                        </div>\n"
            f"                    </div>"
        )
    return "\n".join(cards)


# ─────────────────────────────────────────────
# 5. TELEGRAM BROADCAST (deep-links into the site)
# ─────────────────────────────────────────────
def send_telegram_update(date_str, token_price, games, codes):
    if not TELEGRAM_BOT_TOKEN:
        print("ℹ️ Telegram: TELEGRAM_BOT_TOKEN not set. Skipping channel broadcast.")
        return

    live_codes = [c for c in codes if c["status"] == "active"]
    free = [g for g in games if g["type"] == "free"][:3]
    drops = [g for g in games if g["type"] == "drop"][:2]

    lines = [
        "🎮 <b>OMNIGAMING INTEL DAILY RADAR</b>",
        f"📅 <i>{html.escape(date_str)}</i>",
    ]
    if token_price:
        lines.append(f"🪙 <b>WoW Token:</b> <code>{html.escape(token_price)}</code>")

    if live_codes:
        lines += ["", f"🔑 <b>{len(live_codes)} active promo code(s):</b> <a href='{SITE_URL}/#codes'>Copy them here</a>"]

    if free:
        lines += ["", "🎁 <b>FREE TO CLAIM:</b>"]
        for g in free:
            end = f" • ends {g['end']}" if g.get("end") else ""
            lines.append(f"🔥 <a href='{html.escape(g['url'], quote=True)}'>{html.escape(g['title'])}</a>{end}")

    if drops:
        lines += ["", "📺 <b>LOOT DROPS:</b>"]
        for g in drops:
            end = f" • ends {g['end']}" if g.get("end") else ""
            lines.append(f"🎯 <a href='{html.escape(g['url'], quote=True)}'>{html.escape(g['title'])}</a>{end}")

    lines += [
        "",
        f"🌐 <a href='{SITE_URL}/#free-drops'>All free drops</a> • <a href='{SITE_URL}/#codes'>Promo codes</a>",
    ]

    payload = {
        "chat_id": TELEGRAM_CHANNEL,
        "text": "\n".join(lines),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        res = requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage", json=payload, timeout=10)
        if res.status_code == 200:
            print(f"✅ Telegram: broadcast sent to {TELEGRAM_CHANNEL}")
        else:
            print(f"⚠️ Telegram response ({res.status_code}): {res.text}")
    except Exception as e:
        print(f"❌ Telegram broadcast error: {e}")


# ─────────────────────────────────────────────
# 6. SITE BUILDER
# ─────────────────────────────────────────────
def replace_block(content, start, end, new_text):
    """Replace text between two HTML-comment markers. Uses a function so backslashes in new_text are safe."""
    pattern = re.compile(rf"({re.escape(start)}).*?({re.escape(end)})", re.DOTALL)
    if not pattern.search(content):
        print(f"⚠️ Marker {start} not found in index.html. Skipped.")
        return content
    return pattern.sub(lambda m: f"{m.group(1)}\n{new_text}\n{m.group(2)}", content, count=1)


def update_site():
    if not os.path.exists("index.html"):
        print("❌ Error: index.html not found.")
        return

    today_str = now_utc().strftime("%B %d, %Y")
    print(f"\n[OmniGaming Daily Agent] Running for {today_str}...")

    token_price = get_wow_token()
    games = get_games()
    news_html = get_live_game_news()
    codes = load_codes()
    events = load_events()

    with open("index.html", "r", encoding="utf-8") as f:
        content = f.read()

    # Token price (only if we actually fetched one)
    if token_price:
        content = re.sub(r'(<span id="token-price"[^>]*>).*?(</span>)', lambda m: f"{m.group(1)}{token_price}{m.group(2)}", content)
        content = re.sub(r'(<span[^>]*id="side-token"[^>]*>).*?(</span>)', lambda m: f"{m.group(1)}{token_price}{m.group(2)}", content)

    content = re.sub(r'(<span id="last-updated"[^>]*>).*?(</span>)', lambda m: f"{m.group(1)}Updated: {today_str}{m.group(2)}", content)

    # Games: never wipe the page if both feeds failed
    if games:
        content = replace_block(content, "<!-- DAILY_GAMES_START -->", "<!-- DAILY_GAMES_END -->", to_json_block(games))
    else:
        print("⚠️ No games fetched. Keeping previous games block.")

    # Codes and events always rewritten from your JSON files (so expired items drop out)
    content = replace_block(content, "<!-- CODES_START -->", "<!-- CODES_END -->", to_json_block(codes))
    content = replace_block(content, "<!-- EVENTS_START -->", "<!-- EVENTS_END -->", to_json_block(events))

    if news_html:
        content = replace_block(content, "<!-- DAILY_NEWS_START -->", "<!-- DAILY_NEWS_END -->", news_html)

    with open("index.html", "w", encoding="utf-8") as f:
        f.write(content)

    print(f"✅ index.html updated: {len(games)} games, {len(codes)} codes, {len(events)} events.")

    send_telegram_update(today_str, token_price, games, codes)


if __name__ == "__main__":
    update_site()
