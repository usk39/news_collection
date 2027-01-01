# news_collection

「すみれ＆あおいの時事ニュース」(`@sumiaojiji`) と「プク太の世界時事ニュース」(`@pukujiji`) の2つのYouTubeチャンネルを対象に、

1. **プク太の世界時事ニュースの動画で取り上げている話題と「同じ話題」「関連する」海外ニュース** (**海外ニュースサイト**のみ)
2. **X (@pukujiji) が投稿・引用・リポストした話題と「同じ話題」「関連する」海外ニュース**
3. **両チャンネルの視聴者が興味を持ちそうな / 実際に興味を持っているニュース** (海外で話題のニュース・海外メディアが報じる日本・国内トレンド)

を自動で収集し、Markdown / JSON のレポートとして出力するツールです。台本作成 (すみれ・あおいの時事ニュース解説動画) のネタ探しを効率化することを目的としています。

## 仕組み

```
 YouTube (Data API v3 / APIキー無しならチャンネルRSS)
   │ 直近動画・再生数・高評価数・人気コメント
   ▼
 [キーワード抽出]
   │
   ├─ (プク太の動画のみ) 話題の特定 → 英語の固有名詞・検索語
   │     → 英語版Google News (動画公開日の前後) + 海外各社RSS
   │     → 「同じ話題」「関連」「無関係」を判定 ──▶ 動画と同じ話題・関連する海外ニュース
   ▼
 [視聴者関心プロファイル]
   = 動画テーマ × 再生数の重み + 人気コメントの頻出語 + 定番テーマ(シードキーワード)
   │
   ├─▶ 海外各社の最新記事をスコアリング ──▶ 海外で話題 × 視聴者が興味を持ちそうなニュース
   ├─▶ 日本に言及した海外記事を抽出     ──▶ 海外メディアが報じる日本
   └─▶ 日本語Google Newsの見出しをスコアリング ──▶ 国内トレンド

 [Claude API] (ANTHROPIC_API_KEY 設定時)
   海外記事の見出し ──▶ 日本語訳 + 2〜3文の日本語要約 (原題も併記)
```

### 動画と同じ話題・関連する海外ニュース (レポート1章)
対象は `config.CHANNELS` で `related_news: True` にしたチャンネル (初期設定ではプク太の世界時事ニュースのみ) の動画です。すみれ＆あおいの時事ニュースの動画は1章には載せず、視聴者の関心の推定 (2章) にだけ使います。

動画1本ごとに次の3段階で、動画のネタ元になった海外報道や、その続報・反応を探します。

1. **話題の特定**: 動画タイトル・概要欄から、話題の要約 (英語)・英語の固有名詞 (人名・作品名・企業名など)・検索語を作ります。
   - `ANTHROPIC_API_KEY` があれば Claude が担当し、日本語の作品名を英語の原題に直すなどして検索語を組み立てます (結果は動画ごとに `cache/video_plans.json` に保存し、再計算しません)。
   - なければ、キーワードを英訳 (① `config.KEYWORD_TRANSLATIONS` ② 英数字語はそのまま ③ 日本語版Wikipediaの言語間リンク) したものを使います。
2. **候補集め**: 英語版 Google News を **動画公開日の前後** (`VIDEO_MATCH_DAYS_BEFORE` 日前〜`VIDEO_MATCH_DAYS_AFTER` 日後) の期間で検索し、海外各社RSSの最新記事からも固有名詞を含む記事を集めます (国内ニュースサイトは検索しません)。
3. **判定**: 各候補を「同じ話題」(動画と同じ出来事を報じた記事)「関連」(同じ人物・作品・騒動の続報や背景)「無関係」に分け、前の2つだけを載せます。
   - `ANTHROPIC_API_KEY` があれば Claude が判定します (記事ごとに `cache/video_judgements.json` に保存し、毎日の実行では新しい候補だけを判定)。
   - なければ固有名詞の一致で判定します。海外記事全体によく出てくる語 ("Criticism", "Film" など) だけの一致は採用せず、珍しい固有名詞を含んで2語以上一致した記事 (または "Godzilla Minus Zero" のような複数語の固有名詞が一致した記事) だけを「関連」とします。この方式では「同じ話題」かどうかまでは判定できません。

あわせて、概要欄に載っているリンク (SNS・YouTube・通販・短縮URLは除く) を「参照元の可能性」として表示します。

### X (@pukujiji) の投稿・引用に関連する海外ニュース (レポート2章)
プク太さんの X アカウントの直近7日間の投稿・引用・リポストについて、1章と同じ仕組み (話題の特定 → 英語版 Google News 検索 → 「同じ話題」「関連」の判定) で海外ニュースを探します。引用・リポスト元の投稿の本文や、投稿内の記事リンクも話題の特定に使います。

- **対象外の投稿**: YouTube 動画の告知 (1章と重複するため) と、短すぎる投稿は照合しません。Claude を使う場合は、あいさつ・雑談・配信告知など「特定のニュースの話ではない」と判定した投稿も除きます。
- **投稿の取得方法** (どちらか一方を設定。どちらもなければこの章は「未設定」と表示されます):
  1. **X API** (`X_BEARER_TOKEN`): [X Developer Portal](https://developer.x.com) でアプリを作り、ベアラートークンを発行してクレジットを購入します。X API は従量課金で、投稿の読み取り1件あたり数円程度です。前回取得した投稿より新しいものだけを読み取り、取得済みの投稿は `cache/x_posts.json` に残すので、毎日の実行で同じ投稿に何度も課金されません。
  2. **RSS フィード** (`X_FEED_URL`): [RSSHub](https://docs.rsshub.app) など、X のアカウントを RSS に変換するサービスのフィードURLを指定します。無料で使えるものもありますが、X 側の仕様変更で止まりやすく、引用元の本文は取得できません。
- 対象アカウント・期間・件数は `config.py` の `X_USERNAME` / `X_LOOKBACK_DAYS` / `X_MAX_POSTS_PER_RUN` で変更できます。

### 視聴者が興味を持ちそうな / 持っているニュース
「視聴者の関心プロファイル」を次の3つから作ります。
1. **動画テーマ × 再生数**: チャンネル内の再生数中央値に対する比率 (0.5〜3倍) で重み付け。よく再生された動画のテーマ = 視聴者が実際に興味を持っているテーマ。
2. **人気コメントの頻出語** (APIキー設定時): 再生数上位の動画のコメントから、視聴者が反応しているポイントを抽出。
3. **定番テーマ** (`config.INTEREST_SEED_KEYWORDS_EN`): 米国政治、中国・台湾、ハリウッド、ポリコレ/DEI論争、など両チャンネルで扱われやすいテーマ。

これを使い、海外各社の最新記事を次のスコアで並べます。

```
score = カテゴリ重み × (1 + 関心プロファイル一致度) × (1 + 報道媒体数ボーナス) × 鮮度
```

「報道媒体数」は似た見出しを何社が報じているかで、多くの海外メディアが同時に報じている = 国際的に大きなニュースとして上位に来ます。

### 収集対象の海外ニュースサイト (初期設定)

| 分野 | サイト |
| --- | --- |
| 国際総合 | BBC News, The Guardian, Al Jazeera, NPR, DW, France 24, ABC News |
| 米国政治・社会 | Fox News, New York Post, Politico, The Hill |
| 経済・IT | BBC Business, CNBC, BBC Technology, The Verge |
| ハリウッド・エンタメ・スポーツ | Deadline, Variety, The Hollywood Reporter, BBC Sport |
| アジア・日本 | The Japan Times, NHK WORLD, BBC Asia, South China Morning Post |
| 横断検索 | 英語版 Google News (US / GB) ※ Reuters, AP, NYT などもここ経由で拾えます |

`config.OVERSEAS_FEEDS` にRSSのURLを追加・削除するだけで対象サイトを変更できます。

### 海外記事の日本語訳・要約 (Claude API)

`ANTHROPIC_API_KEY` を設定すると、レポートに載る海外記事の見出しを Claude で日本語に訳し、2〜3文の日本語要約を付けます。レポートでは日本語見出しがリンクになり、その下に原題と要約が並びます。

```
- **[トランプ氏、トランスジェンダー選手に関する大統領令に署名](https://...)** - Fox News (2026-09-25T10:00) [score: 2.64] _[米国政治・社会 / 3媒体が報道 / 関心語: Trump, transgender]_
  - 原題: Trump signs order on transgender athletes
  - 要約: トランプ米大統領が…する大統領令に署名したと報じている。
```

- **根拠はRSSの見出しとリード文だけ**: 記事本文は取得しません。書かれていない数字・発言・背景は付け足さず、「〜と報じている」など報道であることが分かる書き方をするよう指示しています。台本に使う前に、元記事で事実を確認してください。
- **費用を抑える工夫**: 15件ずつまとめて1リクエストで処理し、訳した結果は記事URLごとに `cache/ja_summaries.json` にキャッシュします。毎日の実行では新しい記事だけが翻訳されます。1回の実行で新たに翻訳する件数は `JA_SUMMARY_MAX_ARTICLES` (初期値150) が上限で、スコア上位の記事から順に処理します。
- **モデル**: 初期設定は `claude-opus-5`、思考の深さ (effort) は `low` です (翻訳・要約はこれで十分な品質になります)。環境変数 `NEWS_CLAUDE_MODEL` / `NEWS_CLAUDE_EFFORT` で変更できます (1章の話題の特定・記事の判定にも同じ設定を使います)。安全分類器が拒否した場合は、サーバー側で別モデルに自動フォールバックします (`fallbacks: "default"`)。
- APIキーが未設定、または `--no-ja-summary` を付けた場合は、英語の見出しのまま出力されます。

## セットアップ

```bash
pip install -r requirements.txt
cp .env.example .env
# .env に YouTube Data API v3 のAPIキーを設定 (Google Cloud Consoleで発行)
```

YouTube Data API v3 のキーは [Google Cloud Console](https://console.cloud.google.com/apis/credentials) で発行できます (YouTube Data API v3 を有効化してください)。

`YOUTUBE_API_KEY` が未設定でも、YouTubeの公開RSSフィード (直近15本・再生数付き) で動画を取得して動作します。APIキーを設定すると、より多くの動画と人気コメントの分析まで行えます。

> ⚠️ APIキーは `.env` (git管理外) かGitHub ActionsのSecretsにだけ保存し、`.env.example` などコミットされるファイルには書かないでください。

## 使い方

```bash
python collect_news.py
# または
python collect_news.py --max-videos 10 --output-dir output
python collect_news.py --no-domestic   # 国内トレンド (レポート4章) を省略して海外ニュースだけ収集
python collect_news.py --no-ja-summary # 海外記事の日本語訳・要約を省略
python collect_news.py --no-x          # X の投稿に関連するニュースを省略
```

実行すると `output/` 配下に以下が生成されます。

- `news_report_<timestamp>.md` / `.json`: そのときの完全なレポート
- `latest.md` / `latest.json`: 最新レポートへの固定パス (Botや他ツールからの参照用)

レポートの構成:
1. 動画と同じ話題・関連する海外ニュース (プク太の世界時事ニュースの動画ごと)
2. X (@pukujiji) の投稿・引用に関連する海外ニュース (投稿ごと)
3. 海外で話題 × 視聴者が興味を持ちそうなニュース
4. 海外メディアが報じる日本
5. 国内で話題 × 視聴者が興味を持ちそうなニュース (`--no-domestic` を付けた場合は出力されません)

視聴者の関心キーワードプロファイルはスコアリングの内部でのみ使い、Markdownレポートには載せません (`latest.json` の `keyword_profile` / `keyword_profile_en` で確認できます)。

## 対象チャンネル・パラメータの変更

`config.py` で以下を調整できます。

| 項目 | 説明 |
| --- | --- |
| `CHANNELS` | 対象チャンネルのハンドル・チャンネルID一覧。`related_news: True` のチャンネルだけ1章 (同じ話題・関連する海外ニュース) の対象 |
| `VIDEO_MATCH_DAYS_BEFORE` / `VIDEO_MATCH_DAYS_AFTER` | 1章の検索期間 (動画公開日の何日前〜何日後) |
| `VIDEO_MATCH_MAX_CANDIDATES` | 1章で動画1本あたり判定にかける候補記事の最大数 |
| `X_USERNAME` / `X_LOOKBACK_DAYS` / `X_MAX_POSTS_PER_RUN` | X の対象アカウント・対象期間 (日)・1回に照合する投稿数 |
| `MAX_VIDEOS_PER_CHANNEL` | チャンネルごとに遡る動画数 |
| `NEWS_LOOKBACK_DAYS` | 動画関連ニュースの検索期間 (日) |
| `MAX_GENERAL_TRENDS` | 一般トレンドニュースの保持件数 |
| `TREND_TOPIC_WEIGHTS` | ニュースカテゴリごとの重み |
| `STOPWORDS` | キーワード抽出から除外する一般語 |
| `OVERSEAS_FEEDS` | 海外ニュースサイトのRSS一覧 (名前・URL・カテゴリ) |
| `OVERSEAS_CATEGORY_WEIGHTS` | 海外ニュースのカテゴリごとの重み |
| `OVERSEAS_GOOGLE_NEWS_EDITIONS` | 横断検索に使う英語版Google Newsのエディション |
| `INTEREST_SEED_KEYWORDS_EN` | 視聴者の定番関心テーマ (英語) |
| `KEYWORD_TRANSLATIONS` | 日本語→英語の手動翻訳辞書 (訳を固定したい語を追加) |
| `CLAUDE_MODEL` / `CLAUDE_EFFORT` | 日本語訳・要約に使うモデルと effort (環境変数 `NEWS_CLAUDE_MODEL` / `NEWS_CLAUDE_EFFORT`) |
| `JA_SUMMARY_BATCH_SIZE` / `JA_SUMMARY_MAX_ARTICLES` | 1リクエストの記事数 / 1回の実行で新規に翻訳する上限 |
| `COMMENT_VIDEOS_PER_CHANNEL` / `MAX_COMMENTS_PER_VIDEO` | コメント分析の対象動画数・コメント数 |

## 定期自動実行 (GitHub Actions)

`.github/workflows/collect_news.yml` で毎日1回 (JST 22:00) 自動実行するワークフローを用意しています。国内トレンドは不要なため、自動実行では `--no-domestic` を付けて海外ニュースだけを収集しています。

1. リポジトリの Settings → Secrets and variables → Actions に `YOUTUBE_API_KEY`・`ANTHROPIC_API_KEY`・`X_BEARER_TOKEN` を登録 (いずれも任意)。X API の代わりに RSS フィードを使う場合は、同じ画面の Variables タブに `X_FEED_URL` を登録
2. ワークフローが自動実行され、`output/latest.md` / `latest.json` がリポジトリにコミットされます (キーワード英訳・日本語要約のキャッシュは Actions のキャッシュに保存) (手動実行は `workflow_dispatch` から可能)

ローカルの cron で動かす場合は以下のようなエントリでも実行できます。

```
0 22 * * * cd /path/to/news_collection && /usr/bin/python3 collect_news.py --no-domestic >> collect.log 2>&1
```

## ディレクトリ構成

```
news_collection/
├── collect_news.py        # エントリポイント
├── config.py               # 設定値
├── src/
│   ├── youtube_collector.py  # YouTube Data API / RSS 連携
│   ├── keyword_extractor.py  # タイトル/概要欄からキーワード抽出
│   ├── news_search.py        # 日本語 Google News RSS 検索
│   ├── overseas_news.py      # 海外ニュースサイト収集・スコアリング
│   ├── translator.py         # キーワード英訳 (辞書 + Wikipedia)
│   ├── video_matcher.py      # 動画と同じ話題・関連する海外記事の検索・判定
│   ├── x_collector.py        # X の投稿・引用・リポストの取得 (X API / RSS)
│   ├── ja_summarizer.py      # 海外記事の日本語訳・要約 (Claude API)
│   ├── claude_client.py      # Claude API 呼び出しの共通処理
│   ├── json_cache.py         # 実行をまたぐキャッシュ
│   ├── trend_collector.py    # 国内トレンドニュース収集・スコアリング
│   ├── relevance.py          # 関連度スコアリング・関心プロファイル
│   └── report.py             # Markdown/JSONレポート生成
├── .github/workflows/collect_news.yml  # 定期自動実行
└── output/                 # 生成レポート (latest.md 以外はgit管理外)
```

## 制限事項・注意

- Google News RSS の仕様変更やアクセス制限により、取得できるニュース件数が変動することがあります。
- キーワード抽出は正規表現ベースの軽量実装のため、複雑な固有名詞や口語表現は取りこぼす場合があります。精度を上げたい場合は `janome` または `sudachipy` の導入を検討してください (`keyword_extractor.py` は `janome` があれば自動的に優先利用します)。
- 海外記事の英訳は固有名詞中心のため、「大コケ」のような口語は訳されず海外検索には使われません。訳を固定したい語は `KEYWORD_TRANSLATIONS` に追加してください。
- 海外ニュースサイトのRSS URLは各社の都合で変わることがあります。取得に失敗したフィードは警告ログを出してスキップされます。
- 実行環境からのアウトバウンドHTTPS通信 (YouTube / news.google.com / 各海外ニュースサイト / ja.wikipedia.org / api.anthropic.com) が必要です。サンドボックス環境などでネットワークが制限されている場合は動作しません。
