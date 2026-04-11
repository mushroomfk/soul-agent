"""
主用户认知蒸馏与复刻底座。
"""

from src.owner_bootstrap.compile import (
    LATEST_PROFILE_PATH,
    LATEST_SCORECARD_PATH,
    OWNER_PUBLIC_PATH,
    OWNER_SEED_PATH,
    is_owner_bootstrap_active,
    load_latest_profile,
)

__all__ = [
    "LATEST_PROFILE_PATH",
    "LATEST_SCORECARD_PATH",
    "OWNER_PUBLIC_PATH",
    "OWNER_SEED_PATH",
    "is_owner_bootstrap_active",
    "load_latest_profile",
]
