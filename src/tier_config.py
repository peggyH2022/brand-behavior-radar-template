from dataclasses import dataclass
import os


@dataclass(frozen=True)
class TierProfile:
    name: str
    max_backfill_per_run: int
    allow_parallel_monitoring: bool
    require_keyword_filter: bool
    call_interval_sec: float
    compact_news_limit: int
    unlisted_news_limit: int
    backfill_max_items_per_query: int
    recent_max_items_per_query: int
    backfill_max_events: int
    rate_limit_backoff_sec: float
    max_api_calls_per_run: int
    deep_backfill: bool = False


FREE_PROFILE = TierProfile(
    name="FREE",
    max_backfill_per_run=2,
    allow_parallel_monitoring=False,
    require_keyword_filter=True,
    call_interval_sec=5.0,
    compact_news_limit=18,
    unlisted_news_limit=12,
    backfill_max_items_per_query=10,
    recent_max_items_per_query=5,
    backfill_max_events=3,
    rate_limit_backoff_sec=4.0,
    max_api_calls_per_run=15,
    deep_backfill=False,
)

PRO_PROFILE = TierProfile(
    name="PRO",
    max_backfill_per_run=5,
    allow_parallel_monitoring=True,
    require_keyword_filter=True,
    call_interval_sec=1.5,
    compact_news_limit=28,
    unlisted_news_limit=18,
    backfill_max_items_per_query=15,
    recent_max_items_per_query=8,
    backfill_max_events=5,
    rate_limit_backoff_sec=2.0,
    max_api_calls_per_run=40,
    deep_backfill=True,
)

VALID_TIER_MODES = ("FREE", "PRO", "AUTO")


def get_tier_config(mode: str = "") -> TierProfile:
    normalized = (mode or os.environ.get("TIER_MODE", "FREE")).strip().upper()
    if normalized in ("PRO", "AUTO"):
        return PRO_PROFILE
    return FREE_PROFILE


class TierController:
    """管理 FREE / PRO / AUTO 執行參數，遇額度異常或連續 429 時自動降級至 FREE。"""

    def __init__(self, requested_mode: str = ""):
        raw = (requested_mode or os.environ.get("TIER_MODE", "FREE")).strip().upper()
        if raw not in VALID_TIER_MODES:
            print(f"[Tier] 無法辨識 TIER_MODE={raw!r}，安全預設為 FREE。")
            raw = "FREE"
        self.requested_mode = raw
        self.profile: TierProfile = get_tier_config(raw)
        self.downgraded = False
        self.downgrade_reason = ""
        self.api_calls = 0
        print(
            f"[Tier] 啟動模式: requested={self.requested_mode}, active={self.profile.name} "
            f"(backfill={self.profile.max_backfill_per_run}, "
            f"parallel_48h={self.profile.allow_parallel_monitoring}, "
            f"interval={self.profile.call_interval_sec}s, "
            f"max_calls={self.profile.max_api_calls_per_run})"
        )

    def can_call_api(self) -> bool:
        return self.api_calls < self.profile.max_api_calls_per_run

    def record_api_call(self) -> None:
        self.api_calls += 1

    def downgrade_to_free(self, reason: str) -> bool:
        if self.profile.name == "FREE":
            return False
        self.profile = FREE_PROFILE
        self.downgraded = True
        self.downgrade_reason = reason
        print(
            f"[Tier] ⚠️ 觸發自動降級保護（原因：{reason}），"
            f"已切換回 FREE 保守參數（間隔 5s、429 退避 4s、停用並行 48h 監控）。"
        )
        return True
