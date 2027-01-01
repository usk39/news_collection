"""収集結果をMarkdown / JSONレポートとして出力するモジュール。"""

from __future__ import annotations

import json
import os
from datetime import datetime

_CATEGORY_LABELS = {
    "world": "国際",
    "us_politics": "米国政治・社会",
    "business": "経済",
    "tech": "IT",
    "entertainment": "エンタメ",
    "sports": "スポーツ",
    "japan": "日本",
    "asia": "アジア",
    "search": "検索",
}


def _fmt_article_line(
    article: dict, score_key: str | None = None, indent: str = "", label: str | None = None
) -> str:
    source = f" - {article['source']}" if article.get("source") else ""
    date = f" ({article['published_at'][:16]})" if article.get("published_at") else ""
    score = ""
    if score_key and article.get(score_key) is not None:
        score = f" [score: {article[score_key]}]"
    tag = f"【{label}】" if label else ""
    # 日本語訳がある海外記事は、日本語見出しをリンクにし原題と要約を添える
    if article.get("title_ja"):
        line = f"{indent}- {tag}**[{article['title_ja']}]({article['link']})**{source}{date}{score}"
        line += f"\n{indent}  - 原題: {article['title']}"
        if article.get("summary_ja"):
            line += f"\n{indent}  - 要約: {article['summary_ja']}"
        return line
    return f"{indent}- {tag}[{article['title']}]({article['link']}){source}{date}{score}"


def _fmt_overseas_line(article: dict, score_key: str) -> str:
    line = _fmt_article_line(article, score_key)
    first, sep, rest = line.partition("\n")
    tags = []
    if article.get("category") in _CATEGORY_LABELS:
        tags.append(_CATEGORY_LABELS[article["category"]])
    if article.get("coverage", 1) > 1:
        tags.append(f"{article['coverage']}媒体が報道")
    if article.get("matched_keywords"):
        tags.append("関心語: " + ", ".join(article["matched_keywords"][:4]))
    if tags:
        first += " _[" + " / ".join(tags) + "]_"
    return first + sep + rest


def _fmt_count(value) -> str:
    return f"{value:,}" if isinstance(value, int) else "-"


_X_KIND_LABELS = {"post": "投稿", "quote": "引用", "repost": "リポスト"}


def _shorten(text: str, limit: int = 200) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _add_x_section(add, x: dict, section: int) -> None:
    username = x.get("username", "")
    add(f"## {section}. X (@{username}) の投稿・引用に関連する海外ニュース")
    add("")
    if not x.get("enabled"):
        add(
            "_X の投稿を取得する設定がありません。GitHub の Secrets に `X_BEARER_TOKEN` (X API) を登録するか、"
            "`X_FEED_URL` (RSSHub などのフィード) を設定すると収集されます。_"
        )
        add("")
        return
    add(
        f"@{username} が投稿・引用・リポストした話題について、海外ニュースサイトの記事を探しています。"
        "動画の告知やニュースではない投稿は対象外です"
        + (f" (今回 {x['skipped']} 件を除外)。" if x.get("skipped") else "。")
    )
    add("")
    if not x.get("posts"):
        add("(対象の投稿なし)")
        add("")
        return
    for p in x["posts"]:
        kind = _X_KIND_LABELS.get(p.get("kind"), "投稿")
        add(f"#### [{kind}] {(p.get('created_at') or '')[:10]} <{p['url']}>")
        if p.get("text"):
            add(f"- 本文: {_shorten(p['text'])}")
        ref = p.get("referenced")
        if ref:
            add(f"- {kind}元 (@{ref.get('author', '')}): {_shorten(ref.get('text', ''))} <{ref.get('url', '')}>")
        if p.get("story_en"):
            add(f"- 話題 (英語): {p['story_en']}")
        if p.get("links"):
            add("- 投稿内のリンク:")
            for url in p["links"]:
                add(f"  - <{url}>")
        if p.get("overseas_news"):
            add("- 海外ニュース:")
            for a in p["overseas_news"]:
                add(_fmt_article_line(a, indent="  ", label=a.get("relation_label")))
        else:
            add("- 海外ニュース: 同じ話題・関連する記事は見つかりませんでした")
        add("")


def build_markdown_report(result: dict) -> str:
    lines: list[str] = []
    add = lines.append
    add(f"# ニュース自動収集レポート ({result['generated_at']})")
    add("")
    add("対象チャンネル: " + ", ".join(f"{c['name']} ({c['handle']})" for c in result["channels"]))
    add("")

    # --- 1. 動画関連 (related_news を有効にしたチャンネルのみ) ---
    add("## 1. 動画と同じ話題・関連する海外ニュース")
    add("")
    add(
        "動画で取り上げている話題について、海外ニュースサイトの記事を探しています。"
        "【同じ話題】は動画と同じ出来事を報じた記事、【関連】は同じ人物・作品・騒動の続報や背景の記事です。"
    )
    add("")
    for ch in result["by_channel"]:
        if not ch.get("related_news", True):
            continue
        add(f"### {ch['name']} ({ch['handle']})")
        add("")
        if not ch["videos"]:
            add("_動画情報を取得できませんでした (チャンネルIDまたはYOUTUBE_API_KEYを確認してください)_")
            add("")
            continue
        for v in ch["videos"]:
            add(f"#### 動画: [{v['title']}]({v['url']})")
            add(
                f"- 公開日: {v['published_at'][:10]} / 再生数: {_fmt_count(v.get('view_count'))}"
                f" / 高評価: {_fmt_count(v.get('like_count'))} / 視聴者関心度: x{v.get('interest_weight', 1)}"
            )
            if v.get("story_en"):
                add(f"- 話題 (英語): {v['story_en']}")
            entities = v.get("search_entities") or v.get("keywords_en") or []
            if entities:
                add(f"- 検索した固有名詞: {', '.join(entities)}")
            if v.get("comment_keywords"):
                add(f"- 視聴者コメントの頻出語: {', '.join(v['comment_keywords'])}")
            if v.get("source_links"):
                add("- 概要欄に記載のリンク (参照元の可能性):")
                for url in v["source_links"]:
                    add(f"  - <{url}>")
            if v.get("overseas_news"):
                add("- 海外ニュース:")
                for a in v["overseas_news"]:
                    add(_fmt_article_line(a, "relevance_score", indent="  ", label=a.get("relation_label")))
            else:
                add("- 海外ニュース: 同じ話題・関連する記事は見つかりませんでした")
            add("")

    section = 2

    # --- 2. X の投稿・引用に関連するニュース ---
    if "x_posts" in result:
        _add_x_section(add, result["x_posts"], section)
        section += 1

    # --- 海外トレンド ---
    add(f"## {section}. 海外で話題 × 視聴者が興味を持ちそうなニュース")
    section += 1
    add("")
    add(
        "海外ニュースサイトの最新記事を「両チャンネルの視聴者の関心 (再生数で重み付けした動画テーマ・"
        "コメント・定番テーマ)」「何媒体が同時に報じているか」「鮮度」でスコアリングしています。"
    )
    add("")
    for a in result.get("overseas_trends", []):
        add(_fmt_overseas_line(a, "interest_score"))
    if not result.get("overseas_trends"):
        add("(データなし)")
    add("")

    # --- 海外が報じる日本 ---
    add(f"## {section}. 海外メディアが報じる日本")
    section += 1
    add("")
    for a in result.get("japan_in_overseas", []):
        add(_fmt_overseas_line(a, "interest_score"))
    if not result.get("japan_in_overseas"):
        add("(データなし)")
    add("")

    # --- 国内トレンド (--no-domestic で収集しなかった場合は章ごと省く) ---
    if result.get("domestic_enabled", True):
        add(f"## {section}. 国内で話題 × 視聴者が興味を持ちそうなニュース")
        add("")
        for a in result.get("general_trends", []):
            add(_fmt_article_line(a, "interest_score") + f" _[{a.get('category', '')}]_")
        if not result.get("general_trends"):
            add("(データなし)")
        add("")

    return "\n".join(lines)


def write_report(result: dict, output_dir: str) -> tuple[str, str]:
    os.makedirs(output_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    markdown = build_markdown_report(result)
    json_text = json.dumps(result, ensure_ascii=False, indent=2)

    json_path = os.path.join(output_dir, f"news_report_{timestamp}.json")
    md_path = os.path.join(output_dir, f"news_report_{timestamp}.md")
    for path, text in (
        (json_path, json_text),
        (md_path, markdown),
        (os.path.join(output_dir, "latest.json"), json_text),
        (os.path.join(output_dir, "latest.md"), markdown),
    ):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    return json_path, md_path
