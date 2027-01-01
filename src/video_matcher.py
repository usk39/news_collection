"""動画で取り上げている話題と「同じ話題」「関連する話題」の海外記事を探すモジュール。

プク太の世界時事ニュースのような「海外ニュース紹介」系の動画を想定し、
動画のネタ元になった海外報道や、その続報・反応を見つけることを目的とする。

流れ (動画1本ごと):
1. 検索計画: 動画タイトル・概要欄から、話題の要約 (英語)・英語の固有名詞・検索クエリを作る
   - Claude API があれば Claude に作らせる (日本語の作品名を英語の原題に直す等)
   - なければ Wikipedia 英訳キーワードを使う
2. 候補集め: 英語版 Google News を「動画公開日の前後」の期間で検索 + 海外各社RSSの最新記事
3. 判定: 各候補が動画と「同じ話題 (same)」「関連 (related)」「無関係」かを決める
   - Claude API があれば Claude に判定させる (記事URLごとに結果をキャッシュ)
   - なければ固有名詞の一致で判定 (どの記事にも出てくる一般語だけの一致は採用しない)
"""

from __future__ import annotations

import logging
import math
import os
import re
import time
from datetime import timedelta
from urllib.parse import urlparse

from config import (
    CACHE_DIR,
    MAX_OVERSEAS_NEWS_PER_VIDEO,
    OVERSEAS_GOOGLE_NEWS_EDITIONS,
    GOOGLE_NEWS_SEARCH_URL,
    VIDEO_MATCH_DAYS_AFTER,
    VIDEO_MATCH_DAYS_BEFORE,
    VIDEO_MATCH_MAX_CANDIDATES,
)
from src import claude_client
from src.json_cache import JsonCache
from src.overseas_news import _fetch_feed, dedupe, keyword_in_text, parse_date

logger = logging.getLogger(__name__)

_plan_cache = JsonCache(os.path.join(CACHE_DIR, "video_plans.json"))
_judge_cache = JsonCache(os.path.join(CACHE_DIR, "video_judgements.json"))

RELATION_LABELS = {"same": "同じ話題", "related": "関連"}

# 概要欄のURLのうち、ニュースの参照元ではないもの (SNS・動画・通販・短縮URLなど)
_NON_SOURCE_DOMAINS = (
    "youtube.com", "youtu.be", "twitter.com", "x.com", "instagram.com", "tiktok.com",
    "facebook.com", "threads.net", "discord.gg", "discord.com", "patreon.com", "amazon.co.jp",
    "amazon.com", "amzn.to", "lin.ee", "line.me", "bit.ly", "linktr.ee", "pixiv.net",
    "open.spotify.com", "spotify.com", "music.apple.com", "music.youtube.com",
)
_URL_RE = re.compile(r"https?://[^\s<>\"'）)」]+")


# ------------------------------------------------------------------
# 概要欄の参照元リンク
# ------------------------------------------------------------------
def extract_source_links(description: str) -> list[str]:
    """概要欄から、ニュースの参照元と思われるURLを抜き出す (重複なし・出現順)。"""
    links: list[str] = []
    for url in _URL_RE.findall(description or ""):
        url = url.rstrip(".,、。")
        host = urlparse(url).netloc.lower().removeprefix("www.")
        if not host or any(host == d or host.endswith("." + d) for d in _NON_SOURCE_DOMAINS):
            continue
        if url not in links:
            links.append(url)
    return links


# ------------------------------------------------------------------
# 1. 検索計画
# ------------------------------------------------------------------
PLAN_SYSTEM_PROMPT = """\
You help a Japanese YouTube scriptwriter find the English-language news coverage behind a video
or an X (Twitter) post. The video or post (usually in Japanese, sometimes quoting an English post)
is about a story from overseas news: US/UK politics, Hollywood and entertainment, video games,
culture-war controversies and so on.

From the title (or post text) and description (or quoted post and links), produce:
- newsworthy: false when the text is not about any specific news story (e.g. announcing the
  channel's own new video or livestream, greetings, personal chatter, ads); true otherwise.
- story_en: one English sentence describing the specific story the video covers.
- entities: 2-6 specific names as they would appear in English headlines: people, films, shows,
  games, companies, organisations, places, events. Convert Japanese titles of foreign works to the
  original English title when the text or the keyword hints let you infer it. Never include
  generic words on their own (e.g. "criticism", "film", "studio", "game", "result").
- queries: 2-3 English news search queries of 2-6 words each that would find articles on this
  exact story (e.g. "Hexed box office Wish"). Do not use quotes or search operators.

The keyword hints were machine-translated word by word and may be wrong; use them only when they
fit the story. If you cannot tell what the English name of something is, leave it out rather than
guess.
"""

_PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "newsworthy": {"type": "boolean"},
        "story_en": {"type": "string"},
        "entities": {"type": "array", "items": {"type": "string"}},
        "queries": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["newsworthy", "story_en", "entities", "queries"],
    "additionalProperties": False,
}


def _fallback_plan(en_keywords: list[str]) -> dict:
    entities = [k for k in en_keywords if k and not k.isdigit()][:6]
    return {"story_en": "", "entities": entities, "queries": [], "by": "keywords"}


def plan_search(video: dict, en_keywords: list[str]) -> dict:
    """動画1本の検索計画 {story_en, entities, queries, by} を返す。Claude の結果は動画IDでキャッシュ。"""
    if not claude_client.is_enabled():
        return _fallback_plan(en_keywords)

    cache = _plan_cache.data
    if video["video_id"] in cache:
        return cache[video["video_id"]]

    user = (
        f"Title / post text: {video['title']}\n\n"
        f"Description / quoted post and links (excerpt):\n{(video.get('description') or '')[:1200]}\n\n"
        f"Keyword hints (machine-translated): {', '.join(en_keywords) or '(none)'}"
    )
    try:
        data = claude_client.create_json(PLAN_SYSTEM_PROMPT, user, _PLAN_SCHEMA, "検索計画")
    except claude_client.ClaudeAuthError as exc:
        logger.warning("%s。キーワード検索に切り替えます。", exc)
        data = None
    if not data:
        return _fallback_plan(en_keywords)
    plan = {
        "newsworthy": bool(data.get("newsworthy", True)),
        "story_en": data.get("story_en", "").strip(),
        "entities": [e.strip() for e in data.get("entities", []) if e.strip()][:6],
        "queries": [q.strip() for q in data.get("queries", []) if q.strip()][:3],
        "by": "claude",
    }
    cache[video["video_id"]] = plan
    return plan


# ------------------------------------------------------------------
# 2. 候補集め
# ------------------------------------------------------------------
def search_window(published_at: str) -> tuple[str, str] | None:
    """動画公開日を基準にした Google News の検索期間 (after, before) を返す。"""
    dt = parse_date(published_at)
    if dt is None:
        return None
    after = dt - timedelta(days=VIDEO_MATCH_DAYS_BEFORE)
    before = dt + timedelta(days=VIDEO_MATCH_DAYS_AFTER + 1)
    return after.strftime("%Y-%m-%d"), before.strftime("%Y-%m-%d")


def build_queries(plan: dict, specific_entities: list[str]) -> list[str]:
    if plan.get("queries"):
        return plan["queries"]
    # Claude なし: 珍しい固有名詞を2つまで並べて検索する
    terms = specific_entities[:2]
    return [" ".join(f'"{t}"' for t in terms)] if terms else []


# Google News は短時間に検索を続けると 429 (アクセス過多) を返すため、検索の間隔を空ける
GOOGLE_NEWS_INTERVAL_SEC = 1.5
_last_search = 0.0


def search_google_news(query: str, window: tuple[str, str] | None) -> list[dict]:
    global _last_search
    q = query + (f" after:{window[0]} before:{window[1]}" if window else " when:14d")
    ed = OVERSEAS_GOOGLE_NEWS_EDITIONS[0]
    wait = GOOGLE_NEWS_INTERVAL_SEC - (time.monotonic() - _last_search)
    if wait > 0:
        time.sleep(wait)
    _last_search = time.monotonic()
    return [
        {**a, "category": "search"}
        for a in _fetch_feed(GOOGLE_NEWS_SEARCH_URL, "", params={"q": q, **ed})
    ]


# ------------------------------------------------------------------
# 3. 判定
# ------------------------------------------------------------------
JUDGE_SYSTEM_PROMPT = """\
You check whether English news articles cover the same story as a Japanese YouTube video or
X (Twitter) post.

For each candidate article, decide its relation to the video's story:
- "same": the article reports the same specific event or story the video is about.
- "related": the article is about the same specific people, work, company or controversy and is a
  closely connected development (earlier report, follow-up, reaction, background).
- "unrelated": anything else, including articles that only share a generic word, a country or a
  broad topic (e.g. another film's box office, another person named the same way).

Be strict: when unsure between "related" and "unrelated", choose "unrelated".
Return one item per candidate id, using the same ids as the input.
"""

_JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "relation": {"type": "string", "enum": ["same", "related", "unrelated"]},
                },
                "required": ["id", "relation"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def _judge_with_claude(video: dict, plan: dict, candidates: list[dict]) -> dict[str, str] | None:
    """{link: relation} を返す。キャッシュ済みの記事は再判定しない。失敗時は None。"""
    cache = _judge_cache.data.setdefault(video["video_id"], {})
    pending = [a for a in candidates if a["link"] not in cache]
    if pending:
        payload = "\n".join(
            f'{i}. [{a.get("source", "")}] {a["title"]}' + (f' — {a["summary"][:200]}' if a.get("summary") else "")
            for i, a in enumerate(pending)
        )
        user = (
            f"Video title / post text (Japanese): {video['title']}\n"
            f"Story: {plan.get('story_en') or '(unknown)'}\n"
            f"Key names: {', '.join(plan.get('entities', [])) or '(none)'}\n\n"
            f"Candidate articles:\n{payload}"
        )
        try:
            data = claude_client.create_json(JUDGE_SYSTEM_PROMPT, user, _JUDGE_SCHEMA, "記事の照合")
        except claude_client.ClaudeAuthError:
            data = None
        if data is None:
            return None
        for item in data.get("items", []):
            i = item.get("id")
            if isinstance(i, int) and 0 <= i < len(pending):
                cache[pending[i]["link"]] = item.get("relation", "unrelated")
    return {a["link"]: cache.get(a["link"], "unrelated") for a in candidates}


def document_frequency(entities: list[str], pool: list[dict]) -> dict[str, int]:
    return {
        e: sum(1 for a in pool if keyword_in_text(e, a.get("title", "") + " " + a.get("summary", "")))
        for e in entities
    }


def specific_entities(entities: list[str], pool: list[dict]) -> list[str]:
    """海外記事全体でめったに出てこない (=話題を特定できる) 固有名詞だけを返す。"""
    if not pool:
        return list(entities)
    df = document_frequency(entities, pool)
    limit = max(2, int(len(pool) * 0.005))
    return [e for e in entities if df[e] <= limit]


def _judge_with_keywords(entities: list[str], specific: list[str], candidates: list[dict]) -> dict[str, str]:
    """Claude なしの判定: 珍しい固有名詞を含み、かつ2語以上一致 (または複数語の固有名詞が一致) なら関連。"""
    result = {}
    for a in candidates:
        text = a.get("title", "") + " " + a.get("summary", "")
        matched = [e for e in entities if keyword_in_text(e, text)]
        matched_specific = [e for e in matched if e in specific]
        strong = any(len(e.split()) >= 2 or any(c.isdigit() for c in e) for e in matched_specific)
        ok = matched_specific and (len(matched) >= 2 or strong)
        result[a["link"]] = "related" if ok else "unrelated"
    return result


def _candidate_score(article: dict, entities: list[str]) -> float:
    text = article.get("title", "") + " " + article.get("summary", "")
    hits = sum(1 for e in entities if keyword_in_text(e, text))
    return hits + (0.5 if article.get("category") == "search" else 0.0)


# ------------------------------------------------------------------
# 公開関数
# ------------------------------------------------------------------
def find_news_for_video(
    video: dict,
    en_keywords: list[str],
    feed_pool: list[dict],
    top_n: int = MAX_OVERSEAS_NEWS_PER_VIDEO,
    skip_if_not_news: bool = False,
) -> tuple[dict, list[dict]]:
    """動画1本について (検索計画, 同じ話題・関連の海外記事リスト) を返す。

    記事には relation ("same" / "related") と relation_label (日本語) が付く。
    同じ話題 → 関連 の順、それぞれ動画公開日に近い順に並べる。
    """
    plan = plan_search(video, en_keywords)
    if skip_if_not_news and plan.get("newsworthy") is False:
        return plan, []
    entities = plan.get("entities", [])
    if not entities and not plan.get("queries"):
        return plan, []

    specific = specific_entities(entities, feed_pool)
    window = search_window(video.get("published_at", ""))

    candidates: list[dict] = []
    for query in build_queries(plan, specific):
        candidates += search_google_news(query, window)
    candidates += [a for a in feed_pool if any(keyword_in_text(e, a.get("title", "")) for e in entities)]
    candidates = dedupe(candidates)
    candidates.sort(key=lambda a: _candidate_score(a, entities), reverse=True)
    candidates = candidates[:VIDEO_MATCH_MAX_CANDIDATES]
    if not candidates:
        return plan, []

    relations = None
    if plan.get("by") == "claude":
        relations = _judge_with_claude(video, plan, candidates)
    if relations is None:
        relations = _judge_with_keywords(entities, specific, candidates)

    video_dt = parse_date(video.get("published_at", ""))

    def distance(a: dict) -> float:
        dt = parse_date(a.get("published_at", ""))
        return abs((dt - video_dt).total_seconds()) if dt and video_dt else math.inf

    matched = [
        {**a, "relation": relations[a["link"]], "relation_label": RELATION_LABELS[relations[a["link"]]]}
        for a in candidates
        if relations.get(a["link"]) in RELATION_LABELS
    ]
    matched.sort(key=lambda a: (a["relation"] != "same", distance(a)))
    return plan, matched[:top_n]


def save_cache() -> None:
    _plan_cache.save()
    _judge_cache.save()
