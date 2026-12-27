import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import requests


_KEY_QUERY_RE = re.compile(r"([?&]key=)[^&\s'\"}\])]+", re.IGNORECASE)


def _parse_bool_env(raw: Any, default: bool = False) -> bool:
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return default
    val = str(raw).strip().lower()
    if val in ("true", "1", "yes", "on"):
        return True
    if val in ("false", "0", "no", "off", ""):
        return False
    return default


class GeminiClient:
    """動態查詢 /v1beta/models 並支援免費／付費雙金鑰分流與降級容錯。"""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(
        self,
        api_key: Optional[str] = None,
        paid_api_key: Optional[str] = None,
        use_paid_fallback: Optional[bool] = None,
        timeout: int = 30,
        rate_limit_backoff: float = 4.0,
        degrade_after_429: int = 2,
    ):
        # 優先讀取 GEMINI_API_KEY_FREE，向後相容舊 GEMINI_API_KEY（刪除舊鍵後仍可獨立運作）
        free_key = (
            api_key
            if api_key is not None
            else (
                os.environ.get("GEMINI_API_KEY_FREE", "").strip()
                or os.environ.get("GEMINI_API_KEY", "").strip()
            )
        )
        self.free_api_key = str(free_key or "").strip()
        if not self.free_api_key:
            raise ValueError("缺少 GEMINI_API_KEY_FREE 環境變數（亦未偵測到向後相容的 GEMINI_API_KEY）")

        paid_raw = (
            paid_api_key
            if paid_api_key is not None
            else os.environ.get("GEMINI_API_KEY_PAID", "")
        )
        self.paid_api_key = str(paid_raw or "").strip()
        self.use_paid_fallback = (
            bool(use_paid_fallback)
            if use_paid_fallback is not None
            else _parse_bool_env(os.environ.get("USE_PAID_FALLBACK", "false"), default=False)
        )

        # 相容既有屬性名稱
        self.api_key = self.free_api_key
        self.timeout = timeout
        self.rate_limit_backoff = max(1.0, float(rate_limit_backoff))
        self.degrade_after_429 = max(1, int(degrade_after_429))
        self.consecutive_429 = 0
        self.total_429 = 0
        self.quota_degraded = False

        # 免費／付費模型清單分開動態輪巡與快取（付費清單採首次使用時延遲查詢）
        self.free_models_pool: List[str] = self._discover_flash_models(self.free_api_key, "FREE")
        self.free_permanent_failed: set = set()
        self.free_timeout_counts: Dict[str, int] = {}

        self.paid_models_pool: Optional[List[str]] = None
        self.paid_permanent_failed: set = set()
        self.paid_timeout_counts: Dict[str, int] = {}

        # 相容既有測試與呼叫端存取
        self.models_pool = self.free_models_pool
        self.permanent_failed = self.free_permanent_failed
        self.timeout_counts = self.free_timeout_counts

    def _has_distinct_paid_key(self) -> bool:
        return bool(self.paid_api_key) and (self.paid_api_key != self.free_api_key)

    def _mask_sensitive(self, text: Any) -> str:
        s = str(text or "")
        s = _KEY_QUERY_RE.sub(r"\1***REDACTED***", s)
        for secret in (self.free_api_key, self.paid_api_key):
            if secret and len(secret) >= 6 and secret in s:
                s = s.replace(secret, "***REDACTED***")
        return s

    def _headers(self, api_key: Optional[str] = None) -> Dict[str, str]:
        return {"x-goog-api-key": api_key or self.free_api_key}

    def _parse_version_key(self, model_name: str) -> tuple:
        nums = [int(x) for x in re.findall(r"\d+", model_name)]
        while len(nums) < 3:
            nums.append(0)
        is_preview = 1 if ("exp" in model_name or "preview" in model_name) else 2
        return (tuple(nums[:3]), is_preview)

    def _discover_flash_models(self, api_key: Optional[str] = None, tier_label: str = "FREE") -> List[str]:
        url = f"{self.BASE_URL}/models"
        excluded = ("audio", "image", "tts", "omni", "live", "robotics", "native")
        try:
            resp = requests.get(url, headers=self._headers(api_key), timeout=15)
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
                print(f"[GeminiClient][{tier_label}] 動態偵測可用 Flash 模型順序: {candidates}")
                return candidates
        except Exception as exc:
            print(f"[GeminiClient][{tier_label}] 動態查詢模型失敗，改用多模型備援清單: {self._mask_sensitive(exc)}")

        return ["gemini-2.5-flash", "gemini-2.5-flash-lite"]

    def _get_paid_models_pool(self) -> List[str]:
        if self.paid_models_pool is None:
            self.paid_models_pool = self._discover_flash_models(self.paid_api_key, "PAID")
        return self.paid_models_pool

    def _request_model_once(
        self,
        api_key: str,
        model: str,
        prompt: str,
        tier_label: str,
        models_pool: List[str],
        permanent_failed: set,
        timeout_counts: Dict[str, int],
        track_rate_limit: bool = True,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[int], str]:
        """對單一模型發出 1 次 generateContent 請求；回傳 (解析結果或 None, HTTP 狀態碼或 None, 遮罩後錯誤訊息)。"""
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
                headers=self._headers(api_key),
                json=payload,
                timeout=self.timeout,
            )
            if resp.status_code in (400, 404):
                print(f"[GeminiClient][{tier_label}] 模型 {model} 回傳 {resp.status_code}（永久略過），切換下一個...")
                permanent_failed.add(model)
                return None, resp.status_code, f"HTTP {resp.status_code}: {self._mask_sensitive(resp.text[:200])}"

            if resp.status_code == 429:
                if track_rate_limit:
                    self.consecutive_429 += 1
                    self.total_429 += 1
                    if self.consecutive_429 >= self.degrade_after_429:
                        self.quota_degraded = True
                        self.rate_limit_backoff = max(self.rate_limit_backoff, 4.0)
                    print(
                        f"[GeminiClient][{tier_label}] 模型 {model} 觸發限流 (429，連續 {self.consecutive_429} 次)，"
                        f"休息 {self.rate_limit_backoff:g} 秒後切換下一個..."
                    )
                    time.sleep(self.rate_limit_backoff)
                else:
                    print(f"[GeminiClient][{tier_label}] 模型 {model} 觸發限流 (429)。")
                return None, 429, f"HTTP 429: {self._mask_sensitive(resp.text[:200])}"

            if resp.status_code in (500, 503):
                print(f"[GeminiClient][{tier_label}] 模型 {model} 暫時忙碌 ({resp.status_code})，切換下一個...")
                if track_rate_limit:
                    time.sleep(1)
                return None, resp.status_code, f"HTTP {resp.status_code}: {self._mask_sensitive(resp.text[:200])}"

            resp.raise_for_status()
            body = resp.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            if track_rate_limit:
                self.consecutive_429 = 0
            timeout_counts[model] = 0
            return json.loads(text), 200, ""

        except requests.Timeout as exc:
            timeout_counts[model] = timeout_counts.get(model, 0) + 1
            print(
                f"[GeminiClient][{tier_label}] 模型 {model} 請求逾時 "
                f"(timeout={self.timeout}s，累計 {timeout_counts[model]} 次)，切換下一個..."
            )
            if timeout_counts[model] >= 2 and model in models_pool:
                models_pool.remove(model)
                models_pool.append(model)
                timeout_counts[model] = 0
                print(f"[GeminiClient][{tier_label}] 模型 {model} 連續超時 2 次，自動移至備援佇列尾端。")
            return None, None, self._mask_sensitive(exc)

        except (requests.ConnectionError, KeyError, json.JSONDecodeError) as exc:
            masked = self._mask_sensitive(exc)
            print(f"[GeminiClient][{tier_label}] 模型 {model} 暫時異常 ({masked})，切換下一個...")
            return None, None, masked

        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            masked = self._mask_sensitive(exc)
            print(f"[GeminiClient][{tier_label}] 模型 {model} HTTP 異常 ({status or 'unknown'})，切換下一個...")
            return None, status, f"HTTP {status or 'unknown'}: {masked[:200]}"

    def generate_json(self, prompt: str, prefer_paid: bool = False) -> Dict[str, Any]:
        tried_paid = False

        # 路徑 1：若任務明確判定需使用付費模型／進階能力且已設定付費 Key，先嘗試付費 Key；失敗則無縫退回免費流程
        if prefer_paid and self.paid_api_key:
            tried_paid = True
            paid_pool = self._get_paid_models_pool()
            active_paid = [m for m in paid_pool if m not in self.paid_permanent_failed]
            paid_last_err = "無可用付費模型"
            for model in active_paid:
                result, _status, err = self._request_model_once(
                    api_key=self.paid_api_key,
                    model=model,
                    prompt=prompt,
                    tier_label="PAID",
                    models_pool=paid_pool,
                    permanent_failed=self.paid_permanent_failed,
                    timeout_counts=self.paid_timeout_counts,
                    track_rate_limit=False,
                )
                if result is not None:
                    return result
                paid_last_err = err
            print(f"[GeminiClient] 付費 Key 優先呼叫失敗（{self._mask_sensitive(paid_last_err)}），無縫退回免費 Key 動態輪巡流程...")

        # 路徑 2：優先使用免費 Key 動態輪巡可用模型（最多兩輪）
        last_err = "無可用免費模型"
        saw_rate_limit = False
        saw_429_or_503 = False

        for round_idx in range(2):
            active_models = [m for m in self.free_models_pool if m not in self.free_permanent_failed]
            for model in active_models:
                result, status, err = self._request_model_once(
                    api_key=self.free_api_key,
                    model=model,
                    prompt=prompt,
                    tier_label="FREE",
                    models_pool=self.free_models_pool,
                    permanent_failed=self.free_permanent_failed,
                    timeout_counts=self.free_timeout_counts,
                    track_rate_limit=True,
                )
                if result is not None:
                    return result
                last_err = err
                if status in (429, 503):
                    saw_429_or_503 = True
                if status in (403, 429):
                    saw_rate_limit = True

            if round_idx == 0:
                print("[GeminiClient][FREE] 第一輪模型皆忙碌，休息 5 秒後重試第二輪...")
                time.sleep(5)

        if saw_rate_limit:
            self.quota_degraded = True

        # 路徑 3：僅於遇到 HTTP 429 或 503、USE_PAID_FALLBACK=true 且設有不同把付費 Key 時，付費 Key 重試最多 1 次
        if (not tried_paid) and saw_429_or_503 and self.use_paid_fallback and self._has_distinct_paid_key():
            paid_pool = self._get_paid_models_pool()
            active_paid = [m for m in paid_pool if m not in self.paid_permanent_failed]
            if active_paid:
                chosen_paid_model = active_paid[0]
                print(
                    f"[GeminiClient] 免費 Key 遭遇 429/503 且已開啟 USE_PAID_FALLBACK，"
                    f"改用付費 Key（{chosen_paid_model}）重試最多 1 次..."
                )
                result, _p_status, p_err = self._request_model_once(
                    api_key=self.paid_api_key,
                    model=chosen_paid_model,
                    prompt=prompt,
                    tier_label="PAID-FALLBACK",
                    models_pool=paid_pool,
                    permanent_failed=self.paid_permanent_failed,
                    timeout_counts=self.paid_timeout_counts,
                    track_rate_limit=False,
                )
                if result is not None:
                    return result
                raise RuntimeError(
                    f"免費 Key 遭遇 429/503 且付費 Key 單次備援重試亦失敗: {self._mask_sensitive(p_err)}"
                )

        fallback_hint = (
            "（未設定不同把 GEMINI_API_KEY_PAID 或 USE_PAID_FALLBACK 未開啟）"
            if (not self.use_paid_fallback or not self._has_distinct_paid_key())
            else ""
        )
        raise RuntimeError(f"所有免費 Gemini 模型皆呼叫失敗{fallback_hint}: {self._mask_sensitive(last_err)}")
