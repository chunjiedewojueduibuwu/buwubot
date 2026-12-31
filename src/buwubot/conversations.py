"""Canonical conversation identities, events and persistent archive, independent of transport."""

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Literal

from .config import Settings
from .schedule import SHANGHAI
from .store import Store


@dataclass(frozen=True)
class ConversationRef:
    kind: Literal["group", "private"]
    target_id: str
    channel_id: str = "qq"

    def __post_init__(self):
        if (self.kind not in {"group", "private"} or not self.target_id or len(self.target_id) > 200
                or any(ord(c) < 32 for c in self.target_id)
                or not re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", self.channel_id)
                or (self.channel_id == "qq" and (not self.target_id.isascii() or not self.target_id.isdigit()))):
            raise ValueError("invalid conversation target")

    @property
    def id(self) -> str:
        key = f"{self.kind}:{self.target_id}"
        return key if self.channel_id == "qq" else f"{self.channel_id}:{key}"

    @property
    def storage_key(self) -> str:
        # Preserve all existing group IDs, source IDs, hashes and vector namespaces.
        return self.target_id if self.channel_id == "qq" and self.kind == "group" else self.id

    @classmethod
    def from_key(cls, key: str):
        parts = key.split(":", 2)
        if len(parts) == 3:
            return cls(parts[1], parts[2], channel_id=parts[0])
        kind, target = parts if len(parts) == 2 else ("group", key)
        return cls(kind, target)


@dataclass(frozen=True)
class RecallEvent:
    conversation_id: str
    message_id: str


@dataclass
class Message:
    id: str
    message_id: str
    group_id: str
    user_id: str
    self_id: str
    time: float
    display_name: str
    nickname: str
    text: str
    segments: list[dict]
    called: bool = False
    recalled: bool = False
    name_mentioned: bool = False
    source_order: int | None = None  # Optional chronological order supplied by the channel.
    source_provider: str = ""
    source_video_urls: list[str] = field(default_factory=list)
    forwarded: dict | None = None  # Derived external material; never replaces the received event.

    @property
    def conversation_id(self) -> str:
        return ConversationRef.from_key(self.group_id).id


def image_segments(message):
    yield from enumerate(message.segments)
    for node in (message.forwarded or {}).get('nodes', []):
        for position, segment in enumerate(node['images']):
            yield 'forward:' + '.'.join(map(str,node['path'])) + f':{position}', segment


def _with_local_time(raw):
    if 'time' not in raw:
        return raw
    try:
        local = datetime.fromtimestamp(raw['time'], SHANGHAI).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        local = None
    return raw | {'local_time': local}


def direct_message_text(message: Message) -> str:
    """Only native top-level text is direct teaching evidence, not derived media/quotes."""
    return ''.join(part['data']['text'] for part in message.segments if part.get('type') == 'text'
                   and isinstance(part.get('data', {}).get('text'), str))


def message_context(message: Message | dict) -> dict:
    raw = _with_local_time(vars(message) if isinstance(message,Message) else message)
    mentions = list(dict.fromkeys(str(part.get('data', {}).get('qq', ''))
        for part in raw.get('segments', []) if part.get('type') == 'at'))
    people = [uid for uid in mentions if uid and uid != 'all']
    self_id = str(raw.get('self_id', ''))
    raw = raw | {'addressing': {'mentioned_user_ids': people,
        'mentions_self': bool(self_id and self_id in people),
        'mentions_other_users': any(uid != self_id for uid in people),
        'mentions_everyone': 'all' in mentions}}
    material = raw.get('forwarded')
    if not material:
        return raw
    # The archive keeps download locators; the model only needs ordered references and analysis.
    return raw | {'forwarded':material | {'nodes':[_with_local_time(node) | {'images':[
        {'type':'image','position':index} for index,_ in enumerate(node['images'])]}
        for node in material['nodes']]}}


def _split_reply_context(context: list[dict], targets: list[Message | dict]):
    targets=[vars(item) if isinstance(item,Message) else item for item in targets]
    if not targets or any('time' not in item for item in targets):
        return context, []
    last=max(targets,key=lambda item:(item['time'],item.get('source_order') or 0))
    ids={item['id'] for item in targets}
    def included(item):
        if item.get('role')=='assistant' or item.get('id') in ids:
            return True
        when=item.get('time')
        if when is None or when<last['time']:
            return True
        if when>last['time']:
            return False
        if (item.get('source_order') is not None and last.get('source_order') is not None
                and item.get('source_provider')==last.get('source_provider')):
            return item['source_order']<=last['source_order']
        return True  # Same-second messages without a comparable order remain available.
    recent, later = [], []
    for item in context:
        (recent if included(item) else later).append(item)
    return recent, later


def reply_context(context: list[dict], targets: list[Message | dict]) -> list[dict]:
    """Keep real sent replies for continuity, even after the target."""
    return _split_reply_context(context, targets)[0]


def later_chat_context(context: list[dict], targets: list[Message | dict], limit: int = 12,
                       *, immediate: list[dict] | None = None) -> list[dict]:
    """Keep immediate follow-ups and the latest incoming messages in chronological order."""
    if limit <= 0:
        return []
    later = _split_reply_context(context, targets)[1]
    if immediate:
        later = list({item['id']: item for item in (*immediate, *later)}.values())
    if len(later) <= limit:
        return later
    first = min(4, limit // 2)
    return later[:first] + later[-(limit - first):]


def resolve_source_ids(values: list, messages: list[Message]) -> list[str]:
    if not isinstance(values,list):
        raise TypeError("source IDs must be an array")
    known={message.id for message in messages}
    native={}
    for message in messages:
        native.setdefault(message.message_id,set()).add(message.id)
    resolved=[]
    for value in values:
        if type(value) not in {str,int}:
            raise ValueError("invalid source ID type")
        value=str(value)
        if value in known:
            resolved.append(value)
        elif len(native.get(value,set()))==1:
            resolved.append(next(iter(native[value])))
        else:
            raise ValueError("model invented or ambiguous source IDs")
    return list(dict.fromkeys(resolved))


class MessageArchive:
    def __init__(self, store: Store):
        self.store = store
        store.connection.executescript("""
            CREATE TABLE IF NOT EXISTS messages(
                id TEXT PRIMARY KEY, group_id TEXT NOT NULL, user_id TEXT NOT NULL,
                message_id TEXT NOT NULL, time REAL NOT NULL, payload TEXT NOT NULL,
                recalled INTEGER NOT NULL DEFAULT 0, received_order INTEGER);
            CREATE INDEX IF NOT EXISTS messages_group_time ON messages(group_id,time);
            CREATE INDEX IF NOT EXISTS messages_group_order ON messages(group_id,received_order);
            CREATE INDEX IF NOT EXISTS messages_group_native_time ON messages(group_id,message_id,time);
            CREATE TABLE IF NOT EXISTS message_aliases(
                alias_id TEXT PRIMARY KEY, canonical_id TEXT NOT NULL,
                provider TEXT NOT NULL);
        """)

    @staticmethod
    def _member(db, group: str, user: str, nickname: str, card: str, observed_at: float):
        row = db.execute("SELECT * FROM members WHERE group_id=? AND user_id=?", (group,user)).fetchone()
        aliases = list(dict.fromkeys([*(json.loads(row["aliases"]) if row else []),
                                     *[name for name in (nickname,card) if name]]))
        display_name = card or nickname or user
        if row and row["updated_at"] > observed_at:
            display_name, observed_at = row["display_name"], row["updated_at"]
        db.execute("INSERT INTO members(group_id,user_id,display_name,aliases,updated_at) "
                   "VALUES(?,?,?,?,?) ON CONFLICT(group_id,user_id) "
                   "DO UPDATE SET display_name=excluded.display_name,aliases=excluded.aliases,"
                   "updated_at=excluded.updated_at", (group,user,display_name,
                   json.dumps(aliases,ensure_ascii=False),observed_at))

    def sync_members(self, records: list[dict], settings: Settings, *, observed_at: float | None = None):
        observed_at = observed_at if observed_at is not None else time.time()
        with self.store.transaction() as db:
            for row in records:
                user = str(row.get("user_id", ""))
                if (str(row.get("group_id", settings.group_id)) != settings.group_id
                        or not user.isascii() or not user.isdigit() or user == settings.self_id):
                    continue
                self._member(db,settings.group_id,user,str(row.get("nickname") or ""),
                             str(row.get("card") or ""),observed_at)

    def record_command_reply(self, source: Message, settings: Settings, segments: list[dict],
                             *, sent_id: str, started_at: float):
        """Archive an already-sent command as a completed receipt, never as incoming work."""
        jid = uuid.uuid4().hex
        payload = {"group_id": source.group_id, "persona_id": settings.persona_id,
                   "source_message_ids": [source.id]}
        reply_id = None if segments and all(seg.get("type") == "video" for seg in segments) else source.message_id
        with self.store.transaction() as db:
            db.execute("INSERT INTO jobs(id,dedupe_key,kind,priority,source_time,payload,state,"
                       "created_at,updated_at) VALUES(?,?,'command',0,?,?,'succeeded',?,?)",
                       (jid, "command:" + jid, source.time, json.dumps(payload), started_at, started_at))
            db.execute("INSERT INTO outgoing(job_id,group_id,reply_id,segments,started_at,status,"
                       "qq_message_id) VALUES(?,?,?,?,?,'sent',?)",
                       (jid, source.group_id, reply_id, json.dumps(segments, ensure_ascii=False),
                        started_at, sent_id))

    @staticmethod
    def _outgoing_text(parts: list[dict]) -> str:
        text = "".join(str(p.get("data", {}).get("text", "")) for p in parts if p.get("type") == "text")
        if text:
            return text
        return "".join({"image": "[图片]", "video": "[视频]"}.get(p.get("type"), "") for p in parts)

    def accept(self, event: Message | RecallEvent | dict | None, settings: Settings) -> Message | None:
        if isinstance(event, dict):
            # Compatibility for old callers; native decoding belongs to the plugin.
            from .channels import builtin_channels
            event = builtin_channels().normalize("qq", event, settings)
        if isinstance(event, RecallEvent):
            if settings.allows_conversation(event.conversation_id):
                with self.store.transaction() as db:
                    db.execute("UPDATE messages SET recalled=1 WHERE group_id=? AND message_id=?",
                               (event.conversation_id, event.message_id))
            return None
        message = event
        if not message or not settings.allows_conversation(message.group_id) or message.user_id == message.self_id:
            return None
        message.name_mentioned = any(alias.casefold() in message.text.casefold() for alias in settings.aliases)
        with self.store.transaction() as db:
            alias = db.execute("SELECT canonical_id FROM message_aliases WHERE alias_id=?",
                               (message.id,)).fetchone()
            if alias:
                db.execute("UPDATE messages SET message_id=? WHERE id=? AND message_id IS NOT ?",
                           (message.message_id, alias[0], message.message_id))
                return None
            exists = db.execute("SELECT id,payload FROM messages WHERE id=?", (message.id,)).fetchone()
            identified = exists and json.loads(exists['payload']).get('source_provider')
            canonical = None if identified else self._transport_duplicate(db, message)
            if canonical:
                db.execute("INSERT INTO message_aliases VALUES(?,?,?)",
                           (message.id, canonical, message.source_provider))
                db.execute("UPDATE messages SET message_id=?,payload=json_set(payload,'$.source_order',?) "
                           "WHERE id=?", (message.message_id, message.source_order, canonical))
                return None
            if exists:
                db.execute("UPDATE messages SET message_id=?,payload=CASE WHEN ? IS NULL THEN payload "
                           "ELSE json_set(payload,'$.source_order',?) END WHERE id=? "
                           "AND (message_id IS NOT ? OR (? IS NOT NULL AND "
                           "json_extract(payload,'$.source_order') IS NOT ?))",
                           (message.message_id, message.source_order, message.source_order, message.id,
                            message.message_id, message.source_order, message.source_order))
                return None
            self._member(db,message.group_id,message.user_id,message.nickname,
                         message.display_name,message.time)
            counter = db.execute("SELECT value FROM state WHERE key='message_sequence'").fetchone()
            order = int(json.loads(counter[0])) + 1 if counter else db.execute(
                "SELECT COALESCE(MAX(received_order),0)+1 FROM messages"
            ).fetchone()[0]
            db.execute("INSERT INTO state VALUES('message_sequence',?) ON CONFLICT(key) "
                       "DO UPDATE SET value=excluded.value", (json.dumps(order),))
            db.execute("INSERT INTO messages(id,group_id,user_id,message_id,time,payload,received_order) "
                       "VALUES(?,?,?,?,?,?,?)",
                       (message.id, message.group_id, message.user_id, message.message_id,
                        message.time, json.dumps(asdict(message), ensure_ascii=False), order))
        return message

    @staticmethod
    def _segment_identity(segments):
        identity = []
        for segment in segments:
            kind, data = segment.get('type'), segment.get('data', {})
            if kind == 'text':
                identity.append(('text', data.get('text', '')))
            elif kind == 'image' and re.fullmatch(r'[a-fA-F0-9]{32}\.(?:jpg|jpeg|png|gif|webp|bmp)',
                                                  str(data.get('file', '')), re.IGNORECASE):
                identity.append(('image', data['file'].split('.')[0].lower()))
            elif kind == 'at':
                identity.append(('at', str(data.get('qq', ''))))
            else:
                return None
        return identity or None

    @staticmethod
    def _transport_duplicate(db, message):
        # Cross-provider matching requires an unambiguous content identity.
        # Temporary image URLs are excluded; only QQ's file hash is comparable.
        identity = MessageArchive._segment_identity(message.segments)
        if message.source_provider not in {"napcat", "snowluma"} or identity is None:
            return None
        rows = db.execute("SELECT * FROM messages WHERE group_id=? AND user_id=? AND time=? "
                          "AND id<>? AND id NOT IN (SELECT alias_id FROM message_aliases)",
                          (message.group_id, message.user_id, message.time, message.id)).fetchall()
        matches = [row for row in rows if (old := json.loads(row['payload'])).get('self_id') == message.self_id
                   and old.get('text') == message.text
                   and MessageArchive._segment_identity(old.get('segments', [])) == identity]
        if len(matches) != 1:
            return None
        old = matches[0]
        old_payload = json.loads(old['payload'])
        old_order = old_payload.get('source_order')
        if old_order is not None and message.source_order is not None and old_order != message.source_order:
            return None
        provider = old_payload.get('source_provider') or 'napcat'
        if provider == message.source_provider:
            return None
        if db.execute("SELECT 1 FROM message_aliases WHERE canonical_id=? AND provider=?",
                      (old['id'], message.source_provider)).fetchone():
            return None
        existing = db.execute("SELECT received_order FROM messages WHERE id=?", (message.id,)).fetchone()
        if existing and existing['received_order'] <= old['received_order']:
            return None
        return old['id']

    def canonical_id(self, message_key: str) -> str:
        rows = self.store.rows("SELECT canonical_id FROM message_aliases WHERE alias_id=?", (message_key,))
        return rows[0][0] if rows else message_key

    def get(self, message_key: str) -> Message | None:
        rows = self.store.rows("SELECT * FROM messages WHERE id=?", (self.canonical_id(message_key),))
        return self._decode(rows[0]) if rows else None

    def _message_rows(self, ids, *, recalled_only=False):
        keys = list(dict.fromkeys(ids))
        if not keys:
            return []
        columns = "k.value" if recalled_only else "k.value AS requested_id, m.*"
        condition = "WHERE m.recalled=1" if recalled_only else ""
        return self.store.rows(f"""
            SELECT {columns}
            FROM json_each(?) k
            LEFT JOIN message_aliases a ON a.alias_id=k.value
            JOIN messages m ON m.id=coalesce(a.canonical_id,k.value)
            {condition}
        """, (json.dumps(keys),))

    def get_many(self, ids) -> dict[str, Message]:
        """Return found messages keyed by requested ID, including transport aliases."""
        return {row["requested_id"]: self._decode(row) for row in self._message_rows(ids)}

    def recalled_ids(self, ids) -> set[str]:
        return {row[0] for row in self._message_rows(ids, recalled_only=True)}

    def quoted(self, messages: list[Message], *, limit: int = 12,
               settings: Settings | None = None) -> list[Message]:
        """Resolve explicit reply chains in the parent's conversation, never globally."""
        pending = list(messages)
        seen = {m.id for m in messages}
        result = []
        for parent in pending:
            for segment in parent.segments:
                native = segment.get('data', {}).get('id') if segment.get('type') == 'reply' else None
                if not isinstance(native, (str, int)) or isinstance(native, bool):
                    continue
                rows = self.store.rows('SELECT * FROM messages WHERE group_id=? AND message_id=? '
                    'AND recalled=0 AND time<=? LIMIT 2', (parent.group_id, str(native), parent.time))
                sources = [self.get(row['id']) for row in rows]
                if settings and self.store.rows("SELECT 1 FROM sqlite_master WHERE name='outgoing'"):
                    outgoing = self.store.rows("SELECT o.*,j.payload FROM outgoing o JOIN jobs j ON j.id=o.job_id "
                        "WHERE o.group_id=? AND o.qq_message_id=? AND o.status='sent' AND o.started_at<=? LIMIT 2",
                        (parent.group_id, str(native), parent.time))
                    for row in outgoing:
                        payload = json.loads(row['payload'])
                        if not (payload.get('persona_id') == settings.persona_id or
                                (not payload.get('persona_id') and payload.get('persona_hash') == settings.persona_fingerprint)):
                            continue
                        parts = json.loads(row['segments'])
                        if not parts:
                            continue
                        # The send receipt stores the reply edge separately from the sent body.
                        if row['reply_id'] is not None:
                            parts = [{'type':'reply','data':{'id':row['reply_id']}}, *parts]
                        sources.append(Message('outgoing:'+row['job_id'], str(native), row['group_id'],
                            settings.self_id, settings.self_id, row['started_at'], settings.persona_name,
                            settings.persona_name, self._outgoing_text(parts), parts))
                if len(sources) != 1:
                    continue
                source = sources[0]
                if source is None or source.recalled or source.id in seen:
                    continue
                seen.add(source.id)
                result.append(source)
                if len(result) >= min(max(limit, 1), 12):
                    return result
                pending.append(source)
        return result

    @staticmethod
    def _decode(row) -> Message:
        payload = json.loads(row["payload"])
        payload.update(message_id=row["message_id"], recalled=bool(row["recalled"]))
        return Message(**payload)

    def recent(self, group_id: str, *, limit: int = 50, after_order: int = 0) -> list[Message]:
        rows = self.store.rows(
            "SELECT * FROM messages WHERE group_id=? AND received_order>? "
            "AND id NOT IN (SELECT alias_id FROM message_aliases) "
            "ORDER BY time DESC,COALESCE(json_extract(payload,'$.source_order'),received_order) DESC,"
            "received_order DESC LIMIT ?", (group_id, after_order, min(limit, 200))
        )
        return [self._decode(row) for row in reversed(rows)]

    def immediate_followups(self, settings: Settings, targets: list[dict]) -> list[dict]:
        """Use the same time and provider ordering as _split_reply_context."""
        if not targets or any('time' not in item for item in targets):
            return []
        last = max(targets, key=lambda item: (item['time'], item.get('source_order') or 0))
        rows = self.store.rows("""
            SELECT * FROM messages WHERE group_id=? AND user_id<>? AND time>=?
            AND (time>? OR (json_extract(payload,'$.source_provider')=?
                            AND json_extract(payload,'$.source_order')>?))
            AND id NOT IN (SELECT alias_id FROM message_aliases)
            AND id NOT IN (SELECT value FROM json_each(?))
            ORDER BY time, COALESCE(json_extract(payload,'$.source_order'),received_order),
                     received_order LIMIT 4
            """, (settings.group_id, settings.self_id, last['time'], last['time'],
                  last.get('source_provider', ''), last.get('source_order'),
                  json.dumps([item['id'] for item in targets])))
        return [message_context(self._decode(row)) | {'role': 'user'} for row in rows]

    def incoming_order(self, group_id: str, self_id: str) -> int:
        rows = self.store.rows('SELECT max(received_order) FROM messages '
            'WHERE group_id=? AND user_id<>? AND id NOT IN (SELECT alias_id FROM message_aliases)',
            (group_id, self_id))
        return rows[0][0] or 0 if rows else 0

    def members(self, group_id: str) -> list[dict]:
        rows = self.store.rows("SELECT * FROM members WHERE group_id=?", (group_id,))
        return [dict(row) | {"aliases": json.loads(row["aliases"])} for row in rows]

    def members_across(self, scopes, *, current_group_id: str | None = None) -> list[dict]:
        """Merge only the supplied scopes. The first scope is preferred unless specified."""
        keys = list(dict.fromkeys(scopes))
        if not keys:
            return []
        rows = self.store.rows(
            "SELECT * FROM members WHERE group_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY (group_id=?) DESC, updated_at DESC, group_id, user_id",
            (json.dumps(keys), current_group_id or keys[0]))
        members = {}
        for row in rows:
            uid = row["user_id"]
            if uid not in members:
                members[uid] = dict(row) | {"aliases": {}}
            entry = members[uid]
            if entry["display_name"] in ("", uid) and row["display_name"]:
                entry["display_name"] = row["display_name"]
            if not entry["preferred_name"]:
                entry["preferred_name"] = row["preferred_name"]
            for name in json.loads(row["aliases"]):
                entry["aliases"][name] = None
        for entry in members.values():
            entry["aliases"] = list(entry["aliases"])
            # The global name editor stores preferred_name on the existing membership rows.
            entry["global_alias"] = entry["preferred_name"]
        return list(members.values())

    def set_preferred_name(self, group_id: str, user_id: str, preferred_name: str):
        with self.store.transaction() as db:
            db.execute("INSERT INTO members(group_id,user_id,display_name,aliases,updated_at,preferred_name) "
                       "VALUES(?,?,?,'[]',?,?) ON CONFLICT(group_id,user_id) "
                       "DO UPDATE SET preferred_name=excluded.preferred_name",
                       (group_id, user_id, preferred_name, time.time(), preferred_name))

    def preferred_names(self, group_id: str, user_ids: set[str]) -> dict[str, str]:
        """Prefer this conversation's name. A QQ account may also have a name elsewhere."""
        if not user_ids:
            return {}
        rows = self.store.rows(
            "SELECT user_id,preferred_name FROM members WHERE preferred_name<>'' "
            "AND user_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY (group_id=?) DESC, group_id", (json.dumps(sorted(user_ids)), group_id))
        names = {}
        for row in rows:
            names.setdefault(row["user_id"], row["preferred_name"])
        return names

    def tag_self_replies(self, settings: Settings):
        # Migrate legacy drafts before a persona edit changes their fingerprint.
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET payload=json_set(payload,'$.persona_id',?) WHERE kind='reply' "
                       "AND json_extract(payload,'$.persona_id') IS NULL "
                       "AND json_extract(payload,'$.persona_hash')=?",
                       (settings.persona_id,settings.persona_fingerprint))

    def context(self, settings: Settings, *, limit: int = 50) -> list[dict]:
        limit = min(max(limit,1),200)
        items = [message_context(message) | {"role":"user"} for message in self.recent(settings.group_id,limit=limit)]
        if self.store.rows("SELECT 1 FROM sqlite_master WHERE name='outgoing'"):
            for row in reversed(self.store.rows("SELECT o.*,j.payload FROM outgoing o JOIN jobs j ON j.id=o.job_id "
                    "WHERE o.group_id=? AND o.status='sent' ORDER BY o.started_at DESC,o.rowid DESC LIMIT ?",
                    (settings.group_id,limit))):
                payload = json.loads(row["payload"])
                if not (payload.get("persona_id") == settings.persona_id or
                        (not payload.get("persona_id") and payload.get("persona_hash") == settings.persona_fingerprint)):
                    continue
                segments = json.loads(row["segments"])
                if not segments:
                    continue
                items.append({"id":"outgoing:"+row["job_id"],"role":"assistant",
                    "group_id":row["group_id"],"message_id":row["qq_message_id"],
                    "persona_id":settings.persona_id,"display_name":settings.persona_name,
                    "user_id":settings.self_id,"time":row["started_at"],"reply_to":row["reply_id"],
                    "text":self._outgoing_text(segments),
                    "segments":segments})
        return sorted(items,key=lambda item:(item["time"],item["role"]=="assistant"))[-limit:]


