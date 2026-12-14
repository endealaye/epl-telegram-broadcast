import html
import os
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup


RSS_NS = {
    "media": "http://search.yahoo.com/mrss/",
    "content": "http://purl.org/rss/1.0/modules/content/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "atom": "http://www.w3.org/2005/Atom",
}
MEDIA_NS = {"media": RSS_NS["media"]}
IMAGE_META_PATTERNS = [
    re.compile(
        r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']twitter:image["\']',
        re.IGNORECASE,
    ),
]
ARTICLE_IMAGE_PATTERNS = [
    re.compile(
        r'<img[^>]+src=["\']([^"\']+)["\'][^>]+(?:data-testid|class)=["\'][^"\']*(?:hero|lead|main)[^"\']*["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<img[^>]+(?:data-testid|class)=["\'][^"\']*(?:hero|lead|main)[^"\']*["\'][^>]+src=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<source[^>]+srcset=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
    re.compile(
        r'<img[^>]+src=["\']([^"\']+)["\']',
        re.IGNORECASE,
    ),
]
SKY_IMAGE_HOST_PATTERNS = (
    "e0.365dm.com",
    "e1.365dm.com",
    "e2.365dm.com",
    "e3.365dm.com",
    "e4.365dm.com",
    "e5.365dm.com",
    "e6.365dm.com",
    "e7.365dm.com",
    "e8.365dm.com",
    "e9.365dm.com",
    "skysports.com",
)
ARTICLE_BODY_PATTERNS = [
    re.compile(r'"articleBody":"(.*?)"', re.IGNORECASE | re.DOTALL),
]
PARAGRAPH_PATTERNS = [
    re.compile(r'<p[^>]+data-testid=["\']paragraph["\'][^>]*>(.*?)</p>', re.IGNORECASE | re.DOTALL),
    re.compile(r'<p[^>]*>(.*?)</p>', re.IGNORECASE | re.DOTALL),
]
BOILERPLATE_PATTERNS = [
    re.compile(r"^BBC Homepage", re.IGNORECASE),
    re.compile(r"^Skip to content", re.IGNORECASE),
    re.compile(r"^Accessibility Help", re.IGNORECASE),
    re.compile(r"^Your account$", re.IGNORECASE),
    re.compile(r"^Home$", re.IGNORECASE),
    re.compile(r"^More menu$", re.IGNORECASE),
    re.compile(r"^Search BBC$", re.IGNORECASE),
    re.compile(r"^Close menu BBC Sport$", re.IGNORECASE),
    re.compile(r"^MenuHomeFootball", re.IGNORECASE),
    re.compile(r"^Full Sports A-Z", re.IGNORECASE),
    re.compile(r"^More from Sport", re.IGNORECASE),
    re.compile(r"^News Feeds$", re.IGNORECASE),
    re.compile(r"^Help & FAQs$", re.IGNORECASE),
    re.compile(r"^Scores & Fixtures$", re.IGNORECASE),
    re.compile(r"^Table$", re.IGNORECASE),
    re.compile(r"^Ask Me Anything$", re.IGNORECASE),
    re.compile(r"^Image source,", re.IGNORECASE),
    re.compile(r"^Image caption,", re.IGNORECASE),
    re.compile(r"^Published\d", re.IGNORECASE),
    re.compile(r"Comments$", re.IGNORECASE),
    re.compile(
        r"reporter\s*Published\s*\d+\s*(?:minutes?|hours?|days?)\s*ago\s*(?:\d+\s*Comments)?",
        re.IGNORECASE,
    ),
    re.compile(r"^Prefer the Guardian on Google$", re.IGNORECASE),
    re.compile(r"^Continue reading\.\.\.?$", re.IGNORECASE),
]
NAV_NOISE_PATTERNS = [
    re.compile(r"addEventListener\s*\(", re.IGNORECASE),
    re.compile(r"DOMContentLoaded", re.IGNORECASE),
    re.compile(r"The Guardian - Back to home", re.IGNORECASE),
    re.compile(r"USUS edition|UK edition|Australia edition|Europe edition|International edition", re.IGNORECASE),
    re.compile(r"Show moreHide expanded menu", re.IGNORECASE),
    re.compile(r"Search input", re.IGNORECASE),
    re.compile(r"View all News|View all Opinion|View all Sport|View all Culture|View all Lifestyle", re.IGNORECASE),
    re.compile(r"login\s*/\s*sign up", re.IGNORECASE),
    re.compile(r"Store Locator", re.IGNORECASE),
    re.compile(r"Advertise With Us", re.IGNORECASE),
    re.compile(r"Sky Impact|Sky Partnerships", re.IGNORECASE),
    re.compile(r"Terms\s*&\s*Conditions", re.IGNORECASE),
    re.compile(r'"\s*@context\s*"\s*:\s*"http://schema\.org"', re.IGNORECASE),
    re.compile(r'"@type"\s*:\s*"imageobject"', re.IGNORECASE),
    re.compile(r"(?:(?:shop|tickets|news|matches|tv|teams)\s*){4,}", re.IGNORECASE),
]
STRUCTURED_DATA_PATTERNS = [
    re.compile(r"\{[^{}]*\"@context\"\s*:\s*\"http://schema\.org\"[^{}]*\}", re.IGNORECASE | re.DOTALL),
    re.compile(r"\{[^{}]*\"@type\"\s*:\s*\"ImageObject\"[^{}]*\}", re.IGNORECASE | re.DOTALL),
]
EXCLUDED_NEWS_PATTERNS = [
    re.compile(r"\bwomen(?:'s|s)?\b", re.IGNORECASE),
    re.compile(r"\bwsl\b", re.IGNORECASE),
    re.compile(r"\bwcl\b", re.IGNORECASE),
    # Death notices (obituaries, tributes, funerals)
    re.compile(r"\b(?:dies|died|death|deaths)\b", re.IGNORECASE),
    re.compile(r"\bpass(?:es|ed)\s+away\b", re.IGNORECASE),
    re.compile(r"\bpassing of\b", re.IGNORECASE),
    re.compile(r"\bobituar(?:y|ies)\b", re.IGNORECASE),
    re.compile(r"\bfunerals?\b", re.IGNORECASE),
    re.compile(r"\bcondolences\b", re.IGNORECASE),
    re.compile(r"\bmourn\w*", re.IGNORECASE),
    re.compile(r"\brest in peace\b", re.IGNORECASE),
    re.compile(r"\bpa(?:y|ys|id|ying)\s+(?:their\s+)?tributes?\b", re.IGNORECASE),
    re.compile(r"\btributes?\s+(?:paid|pour|flood)\w*", re.IGNORECASE),
    re.compile(r"\bgays?\b", re.IGNORECASE),
    re.compile(r"\blesbians?\b", re.IGNORECASE),
    re.compile(r"\blgbt\w*", re.IGNORECASE),
    re.compile(r"\bqueer\b", re.IGNORECASE),
    re.compile(r"\bhomophob\w*", re.IGNORECASE),
    re.compile(r"\bbiphob\w*", re.IGNORECASE),
    re.compile(r"\btransphob\w*", re.IGNORECASE),
    re.compile(r"\btransgender\b", re.IGNORECASE),
    re.compile(r"\bhomosexual\w*", re.IGNORECASE),
    re.compile(r"\bsame[\s-]sex\b", re.IGNORECASE),
    re.compile(r"\bpride (?:match|month|game|flag|jersey|shirt|kit|parade)\b", re.IGNORECASE),
    re.compile(r"\brainbow laces\b", re.IGNORECASE),
    re.compile(r"\buwcl\b", re.IGNORECASE),
    re.compile(r"\blionesses\b", re.IGNORECASE),
    re.compile(r"\bunder[\s-]?21s?\b", re.IGNORECASE),
    re.compile(r"\bu[\s-]?21s?\b", re.IGNORECASE),
    re.compile(r"\bunder[\s-]?(?:1[0-9]|2[0-3])s?\b", re.IGNORECASE),
    re.compile(r"\bu[\s-]?(?:1[0-9]|2[0-3])s?\b", re.IGNORECASE),
    re.compile(r"\bpl2\b", re.IGNORECASE),
    re.compile(r"\bpremier league 2\b", re.IGNORECASE),
    re.compile(r"\bacademy\b", re.IGNORECASE),
    re.compile(r"\bdevelopment squad\b", re.IGNORECASE),
    re.compile(r"\byouth team\b", re.IGNORECASE),
    re.compile(r"\bjunior\b", re.IGNORECASE),
    re.compile(r"\bretail\b", re.IGNORECASE),
    re.compile(r"\bclub shop\b", re.IGNORECASE),
    re.compile(r"\bshop\b", re.IGNORECASE),
    re.compile(r"\bstore\b", re.IGNORECASE),
    re.compile(r"\bmerch(?:andise)?\b", re.IGNORECASE),
    re.compile(r"\bseason tickets?\b", re.IGNORECASE),
    re.compile(r"\bmembership\b", re.IGNORECASE),
    re.compile(r"\bhospitality\b", re.IGNORECASE),
    re.compile(r"\bstadium tour\b", re.IGNORECASE),
    re.compile(r"\bavailable now\b", re.IGNORECASE),
    re.compile(r"\btv information\b", re.IGNORECASE),
    re.compile(r"\bhow to follow\b", re.IGNORECASE),
    re.compile(r"\bhow to watch\b", re.IGNORECASE),
    re.compile(r"\bwatch live\b", re.IGNORECASE),
    re.compile(r"\blisten live\b", re.IGNORECASE),
    re.compile(r"\bfollow live\b", re.IGNORECASE),
    re.compile(r"\bradio & tv channel\b", re.IGNORECASE),
    re.compile(r"\bmatchday audio\b", re.IGNORECASE),
    re.compile(r"\bdaily knowledge\b", re.IGNORECASE),
    re.compile(r"\bfootball daily\b", re.IGNORECASE),
    re.compile(r"\bticket info(?:rmation)?\b", re.IGNORECASE),
    re.compile(r"\btickets? on sale\b", re.IGNORECASE),
    re.compile(r"\baway ticket\b", re.IGNORECASE),
    re.compile(r"\baway supporters? guide\b", re.IGNORECASE),
    re.compile(r"\bsupporters? guide\b", re.IGNORECASE),
    re.compile(r"\bmatchday guide\b", re.IGNORECASE),
    re.compile(r"\bkey matchday information\b", re.IGNORECASE),
    re.compile(r"\bofficial matchday guide\b", re.IGNORECASE),
    re.compile(r"\blancashire fa senior cup\b", re.IGNORECASE),
    re.compile(r"\b(?:county|senior)\s+cup\b", re.IGNORECASE),
    re.compile(r"\bpostponed\b", re.IGNORECASE),
    re.compile(r"\bfixture update\b", re.IGNORECASE),
    re.compile(r"\bbasketball\b", re.IGNORECASE),
    re.compile(r"\bboxing\b", re.IGNORECASE),
    re.compile(r"\bboxing greats?\b", re.IGNORECASE),
    re.compile(r"\bticket office update\b", re.IGNORECASE),
    re.compile(r"\bkeeping the faith\b", re.IGNORECASE),
    re.compile(r"\bvideo vault\b", re.IGNORECASE),
    re.compile(r"\binside the mind of\b", re.IGNORECASE),
    re.compile(r"\blitter picking\b", re.IGNORECASE),
    re.compile(r"\bi hope .* stays\b", re.IGNORECASE),
    re.compile(r"\blong beyond next season\b", re.IGNORECASE),
    re.compile(r"\bthings to know if going to\b", re.IGNORECASE),
    re.compile(r"\bwaiting list open\b", re.IGNORECASE),
    re.compile(r"\bfoundation\b", re.IGNORECASE),
    re.compile(r"\bcommunity patron\b", re.IGNORECASE),
    re.compile(r"\bmascot experience\b", re.IGNORECASE),
    re.compile(r"\btour de midlands\b", re.IGNORECASE),
    # Betting content (tipster columns, odds previews). Deliberately narrow: a bare
    # "bet" or "betting" would drop betting-ban news and the Sky Bet Championship.
    re.compile(r"\bbest[\s-]bets\b", re.IGNORECASE),
    re.compile(r"\bbetting[\s-](?:tips?|insights?|odds|preview|process)\b", re.IGNORECASE),
    re.compile(r"\btipsters?\b", re.IGNORECASE),
    re.compile(r"\bjones[\s-]knows\b", re.IGNORECASE),
    re.compile(r"/quiz/", re.IGNORECASE),
    re.compile(r"/sounds/play/", re.IGNORECASE),
    re.compile(r"/media-audio/", re.IGNORECASE),
    re.compile(r"/retail[-/]", re.IGNORECASE),
    # Highlights / video-link items (iPlayer, video pages): the story is a link, not news
    re.compile(r"/iplayer/", re.IGNORECASE),
    re.compile(r"/sport/av/", re.IGNORECASE),
    re.compile(r"/sport/[^\s]*/video/", re.IGNORECASE),
    re.compile(r"/videos?/", re.IGNORECASE),
]
# Matched against the title only, so a body that merely mentions "highlights"
# or "Match of the Day" doesn't get a real story dropped.
EXCLUDED_TITLE_PATTERNS = [
    re.compile(r"^\s*watch\b", re.IGNORECASE),
    re.compile(r"\bhighlights\b", re.IGNORECASE),
    re.compile(r"^\s*match of the day\b", re.IGNORECASE),
    re.compile(r"\bmotd\b", re.IGNORECASE),
    re.compile(r"\bfull[\s-]?match replay\b", re.IGNORECASE),
    re.compile(r"\bgoals? and highlights\b", re.IGNORECASE),
]
BYLINE_PATTERN = re.compile(
    r"^[A-Z][A-Za-z\s'-]+(?:reporter|writer|correspondent|editor)\s*"
    r"Published\s*\d+\s*(?:minutes?|hours?|days?)\s*ago\s*"
    r"(?:\d+\s*Comments\s*)?",
    re.IGNORECASE,
)

# Trailing/embedded site chrome that rides along with scraped article text —
# not part of the article, shouldn't be translated as if it were.
CONTENT_CHROME_PATTERNS = [
    re.compile(r"Prefer the Guardian on Google\s*", re.IGNORECASE),
    re.compile(r"Continue reading\.\.\.\s*", re.IGNORECASE),
    re.compile(r"Continue reading\s*$", re.IGNORECASE),
]

BBC_FOOTBALL_SOURCE = {
    "source_key": "bbc_football_rss",
    "source_name": "BBC Sport Football",
    "source_url": "https://feeds.bbci.co.uk/sport/football/rss.xml",
}



BOT_USER_AGENT = "epl-telegram-broadcast/1.0 (+https://github.com/endealaye/epl-telegram-broadcast)"
RSS_CONNECT_TIMEOUT = float(os.getenv("NEWS_RSS_CONNECT_TIMEOUT", "5"))
RSS_READ_TIMEOUT = float(os.getenv("NEWS_RSS_READ_TIMEOUT", "10"))
RSS_TIMEOUT = (RSS_CONNECT_TIMEOUT, RSS_READ_TIMEOUT)
RSS_MAX_ITEMS_CORE = int(os.getenv("NEWS_RSS_MAX_ITEMS_CORE", "25"))
RSS_MAX_ITEMS_CLUB = int(os.getenv("NEWS_RSS_MAX_ITEMS_CLUB", "10"))
NEWS_ENRICH_MAX_WORKERS = int(os.getenv("NEWS_ENRICH_MAX_WORKERS", "2"))
NEWS_ARTICLE_TIMEOUT = (float(os.getenv("NEWS_ARTICLE_CONNECT_TIMEOUT", "5")), float(os.getenv("NEWS_ARTICLE_READ_TIMEOUT", "10")))
NEWS_IMAGE_VALIDATE_TIMEOUT = (
    float(os.getenv("NEWS_IMAGE_VALIDATE_CONNECT_TIMEOUT", "3")),
    float(os.getenv("NEWS_IMAGE_VALIDATE_READ_TIMEOUT", "5")),
)
NEWS_ARTICLE_MAX_BYTES = int(os.getenv("NEWS_ARTICLE_MAX_BYTES", str(1_200_000)))
NEWS_ARTICLE_CHUNK_SIZE = int(os.getenv("NEWS_ARTICLE_CHUNK_SIZE", str(64 * 1024)))

GUARDIAN_PREMIER_LEAGUE_SOURCE = {
    "source_key": "guardian_premier_league_rss",
    "source_name": "The Guardian Premier League",
    "source_url": "https://www.theguardian.com/football/premierleague/rss",
}

GUARDIAN_CHAMPIONS_LEAGUE_SOURCE = {
    "source_key": "guardian_champions_league_rss",
    "source_name": "The Guardian Champions League",
    "source_url": "https://www.theguardian.com/football/championsleague/rss",
}

GUARDIAN_EUROPA_LEAGUE_SOURCE = {
    "source_key": "guardian_europa_league_rss",
    "source_name": "The Guardian Europa League",
    "source_url": "https://www.theguardian.com/football/europa-league/rss",
}
# The Guardian's Europa League tag slug is unverified; try these in order and
# use the first that responds (/football/europaleague/rss was a 404).
GUARDIAN_EUROPA_LEAGUE_URL_CANDIDATES = [
    "https://www.theguardian.com/football/europa-league/rss",
    "https://www.theguardian.com/football/uefa-europa-league/rss",
    "https://www.theguardian.com/football/uefaeuropaleague/rss",
]

# Domestic leagues beyond the Premier League. The Guardian tag slugs below could not
# be checked from the build environment (the feeds were blocked there), so each league
# lists candidates and the fetcher uses the first one that does not 404, same as the
# Europa League feed above. Source keys carry the league name ("bundesliga", "la_liga",
# "serie_a") because youtube_digest.story_category and news_store both read it.
GUARDIAN_BUNDESLIGA_SOURCE = {
    "source_key": "guardian_bundesliga_rss",
    "source_name": "The Guardian Bundesliga",
    "source_url": "https://www.theguardian.com/football/bundesligafootball/rss",
}
GUARDIAN_BUNDESLIGA_URL_CANDIDATES = [
    "https://www.theguardian.com/football/bundesligafootball/rss",
    "https://www.theguardian.com/football/bundesliga/rss",
]

GUARDIAN_LA_LIGA_SOURCE = {
    "source_key": "guardian_la_liga_rss",
    "source_name": "The Guardian La Liga",
    "source_url": "https://www.theguardian.com/football/laligafootball/rss",
}
GUARDIAN_LA_LIGA_URL_CANDIDATES = [
    "https://www.theguardian.com/football/laligafootball/rss",
    "https://www.theguardian.com/football/la-liga/rss",
]

GUARDIAN_SERIE_A_SOURCE = {
    "source_key": "guardian_serie_a_rss",
    "source_name": "The Guardian Serie A",
    "source_url": "https://www.theguardian.com/football/serie-a/rss",
}
GUARDIAN_SERIE_A_URL_CANDIDATES = [
    "https://www.theguardian.com/football/serie-a/rss",
    "https://www.theguardian.com/football/serieafootball/rss",
]

SKY_SPORTS_PREMIER_LEAGUE_SOURCE = {
    "source_key": "sky_sports_premier_league_rss",
    "source_name": "Sky Sports Premier League",
    "source_url": "https://www.skysports.com/rss/11661",
}

SKY_SPORTS_FOOTBALL_SOURCE = {
    "source_key": "sky_sports_football_rss",
    "source_name": "Sky Sports Football",
    "source_url": "https://www.skysports.com/rss/11095",
}

OPTA_ANALYST_SOURCE = {
    "source_key": "opta_analyst_rss",
    "source_name": "Opta data via Opta Analyst",
    "source_url": "https://theanalyst.com/feed",
}
# Post-match pieces only, one per game: /articles/<home>-vs-<away>-stats-<competition>-<date>
# Add a league by adding its slug to the competition group below.
OPTA_MATCH_SLUG = re.compile(
    r"/articles/(?P<match>[a-z0-9-]+-vs-[a-z0-9-]+?)-stats-(?:uefa-)?"
    r"(?P<competition>premier-league|champions-league)(?=-|/|$)"
)
OPTA_STAT_PATTERN = re.compile(r"\bxG\b|expected goals|\bshots\b|\battempts\b", re.IGNORECASE)

PREMIER_LEAGUE_CLUB_RSS_SOURCES = [
    {"source_key": "club_arsenal_rss", "source_name": "Arsenal", "source_url": "https://www.arsenal.com/rss.xml"},
    {"source_key": "club_bournemouth_rss", "source_name": "Bournemouth", "source_url": "https://www.afcb.co.uk/rss.xml"},
    {"source_key": "club_brighton_rss", "source_name": "Brighton", "source_url": "https://www.brightonandhovealbion.com/rss"},
    {"source_key": "club_burnley_rss", "source_name": "Burnley", "source_url": "https://www.burnleyfootballclub.com/rss.xml"},
    {"source_key": "club_crystal_palace_rss", "source_name": "Crystal Palace", "source_url": "https://www.cpfc.co.uk/rss.xml"},
    {"source_key": "club_everton_rss", "source_name": "Everton", "source_url": "https://www.evertonfc.com/rss.xml"},
    {"source_key": "club_fulham_rss", "source_name": "Fulham", "source_url": "https://www.fulhamfc.com/rss.xml"},
    {"source_key": "club_manchester_united_rss", "source_name": "Manchester United", "source_url": "https://www.manutd.com/rss"},
    {"source_key": "club_sunderland_rss", "source_name": "Sunderland", "source_url": "https://www.safc.com/rss.xml"},
    {"source_key": "club_wolves_rss", "source_name": "Wolves", "source_url": "https://www.wolves.co.uk/news/rss"},
]


def extract_tag_values(item_element):
    tags = []
    for category in item_element.findall("category"):
        value = (category.text or "").strip()
        if not value:
            value = (category.get("term") or "").strip()
        if value:
            tags.append(value)
    for category in item_element.findall("atom:category", RSS_NS):
        value = (category.get("term") or "").strip() or (category.text or "").strip()
        if value:
            tags.append(value)
    return tags


def element_text(element):
    if element is None:
        return ""
    text = "".join(element.itertext())
    return (text or "").strip()


def get_text_candidates(item_element, paths):
    values = []
    for path in paths:
        node = item_element.find(path, RSS_NS)
        if node is not None:
            raw = element_text(node)
            if raw:
                values.append(raw)
        direct = (item_element.findtext(path, default="", namespaces=RSS_NS) or "").strip()
        if direct:
            values.append(direct)
    return values


def normalize_text_candidate(value):
    return strip_html(value)


def extract_entry_link(item_element):
    direct_link = (item_element.findtext("link") or "").strip()
    if direct_link:
        return direct_link

    atom_link = item_element.find("atom:link", RSS_NS)
    if atom_link is None:
        atom_link = item_element.find("link")
    if atom_link is not None:
        href = (atom_link.get("href") or "").strip()
        if href:
            return href
    return ""


def extract_entry_author(item_element):
    candidates = get_text_candidates(
        item_element,
        [
            "author",
            "dc:creator",
            "{http://purl.org/dc/elements/1.1/}creator",
            "atom:author/atom:name",
            "author/name",
        ],
    )
    for candidate in candidates:
        normalized = normalize_text_candidate(candidate)
        if normalized:
            return normalized
    return None


def extract_summary_and_story(item_element):
    summary_candidates = get_text_candidates(
        item_element,
        [
            "description",
            "summary",
            "atom:summary",
            "media:description",
        ],
    )
    content_candidates = get_text_candidates(
        item_element,
        [
            "content:encoded",
            "{http://purl.org/rss/1.0/modules/content/}encoded",
            "content",
            "atom:content",
        ],
    )

    summary = None
    for candidate in summary_candidates:
        cleaned = normalize_text_candidate(candidate)
        if is_navigation_or_script_noise(cleaned):
            continue
        if cleaned:
            summary = cleaned
            break

    story = None
    for candidate in content_candidates:
        cleaned = normalize_text_candidate(candidate)
        if is_navigation_or_script_noise(cleaned):
            continue
        if cleaned:
            story = cleaned
            break

    if not summary and story:
        summary = story
    if summary and story and story == summary:
        story = None
    return summary or "", story


def extract_image_url(item_element):
    candidates = []
    base_url = extract_entry_link(item_element) or ""
    for node in item_element.findall("media:content", MEDIA_NS):
        url = (node.get("url") or "").strip()
        if not url:
            continue
        width = node.get("width")
        try:
            width_value = int(width) if width else 0
        except (TypeError, ValueError):
            width_value = 0
        candidates.append((width_value, url))

    for node in item_element.findall("media:thumbnail", MEDIA_NS):
        url = (node.get("url") or "").strip()
        if not url:
            continue
        width = node.get("width")
        try:
            width_value = int(width) if width else 0
        except (TypeError, ValueError):
            width_value = 0
        candidates.append((width_value, url))

    enclosure = item_element.find("enclosure")
    if enclosure is not None and enclosure.get("type", "").startswith("image/") and enclosure.get("url"):
        candidates.append((0, enclosure.get("url").strip()))

    html_candidates = get_text_candidates(
        item_element,
        [
            "description",
            "summary",
            "atom:summary",
            "content:encoded",
            "{http://purl.org/rss/1.0/modules/content/}encoded",
            "content",
            "atom:content",
        ],
    )
    for html_candidate in html_candidates:
        for pattern in ARTICLE_IMAGE_PATTERNS:
            match = pattern.search(html_candidate)
            if not match:
                continue
            if "srcset" in pattern.pattern:
                image_url = choose_best_srcset_url(match.group(1), base_url)
            else:
                raw_value = (match.group(1) or "").strip().split()[0]
                image_url = clean_image_url(raw_value, base_url)
            if image_url:
                candidates.append((0, image_url))
                break

    if not candidates:
        return None
    candidates.sort(key=lambda row: row[0], reverse=True)
    return candidates[0][1]


def srcset_candidates(value, base_url):
    candidates = []
    if not value:
        return candidates

    for raw_candidate in html.unescape(value).split(","):
        parts = raw_candidate.strip().split()
        if not parts:
            continue
        image_url = clean_image_url(parts[0], base_url)
        if not image_url:
            continue

        width = 0
        if len(parts) > 1:
            descriptor = parts[1].strip().lower()
            if descriptor.endswith("w"):
                try:
                    width = int(descriptor[:-1])
                except ValueError:
                    width = 0
            elif descriptor.endswith("x"):
                try:
                    width = int(float(descriptor[:-1]) * 1000)
                except ValueError:
                    width = 0

        if not width:
            size_match = re.search(r"/(\d{2,4})x(\d{2,4})/", urlparse(image_url).path or "")
            if size_match:
                width = int(size_match.group(1))
        candidates.append((width, image_url))
    return candidates


def choose_best_srcset_url(value, base_url):
    candidates = srcset_candidates(value, base_url)
    if not candidates:
        return None
    candidates.sort(key=lambda row: row[0], reverse=True)
    return candidates[0][1]


def clean_image_url(value, base_url):
    if not value:
        return None
    value = html.unescape(value).strip()
    if not value:
        return None
    return urljoin(base_url, value)


def is_sky_image_url(url):
    host = (urlparse(url).netloc or "").lower()
    return any(pattern in host for pattern in SKY_IMAGE_HOST_PATTERNS)


BLOCKED_PROBE_STATUSES = {401, 403, 405}


def _is_guardian_image_url(url):
    return "guim.co.uk" in (urlparse(url).netloc or "").lower()


def image_url_is_reachable(url, session):
    if not url:
        return False
    # Guardian's CDN often refuses HEAD/GET probes from CI hosts while serving
    # Telegram's fetcher fine. Posting falls back to text if the image fails.
    trust_blocked_probe = _is_guardian_image_url(url)
    try:
        response = session.head(url, timeout=NEWS_IMAGE_VALIDATE_TIMEOUT, allow_redirects=True)
        content_type = (response.headers.get("Content-Type") or "").lower()
        if response.ok and content_type.startswith("image/"):
            return True
        if trust_blocked_probe and response.status_code in BLOCKED_PROBE_STATUSES:
            return True
        if response.status_code not in {403, 405} and content_type and not content_type.startswith("image/"):
            return False
    except requests.RequestException:
        pass

    try:
        response = session.get(url, timeout=NEWS_IMAGE_VALIDATE_TIMEOUT, stream=True)
        content_type = (response.headers.get("Content-Type") or "").lower()
        ok = response.ok and content_type.startswith("image/")
        if not ok and trust_blocked_probe and response.status_code in BLOCKED_PROBE_STATUSES:
            ok = True
        response.close()
        return ok
    except requests.RequestException:
        return False


def validated_image_url(url, session):
    if not url:
        return None
    return url if image_url_is_reachable(url, session) else None


def upscale_image_url(url):
    if not url:
        return url

    parsed = urlparse(url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    host = (parsed.netloc or "").lower()
    path = parsed.path or ""

    # Guardian/Source images often expose size via query params.
    if "guim.co.uk" in host or "guardian" in host:
        # Signed URLs (s=<signature>) are only valid for the exact parameters
        # they were signed with; rewriting width/fit invalidates them.
        if query.get("s") not in (None, "", "none"):
            return url
        for key in ("width", "w", "fit"):
            if key in query:
                query.pop(key, None)
        query["width"] = "1200"
        query["quality"] = query.get("quality", "85")
        return urlunparse(parsed._replace(query=urlencode(query)))

    # Sky image URLs expose fixed generated folder sizes. Rewriting them to
    # arbitrary 1200x800 paths often creates URLs that do not exist.
    if is_sky_image_url(url):
        return url

    # Generic thumbnail path upsizing (e.g. .../300x200/... -> .../1200x800/...)
    bigger = re.sub(r"/(\d{2,4})x(\d{2,4})/", "/1200x800/", path)
    if bigger != path:
        return urlunparse(parsed._replace(path=bigger))

    return url


def strip_html(value):
    cleaned = value or ""
    cleaned = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", cleaned)
    for pattern in STRUCTURED_DATA_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = cleaned.replace("\\n", "\n").replace("\\\"", '"')
    return re.sub(r"\s+", " ", cleaned).strip()


def is_boilerplate_paragraph(paragraph):
    if not paragraph:
        return True
    if len(paragraph) < 40:
        return True
    return any(pattern.search(paragraph) for pattern in BOILERPLATE_PATTERNS)


def dedupe_story_blocks(blocks):
    unique_blocks = []
    seen_normalized = set()
    for block in blocks:
        normalized = re.sub(r"\s+", " ", block).strip().lower()
        if not normalized or normalized in seen_normalized:
            continue
        seen_normalized.add(normalized)
        unique_blocks.append(block)

    if len(unique_blocks) >= 2 and len(unique_blocks) % 2 == 0:
        midpoint = len(unique_blocks) // 2
        if unique_blocks[:midpoint] == unique_blocks[midpoint:]:
            return unique_blocks[:midpoint]

    return unique_blocks


def normalize_space(value):
    return re.sub(r"\s+", " ", value or "").strip()


def is_navigation_or_script_noise(text):
    content = normalize_space(text)
    if not content:
        return True
    matches = sum(1 for pattern in NAV_NOISE_PATTERNS if pattern.search(content))
    return matches >= 2


def is_excluded_news_item(item):
    title = item.get("title") or ""
    summary = item.get("summary") or ""
    story = item.get("story") or ""
    article_url = item.get("article_url") or ""
    topic_tags = item.get("topic_tags") or []
    tags_text = " ".join(str(tag) for tag in topic_tags)
    corpus = " ".join([title, summary, story, article_url, tags_text])
    if any(pattern.search(title) for pattern in EXCLUDED_TITLE_PATTERNS):
        return True
    return any(pattern.search(corpus) for pattern in EXCLUDED_NEWS_PATTERNS)


def excluded_news_match(item):
    """Diagnostic twin of is_excluded_news_item: which pattern matched, in which field, with context."""
    fields = {
        "title": item.get("title") or "",
        "summary": item.get("summary") or "",
        "story": item.get("story") or "",
        "url": item.get("article_url") or "",
        "tags": " ".join(str(tag) for tag in (item.get("topic_tags") or [])),
    }
    for pattern in EXCLUDED_TITLE_PATTERNS:
        match = pattern.search(fields["title"])
        if match:
            return {
                "pattern": pattern.pattern,
                "field": "title",
                "context": fields["title"],
                "story_len": len(fields["story"]),
            }
    for pattern in EXCLUDED_NEWS_PATTERNS:
        for field, text in fields.items():
            match = pattern.search(text)
            if match:
                start = max(0, match.start() - 40)
                return {
                    "pattern": pattern.pattern,
                    "field": field,
                    "context": text[start:match.end() + 40],
                    "story_len": len(fields["story"]),
                }
    return None


def clean_story_text(story, title=None, summary=None):
    if not story:
        return None

    story = normalize_space(story)
    for prefix in (title, summary):
        normalized_prefix = normalize_space(prefix)
        if normalized_prefix and story.startswith(normalized_prefix):
            story = story[len(normalized_prefix):].strip(" :-")

    story = BYLINE_PATTERN.sub("", story).strip()
    for pattern in CONTENT_CHROME_PATTERNS:
        story = pattern.sub("", story).strip()
    story = re.sub(r"\s+", " ", story).strip()
    for pattern in STRUCTURED_DATA_PATTERNS:
        story = pattern.sub(" ", story).strip()
    if is_navigation_or_script_noise(story):
        return None
    return story or None


def fetch_article_html(article_url, session):
    try:
        response = session.get(article_url, timeout=NEWS_ARTICLE_TIMEOUT, stream=True)
        response.raise_for_status()
        content_type = (response.headers.get("Content-Type") or "").lower()
        if content_type and "text/html" not in content_type:
            response.close()
            return None, article_url
        body = bytearray()
        for chunk in response.iter_content(chunk_size=NEWS_ARTICLE_CHUNK_SIZE):
            if not chunk:
                continue
            body.extend(chunk)
            if len(body) >= NEWS_ARTICLE_MAX_BYTES:
                break
        response.close()
    except requests.RequestException:
        return None, article_url
    return body.decode(response.encoding or "utf-8", errors="ignore"), response.url


def extract_article_image_url(body, base_url):
    if not body:
        return None

    for pattern in IMAGE_META_PATTERNS:
        match = pattern.search(body)
        if match:
            return clean_image_url(match.group(1), base_url)

    for pattern in ARTICLE_IMAGE_PATTERNS:
        match = pattern.search(body)
        if match:
            if "srcset" in pattern.pattern:
                return choose_best_srcset_url(match.group(1), base_url)
            return clean_image_url(match.group(1), base_url)

    return None


MAX_FALLBACK_PARAGRAPH_CHARS = 2500


def extract_scoped_article_paragraphs(body):
    """Sky Sports pages no longer carry articleBody JSON, and a page-wide <p> scrape pulls in
    the site nav and footer ("Women's Super League...", "Store Locator"). Read only the paragraphs
    inside the article body container instead."""
    if not body or "sdc-article-body" not in body:
        return []
    try:
        soup = BeautifulSoup(body, "html.parser")
    except Exception:
        return []
    paragraphs = []
    for container in soup.select("[class*='sdc-article-body']"):
        for node in container.find_all("p"):
            paragraph = strip_html(str(node))
            if not paragraph or len(paragraph) > MAX_FALLBACK_PARAGRAPH_CHARS:
                continue
            if is_boilerplate_paragraph(paragraph) or is_navigation_or_script_noise(paragraph):
                continue
            if paragraph not in paragraphs:
                paragraphs.append(paragraph)
    return paragraphs


def extract_article_story(body, title=None, summary=None):
    if not body:
        return None

    for pattern in ARTICLE_BODY_PATTERNS:
        match = pattern.search(body)
        if match:
            story = clean_story_text(
                strip_html(match.group(1)),
                title=title,
                summary=summary,
            )
            if story and len(story) > 120 and not is_boilerplate_paragraph(story):
                return story

    paragraphs = extract_scoped_article_paragraphs(body)
    if not paragraphs and "sdc-site-" in body:
        # Sky Sports page with no article container (live blogs, team hubs): a page-wide <p>
        # scrape returns only site nav/footer, so keep the feed's own summary instead.
        return None
    for pattern in PARAGRAPH_PATTERNS if not paragraphs else []:
        matches = pattern.findall(body)
        for raw_paragraph in matches:
            paragraph = strip_html(raw_paragraph)
            if len(paragraph) > MAX_FALLBACK_PARAGRAPH_CHARS:
                continue
            if is_boilerplate_paragraph(paragraph):
                continue
            if is_navigation_or_script_noise(paragraph):
                continue
            if paragraph not in paragraphs:
                paragraphs.append(paragraph)
        if len(paragraphs) >= 3:
            break

    paragraphs = dedupe_story_blocks(paragraphs)
    if paragraphs:
        return clean_story_text(
            "\n\n".join(paragraphs[:5]),
            title=title,
            summary=summary,
        )

    return None


def enrich_item_image(item, session):
    article_url = item.get("article_url")
    if not article_url:
        return item

    body, resolved_url = fetch_article_html(article_url, session)
    article_image_url = extract_article_image_url(body, resolved_url)
    if article_image_url:
        item["image_url"] = upscale_image_url(article_image_url)
    elif item.get("image_url"):
        item["image_url"] = upscale_image_url(item["image_url"])
    item["image_url"] = validated_image_url(item.get("image_url"), session)
    story = extract_article_story(
        body,
        title=item.get("title"),
        summary=item.get("summary"),
    )
    if story:
        item["story"] = story

    return item


def _build_rss_items(root, max_items=None):
    items = []

    entries = root.findall("./channel/item")
    if not entries:
        entries = root.findall("./item")
    if not entries:
        entries = root.findall("./{http://www.w3.org/2005/Atom}entry")
    if not entries:
        entries = root.findall("./entry")

    for entry in entries:
        summary, story = extract_summary_and_story(entry)
        title_candidates = get_text_candidates(entry, ["title", "atom:title"])
        published_candidates = get_text_candidates(
            entry,
            [
                "pubDate",
                "atom:published",
                "atom:updated",
                "updated",
                "dc:date",
            ],
        )
        title = ""
        for candidate in title_candidates:
            cleaned = normalize_text_candidate(candidate)
            if cleaned:
                title = cleaned
                break

        item = {
            "title": title,
            "summary": summary,
            "story": story,
            "article_url": extract_entry_link(entry),
            "image_url": upscale_image_url(extract_image_url(entry)),
            "published_at": published_candidates[0] if published_candidates else "",
            "author": extract_entry_author(entry),
            "language": "en",
            "topic_tags": extract_tag_values(entry),
        }
        if is_excluded_news_item(item):
            continue
        items.append(item)
        if max_items and len(items) >= max_items:
            break
    return items


def _fetch_rss_source(source_config, enrich=True, max_items=None):
    with requests.Session() as session:
        session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0 Safari/537.36"
                )
            }
        )
        # The Guardian returns 403 to a bot posing as a browser; identify ourselves.
        if "theguardian.com" in source_config["source_url"]:
            session.headers["User-Agent"] = BOT_USER_AGENT

        response = session.get(source_config["source_url"], timeout=RSS_TIMEOUT)
        response.raise_for_status()

        root = ET.fromstring(response.content)
        items = _build_rss_items(root, max_items=max_items)

        if not enrich or not items:
            for item in items:
                item["image_url"] = validated_image_url(item.get("image_url"), session)
            return source_config, items

        enriched_items = [None] * len(items)
        max_workers = max(1, min(NEWS_ENRICH_MAX_WORKERS, len(items)))
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(enrich_item_image, item, session): index
                for index, item in enumerate(items)
            }
            for future in as_completed(futures):
                enriched_items[futures[future]] = future.result()

        return source_config, enriched_items


def fetch_bbc_football_rss():
    return _fetch_rss_source(BBC_FOOTBALL_SOURCE, enrich=True, max_items=RSS_MAX_ITEMS_CORE)





def fetch_guardian_premier_league_rss():
    return _fetch_rss_source(GUARDIAN_PREMIER_LEAGUE_SOURCE, enrich=True, max_items=RSS_MAX_ITEMS_CORE)


def fetch_guardian_champions_league_rss():
    return _fetch_rss_source(GUARDIAN_CHAMPIONS_LEAGUE_SOURCE, enrich=True, max_items=RSS_MAX_ITEMS_CORE)


def fetch_guardian_europa_league_rss():
    last_error = None
    for url in GUARDIAN_EUROPA_LEAGUE_URL_CANDIDATES:
        source = {**GUARDIAN_EUROPA_LEAGUE_SOURCE, "source_url": url}
        try:
            return _fetch_rss_source(source, enrich=True, max_items=RSS_MAX_ITEMS_CORE)
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) != 404:
                raise
            last_error = exc
    raise last_error


def _fetch_first_working_rss(source_config, url_candidates):
    """Try each candidate URL in order; only a 404 moves on to the next one."""
    last_error = None
    for url in url_candidates:
        try:
            return _fetch_rss_source({**source_config, "source_url": url}, enrich=True, max_items=RSS_MAX_ITEMS_CORE)
        except requests.HTTPError as exc:
            if getattr(exc.response, "status_code", None) != 404:
                raise
            last_error = exc
    raise last_error


def fetch_guardian_bundesliga_rss():
    return _fetch_first_working_rss(GUARDIAN_BUNDESLIGA_SOURCE, GUARDIAN_BUNDESLIGA_URL_CANDIDATES)


def fetch_guardian_la_liga_rss():
    return _fetch_first_working_rss(GUARDIAN_LA_LIGA_SOURCE, GUARDIAN_LA_LIGA_URL_CANDIDATES)


def fetch_guardian_serie_a_rss():
    return _fetch_first_working_rss(GUARDIAN_SERIE_A_SOURCE, GUARDIAN_SERIE_A_URL_CANDIDATES)


def fetch_sky_sports_premier_league_rss():
    return _fetch_rss_source(SKY_SPORTS_PREMIER_LEAGUE_SOURCE, enrich=True, max_items=RSS_MAX_ITEMS_CORE)


def fetch_sky_sports_football_rss():
    return _fetch_rss_source(SKY_SPORTS_FOOTBALL_SOURCE, enrich=True, max_items=RSS_MAX_ITEMS_CORE)


def fetch_rss_source(source_config, enrich=False, max_items=None):
    return _fetch_rss_source(source_config, enrich=enrich, max_items=max_items)


def opta_match_info(article_url):
    """(match key, competition tag) for a post-match stats article, else None."""
    found = OPTA_MATCH_SLUG.search((article_url or "").lower())
    if not found or re.search(r"preview|prediction", found.string):
        return None
    competition = found.group("competition").replace("-", "_")
    return (found.group("match"), competition), f"competition:{competition}"


def extract_opta_short_story(body):
    """Opening paragraph plus up to two paragraphs carrying the match numbers.
    Deliberately short: the post is a summary that links back, not the article."""
    if not body:
        return None
    soup = BeautifulSoup(body, "html.parser")
    container = soup.find("article") or soup
    paragraphs = []
    for node in container.find_all("p"):
        text = normalize_space(node.get_text(" "))
        if len(text) > 60 and not is_navigation_or_script_noise(text) and text not in paragraphs:
            paragraphs.append(text)
    if not paragraphs:
        return None
    numbers = [text for text in paragraphs[1:] if OPTA_STAT_PATTERN.search(text)]
    return "\n\n".join(paragraphs[:1] + numbers[:2])


def fetch_opta_analyst_rss():
    """One post-match story per game. No image: the article's og:image is Opta's own graphic."""
    with requests.Session() as session:
        session.headers["User-Agent"] = BOT_USER_AGENT
        response = session.get(OPTA_ANALYST_SOURCE["source_url"], timeout=RSS_TIMEOUT)
        response.raise_for_status()
        # The feed mixes every sport, so no item cap before the slug filter.
        entries = _build_rss_items(ET.fromstring(response.content))

        items, seen_matches = [], set()
        for item in entries:
            info = opta_match_info(item.get("article_url"))
            if not info or info[0] in seen_matches:
                continue
            seen_matches.add(info[0])
            body, _ = fetch_article_html(item["article_url"], session)
            item["story"] = extract_opta_short_story(body) or item.get("summary")
            item["summary"] = (item.get("summary") or "")[:300]
            item["image_url"] = None
            item["topic_tags"] = [info[1]]
            items.append(item)
        return OPTA_ANALYST_SOURCE, items


def fetch_premier_league_club_rss_feeds():
    results = []
    for source_config in PREMIER_LEAGUE_CLUB_RSS_SOURCES:
        try:
            results.append(_fetch_rss_source(source_config, enrich=True, max_items=RSS_MAX_ITEMS_CLUB))
        except Exception:
            continue
    return results
