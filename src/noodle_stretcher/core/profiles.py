"""档位名与旧名兼容映射。

默认质量档自 2026-12-28 起由 ``standard`` 更名为 ``meticulous``
（一丝不苟、精工细作，暗含耗时更长）。旧名 ``standard`` 保留为别名：
CLI、Python API 与旧 v1/v2/v3 调用仍可使用，但对外报告的档位名统一为
``meticulous``。
"""
from __future__ import annotations

DEFAULT_PROFILE = "meticulous"
PROFILE_CHOICES = ("meticulous", "fast", "ultrafast")
LEGACY_PROFILE_ALIASES = {"standard": DEFAULT_PROFILE}


def normalize_profile(profile):
    """把旧档名 standard 规范成 meticulous；其它值原样返回。"""
    return LEGACY_PROFILE_ALIASES.get(profile, profile)
