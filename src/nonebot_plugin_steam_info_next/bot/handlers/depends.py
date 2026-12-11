"""命令处理器专用的前置门卫依赖。"""

from __future__ import annotations

from nonebot.adapters import Bot, Event
from nonebot.exception import FinishedException
from nonebot.params import Depends
from nonebot.permission import SUPERUSER
from nonebot_plugin_alconna import UniMessage
from nonebot_plugin_uninfo import ADMIN, OWNER
from nonebot_plugin_uniref import (
    RefContext,
    RefUnavailableError,
    SceneKind,
    TargetUnavailableError,
    ref_to_target,
)

from ..runtime import get_availability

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
    get_availability().mark_reachable(bot.adapter.get_name(), scene.type, scene.id)


async def _guard_scene_silent(bot: Bot, refs: RefContext) -> None:
    """被动监听场景校验：仅在可投递的群聊或文字频道放行，私聊或不可达场景静默结束。"""
    try:
        scene = refs.scene_ref
        if scene.type not in (SceneKind.GROUP, SceneKind.CHANNEL_TEXT):
            raise FinishedException
        ref_to_target(scene)
    except (RefUnavailableError, TargetUnavailableError):
        raise FinishedException from None
    get_availability().mark_reachable(bot.adapter.get_name(), scene.type, scene.id)


async def _guard_admin(bot: Bot, event: Event) -> None:
    """校验当前操作者具备管理员、所有者或超级用户权限，否则回复提示并结束。"""
    if not await ADMIN_PERMISSION(bot, event):
        await UniMessage("仅管理员可以使用该命令").finish()


# 放进 parameterless 顺序执行：先校验场景再校验管理员，同时避免并发依赖组包装 FinishedException。
SceneGuard = Depends(_guard_scene)
SilentSceneGuard = Depends(_guard_scene_silent)
AdminGuard = Depends(_guard_admin)
