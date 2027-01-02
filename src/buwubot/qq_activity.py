"""QQ plugin settings; routine and heartbeat belong to the core."""

from typing import Any, ClassVar

QQ_SETTINGS_SECTIONS = [
    {"title": 'QQ 账号与连接',
     "description": '',
     "fields": [
         {'key': 'qq_enabled', 'label': '聊天开关', 'type': 'checkbox'},
         {'key': 'qq_provider', 'label': '接入程序', 'options': [['napcat', 'NapCat'], ['snowluma', 'SnowLuma']]},
         {'key': 'self_id', 'label': '机器人 QQ'},
         {'key': 'owner_id', 'label': '主人QQ', 'hint': '将此 QQ 号与本体主人绑定，沿用本地聊天的主人身份。'},
         {'key': 'qq_url', 'label': '服务地址', 'type': 'url'},
         {'key': 'qq_ws_url', 'label': '推送地址', 'placeholder': 'ws:// 或 wss://'},
         {'key': 'qq_token', 'label': '服务令牌', 'type': 'password'},
         {'key': 'qq_ws_token', 'label': '推送令牌', 'type': 'password'},
     ]},
    {"title": 'SnowLuma 连接',
     "description": '',
     "fields": [
         {'key':'snowluma_auto_connect','label':'自动重连','type':'checkbox'},
         {'key':'snowluma_directory','label':'安装目录'},
         {'key':'snowluma_password','label':'控制台密码','type':'password'},
     ]},
    {"title": '主动私聊主号',
     "description": '',
     "fields": [
         {'key':'owner_initiative_enabled','label':'主动私聊','type':'checkbox'},
         {'key':'owner_initiative_interval_minutes','label':'判断间隔','type':'number'},
         {'key':'owner_initiative_unanswered_hours','label':'未回复间隔','type':'number'},
     ]},
    {"title": '消息回复',
     "description": '',
     "fields": [
         {'key': 'qq_voice_mode', 'label': '语音策略',
          'options': [['off', '关闭（默认）'], ['on_request', '仅按明确请求发送'],
                      ['auto', '短回复自动发送']],
          'capability': 'audio.synthesize', 'fallback': '发语音将自动回落文字',
          'hint': '群聊和私聊共用此设置。语音合成按请求最多 300 字，自动模式最多 80 字。'
                  '超长或合成不可用时发送原文。'},
         {'key': 'history_reply_hours', 'label': '离线回复时限', 'type': 'number'},
         {'key': 'qq_ambient_reply_delay_seconds', 'label': '话题观察时长',
          'hint': '仅适用于未直接呼叫机器人的话题。', 'type': 'number'},
     ]},
]

QQ_CONFIGURATION_FIELDS = frozenset(
    field["key"] for section in QQ_SETTINGS_SECTIONS for field in section["fields"]
) | {"group_id", "group_ids", "private_ids", "owner_private_enabled"}


class QQActivity:
    """Management metadata is available without loading the transport."""
    plugin_id = "qq"
    management: ClassVar[dict[str, Any]] = {
        "name": "QQ 聊天", "description": "接入已授权的 QQ 群聊和私聊。",
        "enabled_setting": "qq_enabled", "settings_sections": QQ_SETTINGS_SECTIONS,
    }
    configuration_fields = QQ_CONFIGURATION_FIELDS
    capabilities = frozenset({"group", "private", "quote", "history", "members", "images", "recall",
                              "videos", "standalone_video"})
