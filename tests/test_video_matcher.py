"""動画と海外記事の照合 (video_matcher) のオフラインテスト。ネットワークと Claude はモックする。"""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime, timedelta

from config import VIDEO_MATCH_DAYS_AFTER, VIDEO_MATCH_DAYS_BEFORE
from src import claude_client, video_matcher
from src.json_cache import JsonCache
from src.report import build_markdown_report

HEXED_VIDEO = {
    "video_id": "vid_hexed",
    "title": "いよいよ公開！ディズニー最新作「ビリーと魔法のはじまり」の興行収入が壊滅...水準はあの悪夢「ウィッシュ」と同等",
    "description": "参考: https://boundingintocomics.com/hexed-box-office/ \nTwitter: https://x.com/pukujiji",
    "published_at": "2026-11-30T09:00:00+00:00",
}


_PUB = datetime(2026, 11, 30)
# 動画公開日 (2026-11-30) を基準にした検索期間 (config の設定に追従する)
WINDOW = (
    (_PUB - timedelta(days=VIDEO_MATCH_DAYS_BEFORE)).strftime("%Y-%m-%d"),
    (_PUB + timedelta(days=VIDEO_MATCH_DAYS_AFTER + 1)).strftime("%Y-%m-%d"),
)
DATE_OPS = f"after:{WINDOW[0]} before:{WINDOW[1]}"


def _art(title, link, source="X", date="2026-11-29T10:00:00+00:00", summary="", category="world"):
    return {"title": title, "link": link, "source": source, "summary": summary, "published_at": date, "category": category}


# 海外記事プール: 一般語 (Criticism, Film) だけが一致する記事を多く含める
POOL = [
    _art("Jason Wilcox leaves Manchester United after heavy criticism from fans", "p1"),
    _art("Channel 4 pulls documentary after criticism", "p2"),
    _art("Film festival announces lineup", "p3"),
    _art("Film critics pick the year's best", "p4"),
    _art("Hexed opens in third at Thanksgiving box office, tracking close to Wish", "p5", "Bounding into comics"),
] + [_art(f"Disney news item {i}", f"d{i}") for i in range(3)] + [
    _art(f"Some film story {i}", f"f{i}") for i in range(10)
] + [_art(f"Minister faces criticism over plan {i}", f"c{i}") for i in range(3)]


class SourceLinksTest(unittest.TestCase):
    def test_extracts_news_links_and_skips_social(self):
        desc = (
            "参考: https://variety.com/2026/film/news/hexed-box-office-1234/ 。\n"
            "https://www.youtube.com/watch?v=abc https://x.com/a https://bit.ly/xyz\n"
            "出典（https://www.bbc.co.uk/news/articles/c1）"
        )
        self.assertEqual(
            video_matcher.extract_source_links(desc),
            ["https://variety.com/2026/film/news/hexed-box-office-1234/", "https://www.bbc.co.uk/news/articles/c1"],
        )


class SearchHelpersTest(unittest.TestCase):
    def test_search_window_around_publish_date(self):
        self.assertEqual(video_matcher.search_window("2026-11-30T09:00:00+00:00"), WINDOW)
        self.assertIsNone(video_matcher.search_window(""))

    def test_specific_entities_drops_words_common_in_pool(self):
        specific = video_matcher.specific_entities(["Hexed", "Film", "Criticism"], POOL)
        self.assertEqual(specific, ["Hexed"])

    def test_keyword_judgement_rejects_generic_only_matches(self):
        entities = ["Hexed", "Disney", "Film"]
        specific = ["Hexed"]
        cands = [
            _art("Film critics pick the year's best", "a"),
            _art("Disney's Hexed opens third at box office", "b"),
            _art("Hexed review", "c"),  # 珍しい語1つだけ・1語 → 不採用
        ]
        result = video_matcher._judge_with_keywords(entities, specific, cands)
        self.assertEqual(result, {"a": "unrelated", "b": "related", "c": "unrelated"})

    def test_keyword_judgement_accepts_single_multiword_name(self):
        result = video_matcher._judge_with_keywords(
            ["Godzilla Minus Zero"], ["Godzilla Minus Zero"], [_art("Godzilla Minus Zero hit by IMDb review bombing", "g")]
        )
        self.assertEqual(result["g"], "related")


class _Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(video_matcher, "GOOGLE_NEWS_INTERVAL_SEC", 0)
        p.start()
        self.addCleanup(p.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, attr in (("plans.json", "_plan_cache"), ("judge.json", "_judge_cache")):
            p = mock.patch.object(video_matcher, attr, JsonCache(os.path.join(tmp.name, name)))
            p.start()
            self.addCleanup(p.stop)
        self.queries = []

        def fake_fetch(url, source="", params=None):
            self.queries.append(params["q"])
            return [
                _art("Disney's Hexed box office bomb mirrors Wish", "g1", "SlashFilm", category="search"),
                _art("Hexed: inside Disney's troubled witch movie", "g2", "Variety", date="2026-11-20T00:00:00+00:00"),
            ]

        p = mock.patch.object(video_matcher, "_fetch_feed", side_effect=fake_fetch)
        p.start()
        self.addCleanup(p.stop)


class FindNewsWithoutClaudeTest(_Base):
    def test_uses_specific_names_and_date_window(self):
        with mock.patch.object(claude_client, "ANTHROPIC_API_KEY", ""):
            plan, news = video_matcher.find_news_for_video(HEXED_VIDEO, ["Hexed", "Disney", "Wish", "Film"], POOL)
        self.assertEqual(plan["by"], "keywords")
        # 記事プールで珍しい固有名詞 (Hexed, Wish) を両方含む記事を検索する
        self.assertEqual(self.queries, [f'"Hexed" "Wish" {DATE_OPS}'])
        links = [a["link"] for a in news]
        self.assertIn("p5", links)
        self.assertIn("g1", links)
        self.assertFalse({"p1", "p2", "p3", "p4"} & set(links))
        self.assertTrue(all(a["relation"] == "related" for a in news))


class FakeClaude:
    """検索計画と照合の2種類のリクエストに答えるフェイク。"""

    def __init__(self):
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.calls.append(kw)
        if "story_en" in kw["output_config"]["format"]["schema"]["properties"]:
            data = {
                "story_en": "Disney's animated film Hexed had a weak box office opening comparable to Wish.",
                "entities": ["Hexed", "Disney", "Wish"],
                "queries": ["Hexed box office Wish"],
            }
        else:
            lines = kw["messages"][0]["content"].split("Candidate articles:\n", 1)[1].splitlines()
            items = []
            for line in lines:
                i, text = line.split(". ", 1)
                rel = "same" if "box office" in text else ("related" if "Hexed" in text else "unrelated")
                items.append({"id": int(i), "relation": rel})
            data = {"items": items}
        return SimpleNamespace(
            stop_reason="end_turn",
            content=[SimpleNamespace(type="text", text=json.dumps(data))],
            _request_id="req",
        )


class FindNewsWithClaudeTest(_Base):
    def test_plan_and_judgement_with_cache(self):
        fake = FakeClaude()
        with mock.patch.object(claude_client, "ANTHROPIC_API_KEY", "sk-test"), mock.patch.object(
            claude_client, "_client", fake
        ):
            plan, news = video_matcher.find_news_for_video(HEXED_VIDEO, ["Hexed"], POOL)
            calls_first = len(fake.calls)
            plan2, news2 = video_matcher.find_news_for_video(HEXED_VIDEO, ["Hexed"], POOL)

        self.assertEqual(plan["by"], "claude")
        self.assertEqual(self.queries[0], f"Hexed box office Wish {DATE_OPS}")
        self.assertEqual(calls_first, 2)  # 検索計画 + 照合
        self.assertEqual(len(fake.calls), 2)  # 2回目はキャッシュのみ
        self.assertEqual(news, news2)

        relations = [(a["link"], a["relation"]) for a in news]
        # 同じ話題が先、関連が後。一般語だけの記事は含まれない
        self.assertEqual(relations[0][1], "same")
        self.assertIn(("g2", "related"), relations)
        self.assertFalse({"p1", "p2", "p3", "p4"} & {link for link, _ in relations})
        self.assertEqual(news[0]["relation_label"], "同じ話題")

    def test_invalid_key_falls_back_to_keywords(self):
        with mock.patch.object(claude_client, "ANTHROPIC_API_KEY", "sk-test"), mock.patch.object(
            claude_client, "create_json", side_effect=claude_client.ClaudeAuthError("bad key")
        ):
            plan, news = video_matcher.find_news_for_video(HEXED_VIDEO, ["Hexed", "Disney"], POOL)
        self.assertEqual(plan["by"], "keywords")
        self.assertTrue(news)


class GoogleNewsThrottleTest(unittest.TestCase):
    def test_waits_between_searches(self):
        with mock.patch.object(video_matcher, "_fetch_feed", return_value=[]), mock.patch.object(
            video_matcher, "_last_search", 0.0
        ), mock.patch.object(video_matcher.time, "sleep") as sleep, mock.patch.object(
            video_matcher.time, "monotonic", side_effect=[100.0, 100.0, 100.5, 100.5]
        ):
            video_matcher.search_google_news("a", None)
            video_matcher.search_google_news("b", None)
        sleep.assert_called_once()
        self.assertAlmostEqual(sleep.call_args[0][0], video_matcher.GOOGLE_NEWS_INTERVAL_SEC - 0.5)


class ReportSectionTest(unittest.TestCase):
    def test_only_related_news_channels_listed_with_labels(self):
        video = {
            "title": "ビリーと魔法のはじまり", "url": "https://youtu.be/x", "published_at": "2026-11-30",
            "story_en": "Hexed flops", "search_entities": ["Hexed"],
            "source_links": ["https://variety.com/a"],
            "overseas_news": [
                {"title": "Hexed flops", "link": "l1", "source": "Variety", "published_at": "", "relation_label": "同じ話題"},
            ],
        }
        result = {
            "generated_at": "now", "channels": [],
            "by_channel": [
                {"name": "すみあお", "handle": "@sumiaojiji", "related_news": False, "videos": [dict(video, title="自分の動画")]},
                {"name": "プク太", "handle": "@pukujiji", "related_news": True, "videos": [video]},
            ],
        }
        md = build_markdown_report(result)
        self.assertNotIn("@sumiaojiji", md)
        self.assertNotIn("自分の動画", md)
        self.assertIn("### プク太 (@pukujiji)", md)
        self.assertIn("  - 【同じ話題】[Hexed flops](l1) - Variety", md)
        self.assertIn("  - <https://variety.com/a>", md)
        self.assertIn("- 検索した固有名詞: Hexed", md)


if __name__ == "__main__":
    unittest.main()
