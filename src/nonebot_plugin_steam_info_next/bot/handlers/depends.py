"""命令处理器专用的前置门卫依赖与图片读取辅助。"""

from __future__ import annotations

from io import BytesIO

import anyio
from nonebot.adapters import Bot, Event
from nonebot.params import Depends
from nonebot.permission import SUPERUSER
from nonebot_plugin_alconna import Image, UniMessage
from nonebot_plugin_uninfo import ADMIN, OWNER
from nonebot_plugin_uniref import (
    RefContext,
    RefUnavailableError,
    SceneKind,
    TargetUnavailableError,
    ref_to_target,
)

from ..runtime import get_steam_client
from ..tasks import availability

ADMIN_PERMISSION = ADMIN() | OWNER() | SUPERUSER


async def _guard_scene(bot: Bot, refs: RefContext) -> None:
    """校验当前命令位于可投递的群聊或文字频道，否则回复提示并结束。"""
    try:
        scene = refs.scene_ref
        if scene.type is SceneKind.PRIVATE:
            await UniMessage("暂不支持在私聊中使用该命令").finish()
        if scene.type not in (SceneKind.GROUP, SceneKind.CHANNEL_TEXT):
            await UniMessage("暂不支持在此场景使用该命令").finish()
        ref_to_target(scene)
    except (RefUnavailableError, TargetUnavailableError):
        await UniMessage("当前场景无法生成可靠的发送目标").finish()
    availability.mark_reachable(bot.adapter.get_name(), scene.type, scene.id)


async def _guard_admin(bot: Bot, event: Event) -> None:
    """校验当前操作者具备管理员、所有者或超级用户权限，否则回复提示并结束。"""
    if not await ADMIN_PERMISSION(bot, event):
        await UniMessage("仅管理员可以使用该命令").finish()


# 放进 parameterless 顺序执行：先校验场景再校验管理员，同时避免并发依赖组包装 FinishedException。
SceneGuard = Depends(_guard_scene)
AdminGuard = Depends(_guard_admin)


async def read_image_bytes(image: Image) -> bytes:
    """从 Alconna Image 段读取原始图片字节，远程图片复用共享客户端与代理。"""
    if image.raw is not None:
        return (
            image.raw.getvalue() if isinstance(image.raw, BytesIO) else bytes(image.raw)
        )
    if image.path is not None:
        return await anyio.Path(image.path).read_bytes()
    if image.url is not None:
        return await get_steam_client().download_bytes(image.url)
    raise ValueError("无法获取图片数据")
