from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator


class Config(BaseModel):
    """Steam 状态播报插件配置。"""

    steam_api_key: list[str] = Field(
        default_factory=list,
        description="Steam Web API Key，支持单个字符串或列表",
    )
    steam_proxy: str | None = Field(default=None, description="HTTP 代理地址")
    steam_request_interval: int = Field(
        default=60,
        description="Steam 状态轮询间隔（秒）",
    )
    steam_broadcast_send_delay: float = Field(
        default=2.0,
        description="多个场景播报之间的发送间隔（秒）",
    )
    steam_broadcast_type: Literal["all", "part", "none"] = Field(
        default="part",
        description="播报配图模式：all（全员状态图）/ part（开玩卡片）/ none（纯文本）",
    )
    steam_disable_broadcast_on_startup: bool = Field(
        default=False,
        description="是否跳过 Bot 连接时的 Steam 状态预取；首轮始终只建立基线",
    )
    steam_stop_confirm_count: int = Field(
        default=2,
        ge=1,
        description="确认玩家停止游玩所需的连续空状态轮询次数；设为 1 时立即播报停玩",
    )
    steam_default_ignored_games: list[str] = Field(
        default_factory=lambda: [
            "Wallpaper Engine",
            "Lossless Scaling",
            "Soundpad",
            "Blender",
        ],
        description="默认忽略播报的游戏名或 AppID 列表",
    )
    steam_font_regular_path: str = Field(
        default="fonts/MiSans-Regular.ttf",
        description="Regular 字体文件路径",
    )
    steam_font_light_path: str = Field(
        default="fonts/MiSans-Light.ttf",
        description="Light 字体文件路径",
    )
    steam_font_bold_path: str = Field(
        default="fonts/MiSans-Bold.ttf",
        description="Bold 字体文件路径",
    )
    steam_api_max_retries: int = Field(
        default=3,
        description="单个 API Key 的最大重试次数",
    )
    steam_api_batch_delay: float = Field(
        default=1.5,
        description="分批请求间隔（秒）",
    )
    steam_api_backoff_factor: float = Field(
        default=2.0,
        description="重试指数退避基数",
    )
    steam_cache_ttl: int = Field(
        default=86400,
        description="图片缓存过期时间（秒）",
    )
    steam_itad_api_key: str | None = Field(
        default=None,
        description="可选的 IsThereAnyDeal API Key；配置后商店卡片启用国区史低与近 1 年价格曲线",
    )

    @field_validator("steam_api_key", mode="before")
    @classmethod
    def ensure_list(cls, v: str | list[str]) -> list[str]:
        if isinstance(v, str):
            return [v] if v else []
        return v

    @field_validator("steam_default_ignored_games")
    @classmethod
    def clean_ignored_games(cls, v: list[str]) -> list[str]:
        return [cleaned for item in v if (cleaned := item.strip())]

    @field_validator("steam_itad_api_key", mode="before")
    @classmethod
    def clean_itad_api_key(cls, v: str | None) -> str | None:
        if isinstance(v, str):
            return v.strip() or None
        return v
