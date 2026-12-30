"""Registry of tools supplied by active integrations."""

import asyncio
import json
import re
from copy import deepcopy
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .capabilities import CapabilityRegistry, tool_destination
from .conversations import ConversationRef
from .plugin_compat import LEGACY_DELIVERY


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["pending", "succeeded", "failed"]
    message: str = Field(default="", max_length=6000)
    operation_id: str = Field(default="", max_length=500)
    images: list[str] = Field(default_factory=list, max_length=10)
    videos: list[str] = Field(default_factory=list, max_length=4)
    evidence_images: list[str] = Field(default_factory=list, max_length=10)
    next_arguments: dict[str, JsonValue] | None = None
    data: dict[str, JsonValue] = Field(default_factory=dict)

    @model_validator(mode="after")
    def validate_result(self):
        if self.state == "pending" and not self.operation_id:
            raise ValueError("pending tool requires an operation_id")
        if self.next_arguments is not None and (self.state != 'succeeded'
                or {'request_id','operation_id'} & self.next_arguments.keys()
                or len(json.dumps(self.next_arguments,ensure_ascii=False,allow_nan=False).encode()) > 16384):
            raise ValueError('invalid tool continuation')
        if any(len(value) != 64 or any(c not in "0123456789abcdef" for c in value)
               for value in self.images + self.videos + self.evidence_images):
            raise ValueError("tool media must reference registered asset hashes")
        if self.state != "succeeded" and (self.images or self.videos or self.evidence_images):
            raise ValueError("unfinished tools cannot supply result media")
        if len(json.dumps(self.data, ensure_ascii=False, allow_nan=False).encode()) > 65536:
            raise ValueError("structured tool data exceeds 64 KiB")
        return self


class ToolRegistry:
    def __init__(self):
        self.handlers = {}
        self.channels = None
        self.capabilities = CapabilityRegistry(self)
        self._registered = {}
        self._internal: set[str] = set()
        self._timeouts = {}
        self._interruptible = {}

    def register(self, name: str, handler, *, description: str, input_schema: dict,
                 continuation=False, timeout: int = 30, interruptible: bool = True,
                 required_delivery: Literal['images', 'videos'] | None = None, internal: bool = False):
        if (not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', name) or
                name in self._registered or name in self.handlers):
            raise ValueError('invalid or duplicate tool name')
        if (not callable(handler) or not isinstance(description, str) or not description.strip()
                or len(description) > 1000 or not isinstance(input_schema, dict)
                or input_schema.get('type') != 'object' or type(continuation) is not bool
                or type(timeout) is not int or not 1 <= timeout <= 1800
                or type(interruptible) is not bool):
            raise ValueError('tool requires a handler, description and object input schema')
        schema = json.loads(json.dumps(input_schema, allow_nan=False))
        self._registered[name] = ({'name':name, 'description':description, 'input':schema,
                                  'continuation':continuation}, handler)
        if delivery := required_delivery or LEGACY_DELIVERY.get(name):
            self._registered[name][0]['required_delivery'] = delivery
        self._timeouts[name] = timeout
        self._interruptible[name] = interruptible
        if internal:
            self._internal.add(name)
        self.enable(name)

    def disable(self, name: str):
        if name not in self._registered:
            raise KeyError(name)
        self.handlers.pop(name, None)

    def enable(self, name: str):
        self.handlers[name] = self._registered[name][1]

    def unregister(self, name: str):
        self.disable(name)
        self._internal.discard(name)
        del self._registered[name]
        self._timeouts.pop(name, None)
        self._interruptible.pop(name, None)

    def definitions(self, *, enabled_only=False) -> list[dict]:
        return [deepcopy(spec) | {'enabled': name in self.handlers}
                for name, (spec, _) in tuple(self._registered.items())
                if self.model_visible(name) and (not enabled_only or name in self.handlers)]

    def model_visible(self, name: str) -> bool:
        return name not in self._internal

    def continues(self, name):
        return bool(name in self._registered and self._registered[name][0]['continuation'])

    def can_deliver(self, name, destination):
        if not destination or name not in self._registered:
            return True
        required = self._registered[name][0].get('required_delivery')
        if not required:
            return True
        ref = ConversationRef.from_key(destination) if isinstance(destination, str) else destination
        return self.channels is not None and self.channels.supports(ref, required)

    def is_interruptible(self, name: str) -> bool:
        return bool(self._interruptible.get(name, True))

    def validate_call(self, name, arguments):
        """Check the JSON envelope and declared scalar fields; providers validate semantics/nesting."""
        if not isinstance(name, str) or name not in self.handlers:
            raise ValueError('tool is not enabled')
        if (not isinstance(arguments, dict) or {'request_id','operation_id'} & arguments.keys()
                or len(json.dumps(arguments,ensure_ascii=False,allow_nan=False).encode()) > 16384):
            raise ValueError('invalid tool arguments')
        schema = self._registered[name][0]['input'] if name in self._registered else {}
        properties = schema.get('properties', {})
        if (set(schema.get('required', [])) - arguments.keys()
                or schema.get('additionalProperties') is False and arguments.keys() - properties.keys()):
            raise ValueError('tool arguments do not match declared fields')
        types = {'string':(str,), 'integer':(int,), 'number':(int,float),
                 'boolean':(bool,), 'object':(dict,), 'array':(list,), 'null':(type(None),)}
        for key, value in arguments.items():
            rule = properties.get(key, {})
            kind = rule.get('type')
            if kind in types and type(value) not in types[kind]:
                raise ValueError('tool argument type mismatch')
            if 'enum' in rule and value not in rule['enum']:
                raise ValueError('tool argument outside declared choices')
            if isinstance(value, str) and not rule.get('minLength',0) <= len(value) <= rule.get('maxLength',16384):
                raise ValueError('tool argument length outside declared bounds')
            if type(value) in (int,float) and not rule.get('minimum',float('-inf')) <= value <= rule.get('maximum',float('inf')):
                raise ValueError('tool argument outside declared bounds')
        return json.loads(json.dumps(arguments,allow_nan=False))

    async def invoke(self, name: str, payload: dict, *, request_id: str = "",
                     operation_id: str = "", destination=None) -> dict:
        handler = self.handlers.get(name)
        if handler is None:
            return {"state": "unavailable", "message": "该技能尚未启用或已移除"}
        if not self.can_deliver(name, destination):
            return {"state": "unavailable", "message": "当前会话无法接收该工具的输出"}
        timeout = self._timeouts.get(name, 30)
        previous = tool_destination.set(destination)
        try:
            async with asyncio.timeout(timeout):
                result = await handler(payload | {"request_id":request_id, "operation_id":operation_id})
        finally:
            tool_destination.reset(previous)
        result = ToolResult.model_validate(result)
        if result.next_arguments is not None and not self.continues(name):
            raise ValueError('tool has no continuation permission')
        return result.model_dump()
