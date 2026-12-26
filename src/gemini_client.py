import json
import os
import re
import time
from typing import Any, Dict, List, Optional
import requests


class GeminiClient:
    """動態查詢 /v1beta/models 並優先挑選最新 flash 系列模型，遇 404/429/Timeout 自動切換。"""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
    
    def __init__(
        self,
        api_key: Optional[str] = None,
        timeout: int = 30,
        rate_limit_backoff: float = 4.0,
        degrade_after_429: int = 2,
    ):
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        if not self.api_key:
            raise ValueError("缺少 GEMINI_API_KEY 環境變數")
        self.timeout = timeout
        self.rate_limit_backoff = max(1.0, float(rate_limit_backoff))
        self.degrade_after_429 = max(1, int(degrade_after_429))
        self.consecutive_429 = 0
        self.total_429 = 0
        self.quota_degraded = False
        self.models_pool = self._discover_flash_models()
        self.permanent_failed = set()
        self.timeout_counts: Dict[str, int] = {}

    def _headers(self) -> Dict[str, str]:
        return {"x-goog-api-key": self.api_key}
    
    def _parse_version_key(self, model_name: str) -> tuple:
        nums = [int(x) for x in re.findall(r"\d+", model_name)]
        while len(nums) < 3:
            nums.append(0)
        is_preview = 1 if ("exp" in model_name or "preview" in model_name) else 2
        return (tuple(nums[:3]), is_preview)

    def _discover_flash_models(self) -> List[str]:
        url = f"{self.BASE_URL}/models"
        excluded = ("audio", "image", "tts", "omni", "live", "robotics", "native")
        try:
            resp = requests.get(url, headers=self._headers(), timeout=15)
            resp.raise_for_status()
            data = resp.json()
            candidates = []
            for m in data.get("models", []):
                name = m.get("name", "")
                methods = m.get("supportedGenerationMethods", [])
                if "generateContent" not in methods:
                    continue
                lower = name.lower()
                if "flash" in lower and not any(tag in lower for tag in excluded):
                    candidates.append(name.replace("models/", ""))
            # 標準 flash 優先（依版本降冪），flash-lite 排在後方作為備援
            candidates.sort(
                key=lambda m: (0 if "lite" in m.lower() else 1, self._parse_version_key(m)),
                reverse=True,
            )
            if candidates:
                print(f"[GeminiClient] 動態偵測可用 Flash 模型順序: {candidates}")
                return candidates
        except Exception as exc:
            print(f"[GeminiClient] 動態查詢模型失敗，改用備援清單: {exc}")

        return ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

    def generate_json(self, prompt: str) -> Dict[str, Any]:
        last_err = None
        saw_rate_limit = False
        for round_idx in range(2):
            active_models = [m for m in self.models_pool if m not in self.permanent_failed]
            for model in active_models:
                endpoint = f"{self.BASE_URL}/models/{model}:generateContent"
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": 0.2,
                        "responseMimeType": "application/json",
                    },
                }
                try:
                    resp = requests.post(
                        endpoint,
                        headers=self._headers(),
                        json=payload,
                        timeout=self.timeout,
                    )
                    if resp.status_code in (400, 404):
                        print(f"[GeminiClient] 模型 {model} 回傳 {resp.status_code}（永久略過），切換下一個...")
                        self.permanent_failed.add(model)
                        last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                        continue
                    if resp.status_code == 429:
                        saw_rate_limit = True
                        self.consecutive_429 += 1
                        self.total_429 += 1
                        if self.consecutive_429 >= self.degrade_after_429:
                            self.quota_degraded = True
                            self.rate_limit_backoff = max(self.rate_limit_backoff, 4.0)
                        print(
                            f"[GeminiClient] 模型 {model} 觸發限流 (429，連續 {self.consecutive_429} 次)，"
                            f"休息 {self.rate_limit_backoff:g} 秒後切換下一個..."
                        )
                        last_err = f"HTTP 429: {resp.text[:200]}"
                        time.sleep(self.rate_limit_backoff)
                        continue
                    if resp.status_code in (500, 503):
                        print(f"[GeminiClient] 模型 {model} 暫時忙碌 ({resp.status_code})，切換下一個...")
                        last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
                        time.sleep(1)
                        continue
                    resp.raise_for_status()
                    body = resp.json()
                    text = body["candidates"][0]["content"]["parts"][0]["text"]
                    self.consecutive_429 = 0
                    self.timeout_counts[model] = 0
                    return json.loads(text)
                except requests.Timeout as exc:
                    self.timeout_counts[model] = self.timeout_counts.get(model, 0) + 1
                    print(f"[GeminiClient] 模型 {model} 請求逾時 (timeout={self.timeout}s，累計 {self.timeout_counts[model]} 次)，切換下一個...")
                    if self.timeout_counts[model] >= 2 and model in self.models_pool:
                        self.models_pool.remove(model)
                        self.models_pool.append(model)
                        self.timeout_counts[model] = 0
                        print(f"[GeminiClient] 模型 {model} 連續超時 2 次，自動移至備援佇列尾端。")
                    last_err = str(exc)
                    continue
                except (requests.ConnectionError, KeyError, json.JSONDecodeError) as exc:
                    print(f"[GeminiClient] 模型 {model} 暫時異常 ({exc})，切換下一個...")
                    last_err = str(exc)
                    continue
                except requests.HTTPError as exc:
                    status = exc.response.status_code if exc.response is not None else "unknown"
                    print(f"[GeminiClient] 模型 {model} HTTP 異常 ({status})，切換下一個...")
                    last_err = f"HTTP {status}"
                    if status in (403, 429):
                        saw_rate_limit = True
                    continue
            if round_idx == 0:
                print("[GeminiClient] 第一輪模型皆忙碌，休息 5 秒後重試第二輪...")
                time.sleep(5)
        if saw_rate_limit:
            self.quota_degraded = True
        raise RuntimeError(f"所有 Gemini 模型皆呼叫失敗: {last_err}")

