"""档位名与旧名兼容映射。

默认质量档自 2026-12-28 起由 ``standard`` 更名为 ``veryslow``（与 x264/ffmpeg
的慢档命名一致，暗含耗时更长、质量优先；其间曾短暂试用 ``meticulous``）。
旧名 ``standard`` 与 ``meticulous`` 保留为别名：CLI、Python API 与旧 v1/v2/v3
调用仍可使用，但对外报告的档位名统一为 ``veryslow``。
"""
from __future__ import annotations

DEFAULT_PROFILE = "veryslow"
PROFILE_CHOICES = ("veryslow", "fast", "ultrafast")
LEGACY_PROFILE_ALIASES = {"standard": DEFAULT_PROFILE,
                          "meticulous": DEFAULT_PROFILE}


def normalize_profile(profile):
    """把旧档名 standard / meticulous 规范成 veryslow；其它值原样返回。"""
    return LEGACY_PROFILE_ALIASES.get(profile, profile)
