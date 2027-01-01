"""X (旧Twitter) の指定アカウントの投稿・引用・リポストを取得するモジュール。

取得方法 (どちらか、または両方):
1. X API v2 (環境変数 X_BEARER_TOKEN): 公式API。従量課金で、投稿の読み取り件数に応じて料金がかかる。
   前回取得した最新の投稿ID (since_id) 以降だけを取得し、取得済みの投稿はキャッシュに残すので、
   毎日の実行で同じ投稿を何度も読み取らない。
2. RSS フィード (環境変数 X_FEED_URL): RSSHub など、Xのアカウントを RSS に変換するサービスのURL。

返す投稿の形式 (新しい順):
    {id, url, created_at, kind ("post" / "quote" / "repost"), text,
     referenced: {author, text, url} | None, links: [記事などのURL]}
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone

import requests

from config import (
    CACHE_DIR,
    HTTP_TIMEOUT,
    USER_AGENT,
    X_API_BASE,
    X_BEARER_TOKEN,
    X_FEED_URL,
    X_LOOKBACK_DAYS,
    X_USERNAME,
)
from src.json_cache import JsonCache
from src.overseas_news import parse_date, parse_feed

logger = logging.getLogger(__name__)

_session = requests.Session()
_session.headers.update({"User-Agent": USER_AGENT})

_cache = JsonCache(os.path.join(CACHE_DIR, "x_posts.json"))

# 投稿内のリンクのうち、記事ではないもの (X自身・画像・動画サイト)
_NON_ARTICLE_HOSTS = ("x.com", "twitter.com", "t.co", "pic.twitter.com", "pbs.twimg.com", "youtube.com", "youtu.be")
_TCO_RE = re.compile(r"\s*https://t\.co/\w+")


def is_enabled() -> bool:
    return bool(X_BEARER_TOKEN or X_FEED_URL)


# ------------------------------------------------------------------
# X API v2
# ------------------------------------------------------------------
def _api_get(path: str, params: dict | None = None) -> dict:
    resp = _session.get(
        f"{X_API_BASE}/{path}",
        params=params,
        headers={"Authorization": f"Bearer {X_BEARER_TOKEN}"},
        timeout=HTTP_TIMEOUT,
    )
    if resp.status_code == 429:
        raise requests.HTTPError("X API のレート制限に達しました (429)")
    if resp.status_code == 402:
        raise requests.HTTPError("X API のクレジットが不足しています (402)。Developer Portal でクレジットを購入してください")
    if resp.status_code == 401:
        raise requests.HTTPError("X_BEARER_TOKEN が無効です (401)。Developer Portal でトークンを確認・再発行してください")
    if resp.status_code == 403:
        raise requests.HTTPError(
            f"X API へのアクセスが許可されていません (403)。アプリがプロジェクトに紐づいているか確認してください: {resp.text[:200]}"
        )
    resp.raise_for_status()
    return resp.json()


def _user_id(cache: dict) -> str:
    """ユーザー名からユーザーIDを取得する (料金がかかるので結果をキャッシュ)。"""
    key = f"user_id:{X_USERNAME.lower()}"
    if key not in cache:
        data = _api_get(f"users/by/username/{X_USERNAME}")
        cache[key] = data["data"]["id"]
    return cache[key]


def _has_youtube_link(entities: dict | None) -> bool:
    return any(
        re.search(r"(youtube\.com|youtu\.be)/", u.get("expanded_url") or "")
        for u in (entities or {}).get("urls", [])
    )


def _article_links(entities: dict | None) -> list[str]:
    links = []
    for u in (entities or {}).get("urls", []):
        url = u.get("unwound_url") or u.get("expanded_url") or ""
        host = re.sub(r"^https?://(www\.)?", "", url).split("/")[0].lower()
        if url and not any(host == h or host.endswith("." + h) for h in _NON_ARTICLE_HOSTS):
            if url not in links:
                links.append(url)
    return links


def _full_text(tweet: dict) -> str:
    text = (tweet.get("note_tweet") or {}).get("text") or tweet.get("text", "")
    return _TCO_RE.sub("", text).strip()


def parse_api_response(data: dict, username: str) -> list[dict]:
    """GET /2/users/:id/tweets のレスポンスを投稿リストに変換する。"""
    included = {t["id"]: t for t in (data.get("includes") or {}).get("tweets", [])}
    users = {u["id"]: u.get("username", "") for u in (data.get("includes") or {}).get("users", [])}
    posts = []
    for t in data.get("data", []):
        kind, referenced = "post", None
        for ref in t.get("referenced_tweets", []):
            if ref.get("type") not in ("quoted", "retweeted"):
                continue
            kind = "quote" if ref["type"] == "quoted" else "repost"
            orig = included.get(ref["id"])
            if orig:
                author = users.get(orig.get("author_id", ""), "")
                referenced = {
                    "author": author,
                    "text": _full_text(orig),
                    "url": f"https://x.com/{author or 'i'}/status/{orig['id']}",
                    "links": _article_links(orig.get("entities")),
                }
        text = _full_text(t)
        if kind == "repost":
            text = ""  # リポスト本文は「RT @user: ...」の省略形なので、元投稿の本文を使う
        links = _article_links(t.get("entities"))
        if referenced:
            links += [u for u in referenced.pop("links") if u not in links]
        posts.append(
            {
                "id": t["id"],
                "url": f"https://x.com/{username}/status/{t['id']}",
                "created_at": t.get("created_at", ""),
                "kind": kind,
                "text": text,
                "referenced": referenced,
                "links": links,
                # 自分の YouTube 動画の告知など (1章の動画と重複するので照合の対象外にする)
                "links_youtube": _has_youtube_link(t.get("entities")),
            }
        )
    return posts


def _fetch_api_posts(cache: dict) -> list[dict]:
    user_id = _user_id(cache)
    start = (datetime.now(timezone.utc) - timedelta(days=X_LOOKBACK_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    params = {
        "max_results": 100,
        "exclude": "replies",
        "tweet.fields": "created_at,entities,referenced_tweets,note_tweet",
        "expansions": "referenced_tweets.id,referenced_tweets.id.author_id",
        "user.fields": "username",
    }
    since_id = cache.get(f"since_id:{user_id}")
    if since_id:
        params["since_id"] = since_id
    else:
        params["start_time"] = start

    posts: list[dict] = []
    for _ in range(5):  # 最大500件まで (初回や投稿が多い日)
        data = _api_get(f"users/{user_id}/tweets", params)
        posts += parse_api_response(data, X_USERNAME)
        token = (data.get("meta") or {}).get("next_token")
        if not token:
            break
        params["pagination_token"] = token
    if posts:
        cache[f"since_id:{user_id}"] = max(posts, key=lambda p: int(p["id"]))["id"]
    return posts


# ------------------------------------------------------------------
# RSS フィード
# ------------------------------------------------------------------
def _fetch_feed_posts() -> list[dict]:
    try:
        resp = _session.get(X_FEED_URL, timeout=HTTP_TIMEOUT)
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("X の RSS フィードを取得できませんでした: %s", exc)
        return []
    posts = []
    for item in parse_feed(resp.content.decode(resp.encoding or "utf-8", errors="replace"), "X"):
        m = re.search(r"/status/(\d+)", item["link"])
        text = item.get("summary") or item["title"]
        kind = "repost" if item["title"].startswith("RT ") else "post"
        posts.append(
            {
                "id": m.group(1) if m else item["link"],
                "url": item["link"],
                "created_at": item.get("published_at", ""),
                "kind": kind,
                "text": text,
                "referenced": None,
                "links": [],
            }
        )
    return posts


# ------------------------------------------------------------------
# 公開関数
# ------------------------------------------------------------------
def get_recent_posts() -> list[dict]:
    """直近 X_LOOKBACK_DAYS 日の投稿を新しい順に返す。取得済みの投稿はキャッシュから補う。"""
    if not is_enabled():
        return []
    cache = _cache.data
    stored: dict = cache.setdefault("posts", {})

    new_posts: list[dict] = []
    if X_BEARER_TOKEN:
        try:
            new_posts = _fetch_api_posts(cache)
        except (requests.RequestException, KeyError, ValueError) as exc:
            logger.warning("X API から投稿を取得できませんでした: %s", exc)
    if not new_posts and X_FEED_URL:
        new_posts = _fetch_feed_posts()
    for p in new_posts:
        stored[p["id"]] = p

    # 古い投稿はキャッシュから消す
    limit = datetime.now(timezone.utc) - timedelta(days=X_LOOKBACK_DAYS)
    for pid in [pid for pid, p in stored.items() if (parse_date(p.get("created_at", "")) or limit) < limit]:
        del stored[pid]

    logger.info("X (@%s): 新規 %d 件 / 対象期間内 %d 件", X_USERNAME, len(new_posts), len(stored))
    # 同時刻の投稿は ID (時刻順に増える) で並べる
    return sorted(stored.values(), key=lambda p: (p.get("created_at", ""), p["id"].zfill(25)), reverse=True)


def is_candidate(post: dict) -> bool:
    """ニュース照合の対象にする投稿か (動画の告知や短すぎる投稿は除く)。"""
    if post.get("links_youtube"):
        return False
    # 自分の投稿の引用・リポスト (多くは自分の動画の告知で、1章と重複する)
    if ((post.get("referenced") or {}).get("author") or "").lower() == X_USERNAME.lower():
        return False
    text = (post.get("text") or "") + ((post.get("referenced") or {}).get("text") or "")
    return len(text.strip()) >= 15 or bool(post.get("links"))


_JA_RE = re.compile(r"[ぁ-んァ-ヴ一-龥]")
_EN_NAME_RE = re.compile(r"[A-Z][\w'’&.-]*(?:\s+(?:of|the|de)?\s*[A-Z][\w'’&.-]*)*")
_EN_STOP = {"The", "A", "An", "RT", "This", "That", "It", "I", "We", "He", "She", "They", "In", "On", "At",
            "And", "But", "Or", "If", "So", "Why", "How", "What", "When", "Who", "After", "Before", "New"}


def english_names(text: str) -> list[str]:
    """英語の文から、大文字で始まる語の並び (人名・作品名・企業名など) を抜き出す。"""
    names = []
    for m in _EN_NAME_RE.findall(_TCO_RE.sub("", text or "")):
        words = m.split()
        while words and words[0] in _EN_STOP:
            words = words[1:]
        # 所有格は分ける ("Disney's Hexed" → "Disney", "Hexed")
        for part in re.split(r"['’]s\s+", " ".join(words)):
            name = part.strip(".,'’")
            if len(name) >= 2 and name not in names:
                names.append(name)
    return names


def keyword_texts(post: dict) -> tuple[list[str], list[str]]:
    """キーワード抽出に使う (日本語の文のリスト, 英語の文のリスト)。"""
    texts = [post.get("text") or "", (post.get("referenced") or {}).get("text") or ""]
    ja = [t for t in texts if _JA_RE.search(t)]
    en = [t for t in texts if t and not _JA_RE.search(t)]
    return ja, en


def post_as_item(post: dict) -> dict:
    """投稿を video_matcher が扱える形 (動画と同じキー) に変換する。"""
    parts = []
    if post.get("referenced"):
        ref = post["referenced"]
        parts.append(f"Quoted/reposted post by @{ref.get('author', '')}: {ref.get('text', '')}")
    if post.get("links"):
        parts.append("Links: " + " ".join(post["links"]))
    title = post.get("text") or (post.get("referenced") or {}).get("text", "")
    return {
        "video_id": f"x_{post['id']}",
        "title": title,
        "description": "\n".join(parts),
        "published_at": post.get("created_at", ""),
    }


def save_cache() -> None:
    _cache.save()
