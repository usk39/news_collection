"""Claude API 呼び出しの共通処理 (構造化出力で JSON を受け取る)。

ANTHROPIC_API_KEY が設定されているときだけ使う。各機能 (日本語要約・動画と記事の照合) は
create_json() を呼び、失敗時は None を受け取って「Claude なし」の処理に切り替える。
"""

from __future__ import annotations

import json
import logging

from config import ANTHROPIC_API_KEY, CLAUDE_EFFORT, CLAUDE_MODEL

logger = logging.getLogger(__name__)

_client = None


class ClaudeAuthError(RuntimeError):
    """APIキーが無効。以降の呼び出しもすべて失敗するので、呼び出し側で打ち切る。"""


def is_enabled() -> bool:
    return bool(ANTHROPIC_API_KEY)


def get_client():
    global _client
    if _client is None:
        import anthropic

        _client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
    return _client


def create_json(system: str, user: str, schema: dict, label: str = "") -> dict | None:
    """system / user プロンプトを送り、schema に沿った JSON を dict で返す。

    レート制限・APIエラー・接続エラー・拒否・出力途切れ・解析失敗のときは警告を出して None。
    APIキーが無効なときは ClaudeAuthError を送出する。
    """
    import anthropic

    try:
        response = get_client().beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={
                "effort": CLAUDE_EFFORT,
                "format": {"type": "json_schema", "schema": schema},
            },
            # 安全分類器による拒否時は、サーバー側で自動的に別モデルへフォールバックさせる
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError as exc:
        raise ClaudeAuthError("ANTHROPIC_API_KEY が無効です") from exc
    except anthropic.RateLimitError as exc:
        logger.warning("Claude API のレート制限に達しました (%s): %s", label, exc)
        return None
    except anthropic.APIStatusError as exc:
        logger.warning("Claude API エラー (%s, %s): %s", label, exc.status_code, exc.message)
        return None
    except anthropic.APIConnectionError as exc:
        logger.warning("Claude API に接続できませんでした (%s): %s", label, exc)
        return None

    if response.stop_reason == "refusal":
        logger.warning("Claude に拒否されました (%s, request_id=%s)", label, response._request_id)
        return None
    if response.stop_reason == "max_tokens":
        logger.warning("Claude の出力が上限で途切れました (%s)", label)
        return None

    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError as exc:
        logger.warning("Claude の出力を解析できませんでした (%s): %s", label, exc)
        return None
    return data if isinstance(data, dict) else None
