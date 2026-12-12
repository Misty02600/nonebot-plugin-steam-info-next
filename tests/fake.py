from itertools import count
from typing import Any

from nonebot.adapters.onebot.v11 import (
    GroupDecreaseNoticeEvent,
    GroupIncreaseNoticeEvent,
    GroupMessageEvent,
    Message,
    PrivateMessageEvent,
)
from nonebot.adapters.onebot.v11.event import Sender

_message_ids = count(1)


def _message_fields() -> dict[str, Any]:
    """为每个事件生成独立的消息和编号。"""
    return {
        "time": 1000000,
        "self_id": 1,
        "post_type": "message",
        "message_id": next(_message_ids),
        "message": Message("test"),
        "raw_message": "test",
        "font": 0,
    }


def fake_group_message_event_v11(**fields: Any) -> GroupMessageEvent:
    return GroupMessageEvent(
        **{
            **_message_fields(),
            "message_type": "group",
            "sub_type": "normal",
            "user_id": 12345678,
            "group_id": 87654321,
            "sender": Sender(card="", nickname="test", role="member"),
            **fields,
        }
    )


def fake_private_message_event_v11(**fields: Any) -> PrivateMessageEvent:
    return PrivateMessageEvent(
        **{
            **_message_fields(),
            "message_type": "private",
            "sub_type": "friend",
            "user_id": 10,
            "sender": Sender(nickname="test"),
            **fields,
        }
    )


def fake_group_decrease_event_v11(**fields: Any) -> GroupDecreaseNoticeEvent:
    return GroupDecreaseNoticeEvent(
        **{
            "time": 1000000,
            "self_id": 1,
            "post_type": "notice",
            "notice_type": "group_decrease",
            "sub_type": "leave",
            "user_id": 42,
            "group_id": 1001,
            "operator_id": 42,
            **fields,
        }
    )


def fake_group_increase_event_v11(**fields: Any) -> GroupIncreaseNoticeEvent:
    return GroupIncreaseNoticeEvent(
        **{
            "time": 1000000,
            "self_id": 1,
            "post_type": "notice",
            "notice_type": "group_increase",
            "sub_type": "approve",
            "user_id": 42,
            "group_id": 1001,
            "operator_id": 99,
            **fields,
        }
    )
