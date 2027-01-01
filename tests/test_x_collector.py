"""X の投稿取得 (x_collector) とレポートのX章のオフラインテスト。"""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collect_news
from src import x_collector
from src.json_cache import JsonCache
from src.report import build_markdown_report

NOW = datetime.now(timezone.utc)


def _iso(delta_days=0):
    return (NOW - timedelta(days=delta_days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


API_RESPONSE = {
    "data": [
        {
            "id": "300",
            "created_at": _iso(0),
            "text": "これはひどい… https://t.co/abc",
            "referenced_tweets": [{"type": "quoted", "id": "900"}],
            "entities": {"urls": [{"expanded_url": "https://x.com/someone/status/900"}]},
        },
        {
            "id": "200",
            "created_at": _iso(1),
            "text": "RT @deadline: Disney's Hexed pulled from 555 theaters…",
            "referenced_tweets": [{"type": "retweeted", "id": "800"}],
        },
        {
            "id": "100",
            "created_at": _iso(2),
            "text": "短い本文 https://t.co/long",
            "note_tweet": {"text": "長文投稿の全文です。ハリウッドの新作映画について、海外で大きな議論になっています。"},
            "entities": {
                "urls": [
                    {"expanded_url": "https://variety.com/2026/film/news/article-123/"},
                    {"expanded_url": "https://pbs.twimg.com/media/x.jpg"},
                ]
            },
        },
        {
            "id": "50",
            "created_at": _iso(3),
            "text": "新作動画を公開しました！ https://t.co/yt",
            "entities": {"urls": [{"expanded_url": "https://youtu.be/abc123"}]},
        },
    ],
    "includes": {
        "tweets": [
            {"id": "900", "author_id": "u1", "text": "NBC edits out Christopher Columbus from Frosty the Snowman"},
            {
                "id": "800",
                "author_id": "u2",
                "text": "Disney's Hexed pulled from 555 theaters after a 65% drop https://t.co/z",
                "entities": {"urls": [{"expanded_url": "https://deadline.com/2026/12/hexed-theaters/"}]},
            },
        ],
        "users": [{"id": "u1", "username": "someone"}, {"id": "u2", "username": "deadline"}],
    },
}


class ParseApiResponseTest(unittest.TestCase):
    def setUp(self):
        self.posts = {p["id"]: p for p in x_collector.parse_api_response(API_RESPONSE, "pukujiji")}

    def test_quote_keeps_own_text_and_quoted_post(self):
        p = self.posts["300"]
        self.assertEqual(p["kind"], "quote")
        self.assertEqual(p["text"], "これはひどい…")
        self.assertEqual(p["referenced"]["author"], "someone")
        self.assertIn("Frosty the Snowman", p["referenced"]["text"])
        self.assertEqual(p["links"], [])  # x.com へのリンクは記事ではない
        self.assertEqual(p["url"], "https://x.com/pukujiji/status/300")

    def test_repost_uses_original_text_and_links(self):
        p = self.posts["200"]
        self.assertEqual(p["kind"], "repost")
        self.assertEqual(p["text"], "")
        self.assertEqual(p["referenced"]["text"], "Disney's Hexed pulled from 555 theaters after a 65% drop")
        self.assertEqual(p["links"], ["https://deadline.com/2026/12/hexed-theaters/"])

    def test_long_post_uses_note_tweet_and_filters_media_links(self):
        p = self.posts["100"]
        self.assertTrue(p["text"].startswith("長文投稿の全文です"))
        self.assertEqual(p["links"], ["https://variety.com/2026/film/news/article-123/"])

    def test_video_announcement_is_not_a_candidate(self):
        self.assertTrue(self.posts["50"]["links_youtube"])
        self.assertFalse(x_collector.is_candidate(self.posts["50"]))
        self.assertTrue(x_collector.is_candidate(self.posts["300"]))
        self.assertTrue(x_collector.is_candidate(self.posts["200"]))

    def test_quote_of_own_post_is_not_a_candidate(self):
        post = dict(self.posts["300"], referenced={"author": "PukuJiji", "text": "新作動画を公開しました。米テレビ局がアニメを編集", "url": ""})
        self.assertFalse(x_collector.is_candidate(post))

    def test_post_as_item_includes_quoted_text_and_links(self):
        item = x_collector.post_as_item(self.posts["200"])
        self.assertEqual(item["video_id"], "x_200")
        self.assertIn("Hexed", item["title"])  # リポストは元投稿の本文をタイトルにする
        self.assertIn("@deadline", item["description"])
        self.assertIn("https://deadline.com/2026/12/hexed-theaters/", item["description"])


class ApiErrorMessageTest(unittest.TestCase):
    def test_auth_and_credit_errors_are_explained(self):
        import requests

        for status, phrase in ((401, "X_BEARER_TOKEN が無効"), (402, "クレジットが不足"), (403, "許可されていません")):
            resp = mock.Mock(status_code=status, text="{}")
            with mock.patch.object(x_collector._session, "get", return_value=resp), mock.patch.object(
                x_collector, "X_BEARER_TOKEN", "t"
            ):
                with self.assertRaises(requests.HTTPError) as ctx:
                    x_collector._api_get("users/by/username/pukujiji")
            self.assertIn(phrase, str(ctx.exception))


class KeywordTest(unittest.TestCase):
    def test_english_names_picks_proper_nouns(self):
        self.assertEqual(
            x_collector.english_names("RT Disney's Hexed pulled from 555 theaters after NBC and The Walt Disney Company said"),
            ["Disney", "Hexed", "NBC", "Walt Disney Company"],
        )

    def test_keyword_texts_splits_languages(self):
        posts = {p["id"]: p for p in x_collector.parse_api_response(API_RESPONSE, "pukujiji")}
        ja, en = x_collector.keyword_texts(posts["300"])
        self.assertEqual(ja, ["これはひどい…"])
        self.assertEqual(en, ["NBC edits out Christopher Columbus from Frosty the Snowman"])


class GetRecentPostsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache_path = os.path.join(tmp.name, "x.json")
        for target, value in (
            ("_cache", JsonCache(self.cache_path)),
            ("X_BEARER_TOKEN", "token"),
            ("X_FEED_URL", ""),
        ):
            p = mock.patch.object(x_collector, target, value)
            p.start()
            self.addCleanup(p.stop)

    def test_uses_since_id_and_keeps_cached_posts(self):
        calls = []

        def fake_api(path, params=None):
            calls.append((path, dict(params or {})))
            if path.startswith("users/by/username/"):
                return {"data": {"id": "42"}}
            if "since_id" in (params or {}):
                return {"data": [{"id": "400", "created_at": _iso(0), "text": "新しい投稿です。海外で大きな話題になっています"}]}
            return API_RESPONSE

        with mock.patch.object(x_collector, "_api_get", side_effect=fake_api):
            first = x_collector.get_recent_posts()
            x_collector.save_cache()
            x_collector._cache = JsonCache(self.cache_path)  # 次の実行 (キャッシュを読み直す)
            second = x_collector.get_recent_posts()

        self.assertEqual([p["id"] for p in first], ["300", "200", "100", "50"])
        self.assertEqual([p["id"] for p in second], ["400", "300", "200", "100", "50"])
        user_lookups = [c for c in calls if c[0].startswith("users/by/username/")]
        self.assertEqual(len(user_lookups), 1)  # ユーザーIDはキャッシュ
        self.assertIn("start_time", calls[1][1])
        self.assertEqual(calls[2][1]["since_id"], "300")

    def test_drops_posts_older_than_lookback(self):
        old = {"data": [{"id": "1", "created_at": _iso(30), "text": "ずっと前の投稿ですが十分な長さがあります"}]}
        with mock.patch.object(x_collector, "_api_get", side_effect=[{"data": {"id": "42"}}, old]):
            self.assertEqual(x_collector.get_recent_posts(), [])

    def test_api_error_returns_cached_posts_only(self):
        import requests

        with mock.patch.object(x_collector, "_api_get", side_effect=requests.HTTPError("402")):
            self.assertEqual(x_collector.get_recent_posts(), [])

    def test_disabled_without_token_or_feed(self):
        with mock.patch.object(x_collector, "X_BEARER_TOKEN", ""):
            self.assertFalse(x_collector.is_enabled())
            self.assertEqual(x_collector.get_recent_posts(), [])


class CollectForXPostsTest(unittest.TestCase):
    def test_skips_announcements_and_non_news(self):
        posts = x_collector.parse_api_response(API_RESPONSE, "pukujiji")

        def fake_find(item, en_keywords, pool, skip_if_not_news=False):
            self.assertTrue(skip_if_not_news)
            if item["video_id"] == "x_100":
                return {"newsworthy": False}, []
            return {"newsworthy": True, "story_en": "s", "entities": ["Hexed"]}, [{"title": "t", "link": "l"}]

        with mock.patch.object(x_collector, "is_enabled", return_value=True), mock.patch.object(
            x_collector, "get_recent_posts", return_value=posts
        ), mock.patch.object(collect_news.video_matcher, "find_news_for_video", side_effect=fake_find), mock.patch.object(
            collect_news.translator, "translate_keywords", return_value=[]
        ), mock.patch.object(x_collector, "save_cache"):
            result = collect_news.collect_for_x_posts([])

        self.assertEqual([p["id"] for p in result["posts"]], ["300", "200"])
        self.assertEqual(result["skipped"], 2)  # 動画の告知 (50) + ニュースではない (100)
        self.assertEqual(result["posts"][0]["overseas_news"], [{"title": "t", "link": "l"}])


class ReportXSectionTest(unittest.TestCase):
    BASE = {"generated_at": "now", "channels": [], "by_channel": [], "domestic_enabled": False}

    def test_section_lists_posts_with_quoted_text_and_news(self):
        post = x_collector.parse_api_response(API_RESPONSE, "pukujiji")[0]
        post.update(
            story_en="NBC cut Columbus from Frosty",
            overseas_news=[{"title": "NBC edits out Columbus", "link": "https://n/1", "source": "Fox", "published_at": "", "relation_label": "同じ話題"}],
        )
        x = {"username": "pukujiji", "enabled": True, "posts": [post], "skipped": 2}
        md = build_markdown_report({**self.BASE, "x_posts": x})
        headings = [line for line in md.splitlines() if line.startswith("## ")]
        self.assertEqual(headings[1], "## 2. X (@pukujiji) の投稿・引用に関連する海外ニュース")
        self.assertEqual(headings[2], "## 3. 海外で話題 × 視聴者が興味を持ちそうなニュース")
        self.assertIn("(今回 2 件を除外)", md)
        self.assertIn("#### [引用] ", md)
        self.assertIn("<https://x.com/pukujiji/status/300>", md)
        self.assertIn("- 本文: これはひどい…", md)
        self.assertIn("- 引用元 (@someone): NBC edits out Christopher Columbus", md)
        self.assertIn("  - 【同じ話題】[NBC edits out Columbus](https://n/1) - Fox", md)

    def test_disabled_section_explains_setup(self):
        x = {"username": "pukujiji", "enabled": False, "posts": [], "skipped": 0}
        md = build_markdown_report({**self.BASE, "x_posts": x})
        self.assertIn("`X_BEARER_TOKEN`", md)


if __name__ == "__main__":
    unittest.main()
