#!/usr/bin/env python3
"""@sumiaojiji / @pukujiji の関連ニュース自動収集ツール (海外ニュースサイト中心)。

やること:
1. 両チャンネルの直近動画 (と再生数・人気コメント) を取得
2. related_news を有効にしたチャンネル (プク太の世界時事ニュース) の動画ごとに、
   同じ話題・関連する海外ニュースを探す (src/video_matcher.py)
   X (@pukujiji) の投稿・引用・リポストについても同様に探す (src/x_collector.py)
3. 再生数で重み付けした動画テーマ + 視聴者コメントから「視聴者の関心プロファイル」を作成
4. そのプロファイルを使って、視聴者が関心を持ちそうなニュースを国内・海外それぞれ収集
   さらに「海外メディアが報じる日本」も収集
5. (ANTHROPIC_API_KEY があれば) 海外記事の見出しを日本語訳し、日本語要約を付与
6. Markdown / JSON レポートとして出力

使い方:
    export YOUTUBE_API_KEY=xxxxx   # 任意。未設定でもRSSで動画取得できる (コメント分析は不可)
    export X_BEARER_TOKEN=xxxxx    # 任意。X の投稿・引用に関連するニュース (または X_FEED_URL)
    export ANTHROPIC_API_KEY=xxxxx # 任意。動画と記事の照合の精度向上と、海外記事の日本語訳・要約
    python collect_news.py
"""

from __future__ import annotations

import argparse
import logging
from datetime import datetime, timezone

from config import (
    CHANNELS,
    INTEREST_SEED_KEYWORDS_EN,
    MAX_VIDEOS_PER_CHANNEL,
    X_MAX_POSTS_PER_RUN,
    X_USERNAME,
    OUTPUT_DIR,
)
from src import ja_summarizer, translator, video_matcher, x_collector
from src.keyword_extractor import extract_keywords
from src.overseas_news import (
    collect_japan_in_overseas,
    collect_overseas_trends,
    fetch_overseas_feeds,
)
from src.relevance import (
    build_weighted_profile,
    video_weights,
)
from src.report import write_report
from src.trend_collector import collect_general_trends
from src.youtube_collector import get_recent_videos

logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
logger = logging.getLogger("collect_news")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--max-videos", type=int, default=MAX_VIDEOS_PER_CHANNEL, help="チャンネルごとに取得する動画数"
    )
    parser.add_argument("--output-dir", type=str, default=OUTPUT_DIR, help="レポート出力先ディレクトリ")
    parser.add_argument("--no-domestic", action="store_true", help="国内トレンドニュース (日本語Google News) の収集を省略")
    parser.add_argument("--no-overseas", action="store_true", help="海外ニュースの収集を省略")
    parser.add_argument("--no-x", action="store_true", help="X の投稿・引用に関連するニュースの収集を省略")
    parser.add_argument(
        "--no-ja-summary", action="store_true", help="Claude API による海外記事の日本語訳・要約を省略"
    )
    return parser.parse_args()


def collect_for_channel(
    channel: dict, max_videos: int, feed_pool: list[dict], args: argparse.Namespace
) -> tuple[dict, list[tuple[list[str], float]]]:
    logger.info("チャンネル処理開始: %s", channel["handle"])
    channel_info, videos = get_recent_videos(channel, max_results=max_videos)
    name = channel_info.get("title") or channel["name"]
    logger.info("  %s: 動画取得数 %d", name, len(videos))

    weights = video_weights(videos)
    weighted_keywords: list[tuple[list[str], float]] = []
    video_results = []

    for video, weight in zip(videos, weights):
        keywords = extract_keywords(video["title"], video["description"])
        weighted_keywords.append((keywords, weight))

        # 人気コメントに出てくる語 = 視聴者が実際に反応しているポイント
        comment_keywords: list[str] = []
        if video.get("top_comments"):
            comment_keywords = extract_keywords("", "\n".join(video["top_comments"]), max_keywords=10)
            weighted_keywords.append((comment_keywords, 0.5 * weight))

        en_keywords: list[str] = []
        plan: dict = {}
        overseas_news = []
        if channel.get("related_news") and not args.no_overseas:
            en_keywords = translator.translate_keywords(keywords)
            plan, overseas_news = video_matcher.find_news_for_video(video, en_keywords, feed_pool)

        video_results.append(
            {
                "video_id": video["video_id"],
                "title": video["title"],
                "url": video["url"],
                "published_at": video["published_at"],
                "view_count": video.get("view_count"),
                "like_count": video.get("like_count"),
                "comment_count": video.get("comment_count"),
                "interest_weight": round(weight, 2),
                "keywords": keywords,
                "keywords_en": en_keywords,
                "comment_keywords": comment_keywords,
                "story_en": plan.get("story_en", ""),
                "search_entities": plan.get("entities", []),
                "source_links": video_matcher.extract_source_links(video.get("description", "")),
                "overseas_news": overseas_news,
            }
        )
        if channel.get("related_news"):
            logger.info(
                "  「%s」: 固有名詞=%s / 同じ話題%d件・関連%d件",
                video["title"][:25],
                plan.get("entities", [])[:4],
                sum(1 for a in overseas_news if a["relation"] == "same"),
                sum(1 for a in overseas_news if a["relation"] == "related"),
            )

    return (
        {
            "name": name,
            "handle": channel["handle"],
            "channel_id": channel_info.get("channel_id", channel.get("channel_id", "")),
            "related_news": bool(channel.get("related_news")),
            "videos": video_results,
        },
        weighted_keywords,
    )


def collect_for_x_posts(feed_pool: list[dict]) -> dict:
    """X アカウントの投稿・引用・リポストごとに、同じ話題・関連する海外ニュースを探す。"""
    result = {"username": X_USERNAME, "enabled": x_collector.is_enabled(), "posts": [], "skipped": 0}
    if not result["enabled"]:
        logger.info("X_BEARER_TOKEN / X_FEED_URL 未設定のため、X の投稿に関連するニュースはスキップします。")
        return result

    logger.info("X (@%s) の投稿に関連するニュースを収集中...", X_USERNAME)
    posts = x_collector.get_recent_posts()
    candidates = [p for p in posts if x_collector.is_candidate(p)][:X_MAX_POSTS_PER_RUN]
    result["skipped"] = len(posts) - len(candidates)
    for post in candidates:
        item = x_collector.post_as_item(post)
        ja_texts, en_texts = x_collector.keyword_texts(post)
        keywords = extract_keywords(" ".join(ja_texts)) if ja_texts else []
        en_names = [n for t in en_texts for n in x_collector.english_names(t)]
        en_keywords = list(dict.fromkeys(en_names + translator.translate_keywords(keywords)))
        plan, news = video_matcher.find_news_for_video(item, en_keywords, feed_pool, skip_if_not_news=True)
        if plan.get("newsworthy") is False:
            result["skipped"] += 1
            continue
        result["posts"].append(
            {
                **post,
                "story_en": plan.get("story_en", ""),
                "search_entities": plan.get("entities", []),
                "overseas_news": news,
            }
        )
        logger.info("  %s: 固有名詞=%s / 海外%d件", post["url"], plan.get("entities", [])[:4], len(news))
    x_collector.save_cache()
    return result


def build_en_profile(profile_ja: dict[str, float]) -> dict[str, float]:
    """日本語の関心プロファイルを英訳し、固定のシードキーワードで補完する。"""
    profile_en: dict[str, float] = {}
    for word, weight in profile_ja.items():
        en = translator.translate_keyword(word)
        if en:
            profile_en[en] = max(profile_en.get(en, 0.0), weight)
    for seed in INTEREST_SEED_KEYWORDS_EN:
        profile_en.setdefault(seed, 0.4)
    return profile_en


def main() -> None:
    args = parse_args()

    feed_pool: list[dict] = []
    if not args.no_overseas:
        logger.info("海外ニュースサイトのRSSを取得中...")
        feed_pool = fetch_overseas_feeds()
        logger.info("  海外記事候補: %d件", len(feed_pool))

    by_channel = []
    all_weighted: list[tuple[list[str], float]] = []
    for channel in CHANNELS:
        channel_result, weighted = collect_for_channel(channel, args.max_videos, feed_pool, args)
        by_channel.append(channel_result)
        all_weighted.extend(weighted)

    x_result: dict = {"username": X_USERNAME, "enabled": False, "posts": [], "skipped": 0}
    if not args.no_overseas and not args.no_x:
        x_result = collect_for_x_posts(feed_pool)

    profile_ja = build_weighted_profile(all_weighted)
    logger.info("関心キーワードプロファイル: %s", list(profile_ja)[:15])

    general_trends = []
    if not args.no_domestic:
        logger.info("国内トレンドニュース収集中...")
        general_trends = collect_general_trends(list(profile_ja))

    profile_en: dict[str, float] = {}
    overseas_trends: list[dict] = []
    japan_in_overseas: list[dict] = []
    if not args.no_overseas:
        profile_en = build_en_profile(profile_ja)
        logger.info("海外トレンドニュース収集中...")
        overseas_trends = collect_overseas_trends(feed_pool, profile_en)
        japan_in_overseas = collect_japan_in_overseas(feed_pool)
        translator.save_cache()
        video_matcher.save_cache()

        if ja_summarizer.is_enabled() and not args.no_ja_summary:
            logger.info("海外記事の日本語訳・要約を作成中 (Claude API)...")
            # スコア上位の一覧から順に翻訳されるよう、トレンド → 日本 → 動画関連の順で渡す
            article_lists = (
                [overseas_trends, japan_in_overseas]
                + [v["overseas_news"] for ch in by_channel for v in ch["videos"]]
                + [p["overseas_news"] for p in x_result["posts"]]
            )
            count = ja_summarizer.annotate_japanese(article_lists)
            logger.info("  新規に翻訳した記事: %d件", count)
        elif not args.no_ja_summary:
            logger.info("ANTHROPIC_API_KEY 未設定のため、海外記事の日本語訳・要約はスキップします。")

    result = {
        "generated_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "channels": [{"name": c["name"], "handle": c["handle"]} for c in by_channel],
        "by_channel": by_channel,
        "x_posts": x_result,
        "keyword_profile": profile_ja,
        "keyword_profile_en": profile_en,
        "domestic_enabled": not args.no_domestic,
        "general_trends": general_trends,
        "overseas_trends": overseas_trends,
        "japan_in_overseas": japan_in_overseas,
    }

    json_path, md_path = write_report(result, args.output_dir)
    logger.info("レポート出力完了: %s / %s", json_path, md_path)


if __name__ == "__main__":
    main()
