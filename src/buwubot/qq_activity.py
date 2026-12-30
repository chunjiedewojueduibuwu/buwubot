"""QQ plugin settings; routine and heartbeat belong to the core."""

from typing import Any, ClassVar

QQ_SETTINGS_SECTIONS = [
    {"title": 'QQ 账号与连接',
     "description": '',
     "fields": [
         {'key': 'qq_enabled', 'label': '启用 QQ 聊天', 'type': 'checkbox'},
         {'key': 'qq_provider', 'label': 'QQ 接入程序', 'options': [['napcat', 'NapCat'], ['snowluma', 'SnowLuma']]},
         {'key': 'self_id', 'label': '机器人 QQ 号'},
         {'key': 'owner_id', 'label': '主号 QQ'},
         {'key': 'qq_url', 'label': '接入服务地址', 'type': 'url'},
         {'key': 'qq_ws_url', 'label': '实时事件推送地址'},
         {'key': 'qq_token', 'label': '服务访问令牌', 'type': 'password'},
         {'key': 'qq_ws_token', 'label': '事件推送令牌', 'type': 'password'},
     ]},
    {"title": '本机自动恢复',
     "description": '',
     "fields": [
         {'key':'snowluma_auto_connect','label':'自动恢复 SnowLuma 连接','type':'checkbox'},
         {'key':'snowluma_directory','label':'SnowLuma 安装目录'},
         {'key':'snowluma_password','label':'SnowLuma 控制台密码','type':'password'},
     ]},
    {"title": '主动私聊主号',
     "description": '',
     "fields": [
         {'key':'owner_initiative_enabled','label':'允许主动私聊主号','type':'checkbox'},
         {'key':'owner_initiative_interval_minutes','label':'主动聊天判断间隔（分钟）','type':'number'},
         {'key':'owner_initiative_unanswered_hours','label':'未回复时再次考虑的间隔（小时）','type':'number'},
     ]},
    {"title": 'QQ 回复设置',
     "description": '',
     "fields": [
         {'key': 'history_reply_hours', 'label': '离线消息通常可回复时限（小时）', 'type': 'number'},
         {'key': 'qq_ambient_reply_delay_seconds', 'label': '非定向话题观察时间（秒）', 'type': 'number'},
     ]},
]

QQ_CONFIGURATION_FIELDS = frozenset(
    field["key"] for section in QQ_SETTINGS_SECTIONS for field in section["fields"]
) | {"group_id", "group_ids", "private_ids", "owner_private_enabled"}


class QQActivity:
    """Management metadata is available without loading the transport."""
    plugin_id = "qq"
    management: ClassVar[dict[str, Any]] = {
        "name": "QQ 聊天", "description": "管理 QQ 账号、连接和授权会话。",
        "enabled_setting": "qq_enabled", "settings_sections": QQ_SETTINGS_SECTIONS,
    }
    configuration_fields = QQ_CONFIGURATION_FIELDS
    capabilities = frozenset({"group", "private", "quote", "history", "members", "images", "recall",
                              "videos", "standalone_video"})
