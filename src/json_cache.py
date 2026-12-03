"""実行をまたいで結果を保存する、JSONファイルベースの小さなキャッシュ。"""

from __future__ import annotations

import json
import os


class JsonCache:
    def __init__(self, path: str):
        self.path = path
        self._data: dict | None = None

    @property
    def data(self) -> dict:
        if self._data is None:
            try:
                with open(self.path, encoding="utf-8") as f:
                    self._data = json.load(f)
            except (OSError, ValueError):
                self._data = {}
        return self._data

    def save(self) -> None:
        if self._data is None:
            return
        os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=1, sort_keys=True)
