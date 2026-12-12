from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Config(BaseModel):
    """Steam 状态播报插件配置。"""

    steam_api_key: list[str] | str = Field(
        default_factory=list,
        description="Steam Web API Key，支持单个字符串或列表",
    )
    steam_proxy: str | None = Field(default=None, description="HTTP 代理地址")
    steam_request_interval: int = Field(
        default=180,
        ge=30,
        description="Steam 状态轮询间隔（秒）",
    )
    steam_broadcast_type: Literal["all", "part", "none"] = Field(
        default="part",
        description="播报配图模式：all（全员状态图）/ part（开玩卡片）/ none（纯文本）",
    )
    steam_itad_api_key: str | None = Field(
        default=None,
        description="可选的 IsThereAnyDeal API Key；配置后商店卡片启用国区史低与近 1 年价格曲线",
    )

    @field_validator("steam_api_key", mode="before")
    @classmethod
    def ensure_list(cls, v: object) -> object:
        # 兼容 .env 单字符串配置（含全数字被 JSON 解成 int）以及剔除空白项。
        if isinstance(v, str):
            cleaned = v.strip()
            return [cleaned] if cleaned else []
        if isinstance(v, int) and not isinstance(v, bool):
            return [str(v)]
        if isinstance(v, list):
            if not all(isinstance(item, str) for item in v):
                return v
            return [cleaned for item in v if (cleaned := item.strip())]
        return v

    @field_validator("steam_proxy", "steam_itad_api_key", mode="before")
    @classmethod
    def clean_optional_str(cls, v: str | None) -> str | None:
        if isinstance(v, str):
            return v.strip() or None
        return v
