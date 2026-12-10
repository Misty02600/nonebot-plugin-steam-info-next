"""Steam 播报开关与场景信息更新命令处理器。"""

from __future__ import annotations

import httpx
from arclet.alconna import Alconna, AllParam, Args, CommandMeta
from nonebot.log import logger
from nonebot_plugin_alconna import Image, Match, Text, UniMessage, on_alconna
from nonebot_plugin_uniref import RefContext, encode_ref

from ..runtime import get_store
from .depends import AdminGuard, SceneGuard, read_image_bytes

enable = on_alconna(
    Alconna(
        "steamenable",
        meta=CommandMeta(
            description="启用当前群/频道的 Steam 状态播报（仅管理员）",
            usage="steamenable",
            example="steamenable",
        ),
    ),
    aliases={"启用steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

disable = on_alconna(
    Alconna(
        "steamdisable",
        meta=CommandMeta(
            description="禁用当前群/频道的 Steam 状态播报（仅管理员）",
            usage="steamdisable",
            example="steamdisable",
        ),
    ),
    aliases={"禁用steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

update_scene_info = on_alconna(
    Alconna(
        "steamupdate",
        Args["content?#场景名称与头像图片", AllParam],
        meta=CommandMeta(
            description="更新当前群/频道状态卡顶部的展示名称与头像（仅管理员）",
            usage="steamupdate <名称> <图片>",
            example="steamupdate 开黑群 [图片]",
        ),
    ),
    aliases={"更新群信息"},
    use_cmd_start=True,
    priority=10,
    block=True,
)


@enable.handle(parameterless=[SceneGuard, AdminGuard])
async def enable_handle(refs: RefContext) -> None:
    get_store().enable(refs.scene_ref)
    await UniMessage("已启用 Steam 播报").finish()


@disable.handle(parameterless=[SceneGuard, AdminGuard])
async def disable_handle(refs: RefContext) -> None:
    get_store().disable(refs.scene_ref)
    await UniMessage("已禁用 Steam 播报").finish()


@update_scene_info.handle(parameterless=[SceneGuard, AdminGuard])
async def update_scene_info_handle(
    refs: RefContext,
    content: Match[UniMessage],
) -> None:
    if not content.available:
        await UniMessage("消息中应包含图片和名称").finish()

    avatar_bytes: bytes | None = None
    name_parts: list[str] = []
    for seg in content.result:
        if isinstance(seg, Image) and avatar_bytes is None:
            try:
                avatar_bytes = await read_image_bytes(seg)
            except (ValueError, httpx.RequestError) as exc:
                logger.warning(
                    f"下载场景 {encode_ref(refs.scene_ref)} 头像图片失败: {exc!r}"
                )
                await UniMessage("获取图片失败，请重新发送图片重试").finish()
        elif isinstance(seg, Text) and seg.text.strip():
            name_parts.append(seg.text.strip())

    name = " ".join(name_parts)
    if avatar_bytes is None or not name:
        await UniMessage("消息中应包含图片和名称").finish()

    get_store().update_info(refs.scene_ref, avatar_bytes, name)
    await UniMessage("更新成功").finish()
