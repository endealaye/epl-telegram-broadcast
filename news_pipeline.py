from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import json
import os
import re
import tempfile
import time
from io import BytesIO
from pathlib import Path

import requests
from PIL import Image, ImageDraw

from commands import send_admin_alert, send_telegram_message, send_telegram_photo, send_telegram_photo_file, send_telegram_audio_file, send_telegram_video_file
from league_logos import load_league_logo
from tts_service import (
    SHORT_MAX_SECONDS,
    cache_story_media,
    media_duration,
    render_news_short,
    render_news_video,
    space_sentences,
    synthesize_news_audio,
    with_signature,
)
from youtube_uploader import upload_news_video, youtube_enabled

from news_collectors import (
    fetch_bbc_football_rss,
    fetch_guardian_bundesliga_rss,
    fetch_guardian_champions_league_rss,
    fetch_guardian_europa_league_rss,
    fetch_guardian_la_liga_rss,
    fetch_guardian_premier_league_rss,
    fetch_guardian_serie_a_rss,
    fetch_sky_sports_football_rss,
    fetch_opta_analyst_rss,
    fetch_sky_sports_premier_league_rss,
    excluded_news_match,
    is_excluded_news_item,
)
from news_store import (
    build_source_title_key,
    canonical_article_url,
    get_news_items_by_article_urls,
    get_news_items_by_content_hashes,
    get_existing_news_items_for_sources,
    get_news_item,
    is_user_hidden,
    list_follow_up_requests,
    list_news_queue,
    mark_news_item,
    normalize_news_item,
    upsert_news_items,
    validate_status_transition,
)

from telegram_limits import (
    TELEGRAM_CAPTION_LIMIT,
    TELEGRAM_TEXT_LIMIT,
    TELEGRAM_NEWS_CAPTION_TARGET,
    TELEGRAM_NEWS_MAX_LINES,
    compact_news_caption,
    telegram_limit_status,
)

WATERMARK_MARGIN_RATIO = 0.04
WATERMARK_WIDTH_RATIO = 0.108
WATERMARK_MAX_WIDTH = 320
WATERMARK_MIN_WIDTH = 120
WATERMARK_BG_ALPHA = int(os.getenv("WATERMARK_BG_ALPHA", "96"))
WATERMARK_BG_PADDING = int(os.getenv("WATERMARK_BG_PADDING", "10"))
WATERMARK_BG_RADIUS = int(os.getenv("WATERMARK_BG_RADIUS", "8"))
NEWS_IMAGE_MAX_BYTES = int(os.getenv("NEWS_IMAGE_MAX_BYTES", str(8 * 1024 * 1024)))
NEWS_IMAGE_MAX_PIXELS = int(os.getenv("NEWS_IMAGE_MAX_PIXELS", str(40_000_000)))
NEWS_IMAGE_TIMEOUT = (8, 20)
NEWS_IMAGE_CHUNK_SIZE = 64 * 1024
NEWS_FETCH_MAX_WORKERS = int(os.getenv("NEWS_FETCH_MAX_WORKERS", "2"))
MIN_NEWS_COPY_LENGTH = int(os.getenv("NEWS_MIN_COPY_LENGTH", "40"))
WATERMARK_ASSET_CANDIDATES = (
    "6a8.svg",
)

TEAM_TAG_LABELS = {
    "club:arsenal": "Arsenal",
    "club:aston_villa": "AstonVilla",
    "club:bournemouth": "Bournemouth",
    "club:brentford": "Brentford",
    "club:brighton": "Brighton",
    "club:burnley": "Burnley",
    "club:chelsea": "Chelsea",
    "club:crystal_palace": "CrystalPalace",
    "club:everton": "Everton",
    "club:fulham": "Fulham",
    "club:leeds": "LeedsUnited",
    "club:liverpool": "Liverpool",
    "club:man_city": "ManchesterCity",
    "club:man_utd": "ManchesterUnited",
    "club:newcastle": "NewcastleUnited",
    "club:nottingham_forest": "NottinghamForest",
    "club:spurs": "Tottenham",
    "club:sunderland": "Sunderland",
    "club:west_ham": "WestHam",
    "club:wolves": "Wolves",
}

TEAM_TAG_CODES = {
    "club:arsenal": "ars",
    "club:aston_villa": "avl",
    "club:bournemouth": "bou",
    "club:brentford": "bre",
    "club:brighton": "bha",
    "club:burnley": "bur",
    "club:chelsea": "che",
    "club:crystal_palace": "cry",
    "club:everton": "eve",
    "club:fulham": "ful",
    "club:leeds": "lee",
    "club:liverpool": "liv",
    "club:man_city": "mci",
    "club:man_utd": "manu",
    "club:newcastle": "new",
    "club:nottingham_forest": "nfo",
    "club:spurs": "tot",
    "club:sunderland": "sun",
    "club:west_ham": "whu",
    "club:wolves": "wol",
}

UPDATE_TAG_LABELS = {
    "topic:injury": "InjuryUpdate",
    "topic:transfer": "TransferUpdate",
    "topic:manager": "ManagerUpdate",
    "topic:official": "OfficialUpdate",
    "topic:preview": "MatchPreview",
    "topic:result": "MatchUpdate",
    "topic:gossip": "TransferTalk",
    "format:lineup_update": "LineupUpdate",
    "format:pre_match": "MatchPreview",
    "format:post_match": "MatchUpdate",
    "fact:injury_update": "InjuryUpdate",
    "fact:scorers": "MatchUpdate",
    "fact:final_score": "MatchUpdate",
}

PLAYER_NAME_PATTERN = re.compile(r"\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2}\b")
PLAYER_NAME_EXCLUSIONS = {
    "Premier League",
    "UEFA Champions League",
    "UEFA Europa League",
    "UEFA Conference League",
    "Aston Villa",
    "Nottingham Forest",
    "Crystal Palace",
    "Manchester City",
    "Manchester United",
    "Newcastle United",
    "Tottenham Hotspur",
    "West Ham",
    "Sky Sports",
    "BBC Sport",
    "The Guardian",
}


def resolve_watermark_asset():
    base_path = Path(__file__).resolve().parent
    for filename in WATERMARK_ASSET_CANDIDATES:
        candidate = base_path / filename
        if candidate.exists():
            return candidate
    raise FileNotFoundError(
        "Watermark asset not found. Checked: "
        + ", ".join(str(Path(__file__).resolve().parent / name) for name in WATERMARK_ASSET_CANDIDATES)
    )


def load_watermark_image(asset_path):
    if asset_path.suffix.lower() == ".svg":
        try:
            import cairosvg
        except Exception as import_error:
            for fallback_name in WATERMARK_ASSET_CANDIDATES:
                if fallback_name.endswith(".svg"):
                    continue
                fallback_path = Path(__file__).resolve().parent / fallback_name
                if fallback_path.exists():
                    with Image.open(fallback_path) as fallback_image:
                        return fallback_image.convert("RGBA")
            raise RuntimeError(
                "SVG watermark found but cairosvg is not installed and no raster fallback is available."
            ) from import_error

        rendered_png = cairosvg.svg2png(url=str(asset_path))
        with Image.open(BytesIO(rendered_png)) as watermark_image:
            return watermark_image.convert("RGBA")

    with Image.open(asset_path) as watermark_image:
        return watermark_image.convert("RGBA")


def escape_telegram_markdown(text):
    # Telegram's legacy "Markdown" parse mode only treats _ * ` [ as special.
    return re.sub(r"([_*`\[])", r"\\\1", text or "")


def truncate_caption_body(text, max_length):
    if len(text) <= max_length:
        return text
    if max_length <= 1:
        return text[:max_length]
    return text[: max_length - 1].rstrip() + "…"


def _slug_hashtag(label):
    cleaned = re.sub(r"[^A-Za-z0-9]+", " ", label or "").strip()
    if not cleaned:
        return ""
    parts = cleaned.split()
    return "#" + "".join(part[:1].upper() + part[1:] for part in parts if part)


def _ordered_unique(values):
    seen = set()
    ordered = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _extract_league_hashtags(item):
    topic_tags = item.get("topic_tags") or []
    haystack = " ".join(
        [
            item.get("title") or "",
            item.get("summary") or "",
            item.get("story") or "",
        ]
    )
    tags = []
    if "competition:premier_league" in topic_tags or re.search(r"\bpremier league\b", haystack, re.IGNORECASE):
        tags.append("#PremierLeague")
    if "competition:world_cup" in topic_tags or re.search(r"\bfifa world cup\b|\bworld cup\b|\bworld cup qualifiers?\b", haystack, re.IGNORECASE):
        tags.append("#WorldCup")
    if re.search(r"\buefa champions league\b|\bchampions league\b", haystack, re.IGNORECASE):
        tags.append("#ChampionsLeague")
    if re.search(r"\buefa europa league\b|\beuropa league\b", haystack, re.IGNORECASE):
        tags.append("#EuropaLeague")
    if re.search(r"\buefa conference league\b|\bconference league\b", haystack, re.IGNORECASE):
        tags.append("#ConferenceLeague")
    if "competition:bundesliga" in topic_tags or re.search(r"\bbundesliga\b", haystack, re.IGNORECASE):
        tags.append("#Bundesliga")
    if "competition:la_liga" in topic_tags or re.search(r"\bla liga\b|\blaliga\b", haystack, re.IGNORECASE):
        tags.append("#LaLiga")
    if "competition:serie_a" in topic_tags or re.search(r"\bserie a\b", haystack, re.IGNORECASE):
        tags.append("#SerieA")
    return _ordered_unique(tags)


def _extract_team_hashtags(item):
    topic_tags = item.get("topic_tags") or []
    club_tags = [topic_tag for topic_tag in topic_tags if topic_tag in TEAM_TAG_LABELS]
    tags = []

    if len(club_tags) >= 2:
        home_code = TEAM_TAG_CODES.get(club_tags[0])
        away_code = TEAM_TAG_CODES.get(club_tags[1])
        if home_code and away_code:
            tags.append(f"#{home_code}vs{away_code}")

    for topic_tag in club_tags:
        label = TEAM_TAG_LABELS.get(topic_tag)
        if label:
            tags.append(_slug_hashtag(label))
    return _ordered_unique(tags)


def _extract_player_hashtags(item, max_players=3):
    raw_payload = item.get("raw_payload") or {}
    match_meta = raw_payload.get("match_metadata") or {}
    candidates = []

    for scorer in match_meta.get("scorers") or []:
        player = (scorer.get("player") or "").strip()
        if player:
            candidates.append(player)

    source_text = " ".join(
        [
            item.get("title") or "",
            item.get("summary") or "",
            item.get("story") or "",
        ]
    )
    for player_name in PLAYER_NAME_PATTERN.findall(source_text):
        if player_name in PLAYER_NAME_EXCLUSIONS:
            continue
        candidates.append(player_name)

    tags = []
    for player_name in _ordered_unique(candidates):
        hashtag = _slug_hashtag(player_name)
        if hashtag and hashtag not in tags:
            tags.append(hashtag)
        if len(tags) >= max_players:
            break
    return tags


def _extract_update_hashtags(item):
    topic_tags = item.get("topic_tags") or []
    tags = []
    for topic_tag in topic_tags:
        label = UPDATE_TAG_LABELS.get(topic_tag)
        if label:
            tags.append(_slug_hashtag(label))
    return _ordered_unique(tags)


def _build_news_hashtag_block(item):
    hashtags = []
    hashtags.extend(_extract_league_hashtags(item))
    hashtags.extend(_extract_team_hashtags(item))
    hashtags.extend(_extract_player_hashtags(item))
    hashtags.extend(_extract_update_hashtags(item))
    hashtags = _ordered_unique(hashtags)
    return " ".join(hashtags)


def build_watermark_overlay(width, height):
    watermark_asset_path = resolve_watermark_asset()

    overlay = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    margin = max(24, int(width * WATERMARK_MARGIN_RATIO))
    watermark = load_watermark_image(watermark_asset_path)

    target_width = min(max(int(width * WATERMARK_WIDTH_RATIO), WATERMARK_MIN_WIDTH), WATERMARK_MAX_WIDTH)
    scale = target_width / watermark.width
    target_height = max(1, int(watermark.height * scale))
    watermark = watermark.resize((target_width, target_height), Image.LANCZOS)

    x = width - target_width - margin
    y = margin

    # Improve contrast for light watermarks over bright source images.
    bg_x0 = x - WATERMARK_BG_PADDING
    bg_y0 = y - WATERMARK_BG_PADDING
    bg_x1 = x + target_width + WATERMARK_BG_PADDING
    bg_y1 = y + target_height + WATERMARK_BG_PADDING
    draw = ImageDraw.Draw(overlay)
    # Draw the background rounded rectangle for the watermark
    draw.rounded_rectangle(
        (bg_x0, bg_y0, bg_x1, bg_y1),
        radius=WATERMARK_BG_RADIUS,
        fill=(0, 0, 0, max(0, min(255, WATERMARK_BG_ALPHA))),
    )
    # Use paste with the watermark itself as the mask to preserve transparency
    overlay.paste(watermark, (x, y), watermark)
    return overlay


def build_league_logo_overlay(width, height, category):
    """Transparent overlay with the league logo in the top-left corner (the channel
    watermark is top-right). Fully transparent when there is no logo for the category."""
    overlay = Image.new("RGBA", (width, height), (255, 255, 255, 0))
    box = min(max(int(width * WATERMARK_WIDTH_RATIO), WATERMARK_MIN_WIDTH), WATERMARK_MAX_WIDTH)
    logo = load_league_logo(category, int(box * 1.5), box)  # wider than tall: Premier League is a wide logo
    if logo is None:
        return overlay
    margin = max(24, int(width * WATERMARK_MARGIN_RATIO))
    x, y = margin, margin
    draw = ImageDraw.Draw(overlay)
    draw.rounded_rectangle(
        (x - WATERMARK_BG_PADDING, y - WATERMARK_BG_PADDING,
         x + logo.width + WATERMARK_BG_PADDING, y + logo.height + WATERMARK_BG_PADDING),
        radius=WATERMARK_BG_RADIUS,
        fill=(255, 255, 255, 225),  # light plate: league logos are coloured and often dark
    )
    overlay.paste(logo, (x, y), logo)
    return overlay


def story_league_category(item):
    """Competition a story belongs to (same rule as the merged video sections), or None."""
    try:
        from youtube_digest import story_category  # lazy import avoids a circular import

        return story_category(item)
    except Exception as exc:
        print(f"Could not work out league for item {item.get('id')}: {exc!r}")
        return None


def create_watermarked_image(image_url, category=None):
    response = requests.get(image_url, timeout=NEWS_IMAGE_TIMEOUT, stream=True)
    response.raise_for_status()

    content_type = (response.headers.get("Content-Type") or "").lower()
    if not content_type.startswith("image/"):
        raise ValueError(f"Unsupported content type for image: {content_type or 'unknown'}")

    content_length = response.headers.get("Content-Length")
    if content_length:
        try:
            parsed_length = int(content_length)
        except (TypeError, ValueError):
            parsed_length = None
        if parsed_length and parsed_length > NEWS_IMAGE_MAX_BYTES:
            raise ValueError("Image is too large to process.")

    image_bytes = bytearray()
    try:
        for chunk in response.iter_content(chunk_size=NEWS_IMAGE_CHUNK_SIZE):
            if not chunk:
                continue
            image_bytes.extend(chunk)
            if len(image_bytes) > NEWS_IMAGE_MAX_BYTES:
                raise ValueError("Image is too large to process.")
    finally:
        response.close()

    with Image.open(BytesIO(bytes(image_bytes))) as original:
        width, height = original.size
        if width <= 0 or height <= 0:
            raise ValueError("Invalid image dimensions.")
        if width * height > NEWS_IMAGE_MAX_PIXELS:
            raise ValueError("Image dimensions are too large to process.")
        base = original.convert("RGBA")

    overlay = build_watermark_overlay(*base.size)
    if category:
        try:  # a logo problem must never stop the story from being posted
            overlay = Image.alpha_composite(overlay, build_league_logo_overlay(*base.size, category))
        except Exception as logo_exc:
            print(f"League logo skipped for {category}: {logo_exc!r}")
    watermarked = Image.alpha_composite(base, overlay).convert("RGB")

    temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
    temp_path = Path(temp_file.name)
    temp_file.close()
    watermarked.save(temp_path, format="JPEG", quality=92, optimize=True)
    return temp_path


def format_news_broadcast(item):
    # 1. Determine Category Emoji
    topic_tags = item.get("topic_tags") or []
    category_emoji = "📰"  # Default
    if "topic:transfer" in topic_tags:
        category_emoji = "✍️"
    elif "topic:injury" in topic_tags:
        category_emoji = "🏥"
    elif "topic:official" in topic_tags:
        category_emoji = "🚨"
    elif "topic:gossip" in topic_tags:
        category_emoji = "📉"
    elif "format:lineup_update" in topic_tags:
        category_emoji = "📋"

    raw_title = item.get("translated_title_am") or ""
    title = f"*{category_emoji} {escape_telegram_markdown(raw_title)}*" if raw_title else ""
    
    # The story may already include a machine-translated highlight on its own
    # first paragraph (see mark_review_item); show every paragraph.
    story = item.get("translated_story_am") or ""
    
    image_url = item.get("image_url") or ""
    source_name = escape_telegram_markdown(item.get("source_name") or "")
    source_line = f"Source: {source_name}" if source_name else ""
    hashtag_block = _build_news_hashtag_block(item)

    # Opta asks for a direct link back.
    is_opta = item.get("source_key") == "opta_analyst_rss"
    if is_opta and item.get("article_url"):
        source_line = f"{source_line}\n{escape_telegram_markdown(item['article_url'])}"

    lines = []
    if title:
        lines.append(title)
        lines.append("━━━━━━━━━━━━━━━━━━━━")
    
    if story:
        lines.append(escape_telegram_markdown(space_sentences(story)))
        
    if source_line:
        if lines:
            lines.append("")
        lines.append(source_line)
        
    if hashtag_block:
        if lines:
            lines.append("")
        lines.append(hashtag_block)
        
    caption = "\n".join(lines)
    
    # Handle caption limit: photo captions allow 1000 characters, plain messages 4096.
    hard_limit = TELEGRAM_CAPTION_LIMIT if image_url else TELEGRAM_TEXT_LIMIT
    if len(caption) > hard_limit:
        # Simple truncation for brevity in this implementation
        caption = caption[:hard_limit-3] + "..."

    if is_opta:  # the analysis goes out as a text message, not a 750-character caption
        caption = "\n".join(lines)[:TELEGRAM_TEXT_LIMIT]
    else:
        caption = compact_news_caption(caption, has_image=bool(image_url))
    limit_status = telegram_limit_status(
        caption,
        has_image=bool(image_url),
        target=TELEGRAM_NEWS_CAPTION_TARGET if image_url else None,
        max_lines=TELEGRAM_NEWS_MAX_LINES,
    )
    return {
        "image_url": image_url,
        "caption": caption,
        "limit_status": limit_status,
    }



NEWS_SOURCE_HEALTH_KEY = "news_source_health"


def _record_source_health(source_health):
    """Persist last per-source fetch outcome so a dead source is visible without Actions logs."""
    try:
        from datetime import datetime, timezone
        from store import set_bot_state_value

        payload = {
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "sources": source_health,
        }
        set_bot_state_value(NEWS_SOURCE_HEALTH_KEY, json.dumps(payload))
    except Exception as exc:  # monitoring must never break the pipeline
        print(f"Could not record news source health: {exc}")


def fetch_news_items():
    attempted_sources = []
    failed_sources = []
    collected_batches = []
    source_health = {}

    base_collectors = [
        ("bbc", fetch_bbc_football_rss),
        ("guardian", fetch_guardian_premier_league_rss),
        ("guardian_champions_league", fetch_guardian_champions_league_rss),
        ("guardian_europa_league", fetch_guardian_europa_league_rss),
        ("guardian_bundesliga", fetch_guardian_bundesliga_rss),
        ("guardian_la_liga", fetch_guardian_la_liga_rss),
        ("guardian_serie_a", fetch_guardian_serie_a_rss),
        ("sky_sports", fetch_sky_sports_premier_league_rss),
        ("sky_sports_football", fetch_sky_sports_football_rss),
        ("opta_analyst", fetch_opta_analyst_rss),
    ]

    jobs = []
    for source_name, collector in base_collectors:
        attempted_sources.append(source_name)
        jobs.append((source_name, collector))



    max_workers = max(1, min(NEWS_FETCH_MAX_WORKERS, len(jobs) or 1))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(job_fn): source_name
            for source_name, job_fn in jobs
        }
        for future in as_completed(future_map):
            source_name = future_map[future]
            try:
                source, raw_items = future.result()
                source_health[source_name] = {
                    "ok": True,
                    "source_key": source.get("source_key"),
                    "raw_items": len(raw_items or []),
                }
                if raw_items:
                    collected_batches.append((source, raw_items))
            except Exception as exc:
                response = getattr(exc, "response", None)
                failed_sources.append({"source": source_name, "error": str(exc)})
                source_health[source_name] = {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "http_status": getattr(response, "status_code", None),
                    "error": str(exc)[:300],
                }

    if not collected_batches:
        _record_source_health(source_health)
        raise RuntimeError("All news sources failed or returned no items.")

    source_breakdown = []
    normalized_items = []
    fetched_total = 0
    active_followups = list_follow_up_requests(status="active")


    for source, raw_items in collected_batches:
        fetched_total += len(raw_items)
        source_breakdown.append(
            {
                "source_key": source.get("source_key"),
                "source_name": source.get("source_name"),
                "source_url": source.get("source_url"),
                "fetched_count": len(raw_items),
            }
        )
        drops = {"missing_fields": 0, "excluded": 0, "too_short": 0}
        for health in source_health.values():
            if health.get("source_key") == source.get("source_key"):
                health["drops"] = drops
        for item in raw_items:
            title = (item.get("title") or "").strip()
            article_url = (item.get("article_url") or "").strip()
            summary = (item.get("summary") or "").strip()
            story = (item.get("story") or "").strip()
            best_copy = story if len(story) >= len(summary) else summary
            if not title or not article_url:
                drops["missing_fields"] += 1
                continue
            if is_excluded_news_item(item):
                drops["excluded"] += 1
                examples = drops.setdefault("excluded_examples", [])
                if len(examples) < 4:
                    match_info = excluded_news_match(item) or {}
                    match_info["title"] = title[:80]
                    examples.append(match_info)
                continue
            if len(best_copy) < MIN_NEWS_COPY_LENGTH:
                drops["too_short"] += 1
                continue
            normalized_items.append(
                normalize_news_item(
                    source_key=source["source_key"],
                    source_name=source["source_name"],
                    source_url=source["source_url"],
                    item=item,
                    followups=active_followups,
                )
            )

    # New fetches only need reviewable items; rejected feed junk should be dropped here.
    normalized_items = [item for item in normalized_items if item.get("review_status") == "filtered"]
    for health in source_health.values():
        if health.get("ok"):
            health["passed_review_filter"] = sum(
                1 for item in normalized_items if item.get("source_key") == health.get("source_key")
            )
    _record_source_health(source_health)

    bbc_source = next(
        (row for row in source_breakdown if row.get("source_key") == "bbc_football_rss"),
        None,
    )

    primary_source = bbc_source or (source_breakdown[0] if source_breakdown else {})

    deduped_items = {}
    for item in normalized_items:
        canonical_url = canonical_article_url(item.get("article_url"))
        item.setdefault("raw_payload", {})["canonical_article_url"] = canonical_url
        dedupe_key = canonical_url or item["content_hash"]
        existing_item = deduped_items.get(dedupe_key)
        
        if not existing_item:
            deduped_items[dedupe_key] = item
            continue
            
    existing_items = get_news_items_by_content_hashes(
        {item.get("content_hash") for item in deduped_items.values()}
    )
    existing_urls = get_news_items_by_article_urls(
        {item.get("article_url") for item in deduped_items.values()}
    )
    recent_items = get_existing_news_items_for_sources(
        {item.get("source_name") for item in deduped_items.values()}
    )
    recent_title_keys = set()
    hidden_title_keys = set()
    existing_canonical_urls = {
        canonical_article_url(url)
        for url in existing_urls
        if url
    }
    for row in recent_items:
        canonical_url = canonical_article_url(row.get("article_url"))
        if canonical_url:
            existing_canonical_urls.add(canonical_url)
        title_key = build_source_title_key(row.get("source_name"), row.get("title"))
        if not title_key:
            continue
        recent_title_keys.add(title_key)
        if is_user_hidden(row.get("notes")):
            hidden_title_keys.add(title_key)

    deduped_items = {
        dedupe_key: item
        for dedupe_key, item in deduped_items.items()
        if item.get("content_hash") not in existing_items
        and item.get("article_url") not in existing_urls
        and canonical_article_url(item.get("article_url")) not in existing_canonical_urls
        and not is_user_hidden((existing_items.get(item.get("content_hash")) or {}).get("notes"))
        and not is_user_hidden((existing_urls.get(item.get("article_url")) or {}).get("notes"))
        and build_source_title_key(item.get("source_name"), item.get("title")) not in hidden_title_keys
        and build_source_title_key(item.get("source_name"), item.get("title")) not in recent_title_keys
    }

    stored_items = upsert_news_items(list(deduped_items.values()))
    follow_up_match_count = sum(
        1
        for item in deduped_items.values()
        if ((item.get("raw_payload") or {}).get("follow_up_matches"))
    )
    return {
        "source": {
            "source_key": primary_source.get("source_key"),
            "source_name": primary_source.get("source_name"),
            "source_url": primary_source.get("source_url"),
        },
        "source_breakdown": source_breakdown,
        "attempted_sources": attempted_sources,
        "failed_sources": failed_sources,
        "fallback_used": any(
            row.get("source_key") != "bbc_football_rss"
            for row in source_breakdown
        ),
        "fetched_count": fetched_total,
        "normalized_count": len(normalized_items),
        "deduped_count": len(deduped_items),
        "stored_count": len(stored_items),
        "active_follow_up_count": len(active_followups),
        "follow_up_match_count": follow_up_match_count,
    }


def get_review_queue(limit=20, require_translation=False):
    return list_news_queue(
        statuses=["filtered", "approved", "translated"],
        limit=limit,
        require_translation=require_translation,
    )


MARK_PUBLISHED_MAX_ATTEMPTS = int(os.getenv("MARK_PUBLISHED_MAX_ATTEMPTS", "3"))
MARK_PUBLISHED_RETRY_DELAY_SECONDS = float(os.getenv("MARK_PUBLISHED_RETRY_DELAY_SECONDS", "2"))


def _mark_published_with_retry(**kwargs):
    """Record a successful Telegram post. The post cannot be undone, so a lost
    database write would re-broadcast the item on the next run: retry, and
    alert the admin if it still cannot be saved. mark_news_item returns None
    (it does not raise) when the update fails."""
    item_id = kwargs.get("item_id")
    for attempt in range(1, MARK_PUBLISHED_MAX_ATTEMPTS + 1):
        result = mark_news_item(**kwargs)
        if result:
            return result
        if attempt < MARK_PUBLISHED_MAX_ATTEMPTS:
            time.sleep(MARK_PUBLISHED_RETRY_DELAY_SECONDS * attempt)
    message = (
        f"News item {item_id} was posted to Telegram but could not be marked published "
        f"after {MARK_PUBLISHED_MAX_ATTEMPTS} attempts. It may be posted again; "
        "mark it published manually."
    )
    print(message)
    try:
        send_admin_alert(message)
    except Exception as alert_exc:
        print(f"Could not send admin alert: {alert_exc!r}")
    raise RuntimeError(message)


def _upload_news_short_to_youtube(audio_path, image_path, title, story, source_name, item_id, source_url=None):
    """Best-effort vertical Short upload. Never raises: Telegram delivery comes first."""
    if not youtube_enabled():
        return
    short_path = Path(audio_path).with_name(f"{Path(audio_path).stem}_short.mp4")
    try:
        duration = media_duration(audio_path)
        if duration > SHORT_MAX_SECONDS:
            print(f"Skipping YouTube Short for item {item_id}: {duration:.0f}s is too long for a Short.")
            return
        render_news_short(audio_path, short_path, image_path)
        description_parts = [story or ""]
        if source_name:
            description_parts.append(f"Source: {source_name}")
        if source_url:
            description_parts.append(source_url)
        description_parts.append("Narration is AI-generated (synthetic voice). Text is machine-translated.")
        description_parts.append("#Shorts #EPL #PremierLeague")
        result = upload_news_video(short_path, title, "\n\n".join(description_parts))
        if result:
            print(f"YouTube Short ok for item {item_id}: {result['url']} ({result['privacy']})")
            try:
                send_admin_alert(f"YouTube Short ({result['privacy']}): {result['url']}")
            except Exception as alert_exc:
                print(f"Could not send YouTube admin alert: {alert_exc!r}")
    except Exception as yt_exc:
        print(f"YouTube Short failed for item {item_id}: {yt_exc!r}")
    finally:
        short_path.unlink(missing_ok=True)


MAX_PUBLISH_AGE_HOURS = float(os.getenv("NEWS_MAX_PUBLISH_AGE_HOURS", "48"))
TOO_OLD_NOTE = "archive: too old to publish"


def _is_too_old_to_publish(item):
    stamp = item.get("published_at") or item.get("fetched_at")
    if not stamp:
        return False
    published = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - published > timedelta(hours=MAX_PUBLISH_AGE_HOURS)


def mark_review_item(
    item_id,
    status,
    translated_title_am=None,
    translated_story_am=None,
    notes=None,
    image_url=None,
    highlight_am=None,
):
    status = (status or "").strip().lower()
    if status != "published":
        return mark_news_item(
            item_id=item_id,
            status=status,
            translated_title_am=translated_title_am,
            translated_story_am=translated_story_am,
            notes=notes,
            image_url=image_url,
        )
    
    item = get_news_item(item_id)
    if not item:
        raise ValueError("News item not found.")
    if item.get("review_status") == "published":
        raise ValueError("News item is already published.")
    validate_status_transition(item.get("review_status"), status)

    # Stale stories are kept for analysis but never posted.
    if _is_too_old_to_publish(item):
        print(f"Not publishing item {item_id}: older than {MAX_PUBLISH_AGE_HOURS:g} hours.")
        return mark_news_item(
            item_id=item_id,
            status="rejected",
            notes=" | ".join(part for part in (item.get("notes"), TOO_OLD_NOTE) if part),
        )
    
    final_title = translated_title_am if translated_title_am is not None else item.get("translated_title_am")
    final_story = translated_story_am if translated_story_am is not None else item.get("translated_story_am")
    if not final_title or not final_story:
        raise ValueError("Publishing requires both an Amharic title and story.")
    
    # Combine highlight into story or notes to avoid DB schema changes
    if highlight_am:
        final_story = f"{highlight_am}\n\n{final_story}"

    payload = format_news_broadcast({
        **item,
        "image_url": image_url if image_url is not None else item.get("image_url"),
        "translated_title_am": final_title,
        "translated_story_am": final_story,
    })
    sent_message = None
    is_opta = item.get("source_key") == "opta_analyst_rss"
    if not is_opta:
        payload["caption"] = compact_news_caption(payload["caption"], has_image=bool(payload["image_url"]))
    
    local_image_path = None
    watermarked_image_path = None
    
    if payload["image_url"] and is_opta:
        # Too long for a photo caption: photo with the headline, then the full analysis.
        try:
            watermarked_image_path = create_watermarked_image(
                payload["image_url"], category=story_league_category(item)
            )
            local_image_path = watermarked_image_path
            send_telegram_photo_file(watermarked_image_path, f"*{escape_telegram_markdown(final_title)}*")
        except Exception as exc:
            print(f"Photo for Opta item {item_id} failed: {exc!r}")
        sent_message = send_telegram_message(payload["caption"], return_message=True)
    elif payload["image_url"]:
        try:
            watermarked_image_path = create_watermarked_image(
                payload["image_url"], category=story_league_category(item)
            )
            local_image_path = watermarked_image_path
            sent_message = send_telegram_photo_file(watermarked_image_path, payload["caption"], return_message=True)
        except Exception as exc:
            print(f"Watermark render/upload failed for item {item_id}: {exc}")
            try:
                sent_message = send_telegram_photo(payload["image_url"], payload["caption"], return_message=True)
            except Exception as photo_exc:
                print(f"Direct photo send failed for item {item_id}: {photo_exc}")
                sent_message = send_telegram_message(payload["caption"], return_message=True)
            
            try:
                img_temp = tempfile.NamedTemporaryFile(delete=False, suffix=".jpg")
                response = requests.get(payload["image_url"], timeout=20)
                response.raise_for_status()
                img_temp.write(response.content)
                img_temp.close()
                local_image_path = Path(img_temp.name)
            except Exception as download_exc:
                print(f"Failed to download raw image for video: {download_exc}")
    else:
        sent_message = send_telegram_message(payload["caption"], return_message=True)
        
    if not sent_message:
        if watermarked_image_path and watermarked_image_path.exists():
            watermarked_image_path.unlink(missing_ok=True)
        if local_image_path and local_image_path != watermarked_image_path and local_image_path.exists():
            local_image_path.unlink(missing_ok=True)
        raise RuntimeError("Telegram delivery failed. Check bot configuration.")
    
    try:
        # Voice the story once, without the sign-off. The Telegram video and
        # Short get the sign-off appended (cheap ffmpeg join); the end-of-run
        # merged video reuses this same narration instead of voicing it again.
        body_audio = synthesize_news_audio(final_title, final_story, signature=False)
        audio_path = with_signature(body_audio) if body_audio else None
        if body_audio:
            if local_image_path and Path(local_image_path).exists():
                try:
                    cache_story_media(item_id, body_audio, local_image_path)
                except Exception as cache_exc:
                    print(f"Could not cache media for merged video (item {item_id}): {cache_exc!r}")
            body_audio.unlink(missing_ok=True)
        if audio_path:
            video_path = audio_path.with_suffix('.mp4')
            image_for_video = local_image_path if local_image_path and local_image_path.exists() else None
            try:
                render_news_video(audio_path, video_path, image_path=image_for_video)
                send_telegram_video_file(video_path, caption=f"🔊 {final_title}")
                if image_for_video:  # skip black-frame videos (no image)
                    _upload_news_short_to_youtube(
                        audio_path, image_for_video, final_title, final_story,
                        item.get("source_name"), item_id,
                        item.get("article_url") if is_opta else None,
                    )
            except Exception as video_exc:
                # Audio-only is the last resort, not the normal path.
                print(f"Video generation/broadcast failed for item {item_id}: {video_exc}")
                send_telegram_audio_file(audio_path, caption=f"🔊 {final_title}")
            finally:
                video_path.unlink(missing_ok=True)

            audio_path.unlink(missing_ok=True)
    except Exception as audio_exc:
        print(f"Audio/Video broadcast failed for item {item_id}: {audio_exc}")
    finally:
        if watermarked_image_path and watermarked_image_path.exists():
            watermarked_image_path.unlink(missing_ok=True)
        if local_image_path and local_image_path != watermarked_image_path and local_image_path.exists():
            local_image_path.unlink(missing_ok=True)
            
    return _mark_published_with_retry(
        item_id=item_id,
        status=status,
        translated_title_am=final_title,
        translated_story_am=final_story,
        notes=notes,
        image_url=image_url,
    )



def sync_and_publish_news():
    """
    News pipeline without machine translation:
    1. Fetch new items from sources.
    2. Deduplicate and store in Supabase.
    3. Publish queued items that already have an Amharic title and story.
       Untranslated items are left in the queue for a human or a Claude run.
    """
    fetch_result = fetch_news_items()

    queue = get_review_queue(limit=50, require_translation=True)
    if not queue:
        return {
            "success": True,
            "processed": 0,
            "fetched": fetch_result.get("stored_count", 0),
            "message": "No translated news to publish.",
        }

    processed_count = 0
    failed_count = 0
    for item in queue:
        try:
            result = mark_review_item(
                item_id=item["id"],
                status="published",
                translated_title_am=item["translated_title_am"],
                translated_story_am=item["translated_story_am"],
            )
            if (result or {}).get("review_status") != "rejected":
                processed_count += 1
        except Exception as e:
            failed_count += 1
            print(f"Failed to publish item {item.get('id')}: {e}")

    return {
        "success": True,
        "processed": processed_count,
        "failed": failed_count,
        "fetched": fetch_result.get("stored_count", 0),
        "message": f"Fetched {fetch_result.get('stored_count', 0)} items, published {processed_count}, {failed_count} failed and left in queue.",
    }
