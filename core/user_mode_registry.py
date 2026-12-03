from __future__ import annotations

from typing import Dict, Optional, Type

from core.user_modes import BaseUserModeStrategy, PostUserModeStrategy

# v2 §2.3：主页 / 喜欢 / 收藏 / 合集 / 音乐这些批量模式已下线，
# 只保留 post（归档你自己账号的作品）。新增模式必须同时补下载器、
# 提交层校验和用户确认，不能只在这里注册。
SUPPORTED_USER_MODES = ("post",)


class UserModeRegistry:
    def __init__(self):
        self._registry: Dict[str, Type[BaseUserModeStrategy]] = {
            "post": PostUserModeStrategy,
        }

    def get(self, mode: str) -> Optional[Type[BaseUserModeStrategy]]:
        return self._registry.get((mode or "").strip())

    def register(self, mode: str, strategy_cls: Type[BaseUserModeStrategy]) -> None:
        self._registry[(mode or "").strip()] = strategy_cls

    def all_modes(self):
        return sorted(self._registry.keys())
