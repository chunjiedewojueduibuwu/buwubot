"""Durable jobs and the sole final-send/formal-mutation boundary."""

import asyncio
import json
import logging
import random
import re
import time
import uuid
from collections.abc import Callable
from contextvars import ContextVar

from .channels import ChannelError, ChannelRegistry, SendUncertain, builtin_channels
from .config import Settings
from .conversations import ConversationRef, MessageArchive
from .initiative import initiative_valid
from .qq_voice import QQVoice, record_digest
from .store import Store

_committing = ContextVar("buwubot_committing", default=False)
GATEWAY_FAILURES = ('模型认证或配置需要修复', 'gateway HTTP 401', 'gateway HTTP 403', 'gateway HTTP 404')
MAX_JOB_RETRIES = 8
NONTERMINAL_SQL = "state NOT IN ('failed_review','succeeded') AND state NOT GLOB 'skipped_*'"


def delivery_terminal(state: str) -> bool:
    return state in {"failed_review", "succeeded"} or state.startswith("skipped_")


def _response_has_non_text(payload):
    if 'response_has_non_text' in payload:
        return payload['response_has_non_text']
    # Older queues retain the remaining batches and receipts for earlier attachments.
    return bool(payload.get('confirmed_attachments')) or any(
        part.get('type') != 'text'
        for batch in payload.get('response_batches', ()) for part in batch)


def job_failures(payload):
    return (payload.get('failure_count', 0) + payload.get('memory_review_corrections', 0)
            + payload.get('correction_attempts', 0))


def failure_detail(reason):
    detail = ' '.join(reason.split())
    return re.sub(r'https?://\S+|\bBearer\s+[^\s,;]+|\bsk-[A-Za-z0-9_-]+', '[已隐藏]', detail,
                  flags=re.IGNORECASE)[:500]


def record_failure(payload, stage, reason, now):
    detail = failure_detail(reason)
    payload['last_failure'] = detail
    payload['failure_history'] = [*payload.get('failure_history', [])[-11:],
                                  {'time': now, 'stage': stage, 'reason': detail}]
    return detail


class WorkPaused(RuntimeError):
    """Retain the task until the next allowed runtime window."""


def require_coordinator():
    if not _committing.get():
        raise RuntimeError("formal mutations require the coordinator")


class JobQueue:
    def __init__(self, store: Store):
        self.store = store
        self._loop: asyncio.AbstractEventLoop | None = None
        self._changed = asyncio.Event()

    @property
    def changed(self) -> asyncio.Event:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # Synchronous producers may also observe notifications.
            return self._changed
        if self._loop is not loop:
            self._loop = loop
            self._changed = asyncio.Event()
        return self._changed

    def _notify(self):
        # Rotate before waking so every worker observing this generation is notified.
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()

    def enqueue(self, kind: str, payload: dict, *, dedupe_key: str, priority: int,
                source_time: float) -> str:
        jid, now = uuid.uuid4().hex, time.time()
        with self.store.transaction() as db:
            inserted = db.execute(
                "INSERT OR IGNORE INTO jobs(id,dedupe_key,kind,priority,source_time,payload,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (jid, dedupe_key, kind, priority, source_time,
                 json.dumps(payload, ensure_ascii=False), now, now))
            if not inserted.rowcount:
                return db.execute("SELECT id FROM jobs WHERE dedupe_key=?", (dedupe_key,)).fetchone()[0]
        self._notify()
        return jid

    def get(self, jid: str) -> dict | None:
        rows = self.store.rows("SELECT * FROM jobs WHERE id=?", (jid,))
        return self._decode(rows[0]) if rows else None

    @staticmethod
    def _decode(row):
        job = dict(row)
        job["payload"] = json.loads(job["payload"])
        job["claim_token"] = job["payload"].pop("claim_token", None)
        return job

    def promote(self, jid: str, priority: int):
        with self.store.transaction() as db:
            changed = db.execute(
                "UPDATE jobs SET priority=? WHERE id=? AND priority>? "
                "AND state IN ('pending','retry_wait','needs_attention')", (priority, jid, priority))
        if changed.rowcount:
            self._notify()

    def claim(self, now: float, *, kinds: list[str] | None = None, prefer_fresh: bool = False,
              recovery_turn: bool = False, accept: Callable[[dict], bool] | None = None) -> dict | None:
        args: list[float | str] = [now]
        condition = "state IN ('pending','retry_wait') AND next_attempt<=?"
        if kinds:
            condition += " AND kind IN (" + ",".join("?" for _ in kinds) + ")"
            args.extend(kinds)
        if not self.store.rows(f"SELECT 1 FROM jobs WHERE {condition} LIMIT 1", args):
            return None
        # Re-select under the write lock. Another worker may have claimed or promoted a job.
        with self.store.transaction() as db:
            order = "priority,source_time,created_at"
            columns = "id" if accept is None else "*"
            if prefer_fresh:
                columns += (", (state='retry_wait' OR json_extract(payload,'$.last_failure') IS NOT NULL "
                            "OR (kind IN ('scan','memory') AND attempts>0)) AS replay")
                order = "priority," + ("replay DESC," if recovery_turn else "replay,") + "source_time,created_at"
            query = f"SELECT {columns} FROM jobs WHERE {condition} ORDER BY {order}"
            if accept is None:
                row = db.execute(query + " LIMIT 1", args).fetchone()
            else:
                # A paused destination must not hide runnable jobs behind it.
                candidates = db.execute(query, args)
                try:
                    row = next((candidate for candidate in candidates if accept(self._decode(candidate))), None)
                finally:
                    candidates.close()
            if row is None:
                return None
            if kinds == ['memory']:
                self._merge_memory_batches(db, row["id"], now)
            db.execute("UPDATE jobs SET state='running',attempts=attempts+1,updated_at=?,"
                       "payload=json_set(CASE WHEN state='retry_wait' "
                       "THEN json_remove(payload,'$.gateway_wait_lane') ELSE payload END, "
                       "'$.claim_token',?) WHERE id=?",
                       (now, uuid.uuid4().hex, row["id"]))
            job = self.get(row["id"])
            if job is None:
                raise RuntimeError("claimed job disappeared before commit")
            if prefer_fresh:
                job['replay'] = bool(row['replay'])
            return job

    def release_claim(self, jid: str, *, claim_token: str):
        """Retry interrupted work, leaving ambiguous sends to reconciliation."""
        with self.store.transaction() as db:
            changed = db.execute(
                "UPDATE jobs SET state='pending',updated_at=? WHERE id=? AND state='running' "
                "AND json_extract(payload,'$.claim_token')=? "
                "AND NOT EXISTS (SELECT 1 FROM outgoing WHERE job_id=jobs.id "
                "AND status IN ('inflight','uncertain'))", (time.time(), jid, claim_token))
        if changed.rowcount:
            self._notify()

    def _merge_memory_batches(self, db, job_id, now):
        job = self.get(job_id)
        prefix, _, _ = job['dedupe_key'].partition(':')
        limits = {'memory': 30, 'image-memory': 8}
        if prefix not in limits or job['state'] != 'pending' or job['attempts'] or job['last_error']:
            return
        payload = job['payload']
        fields = {'group_id', 'messages', 'context_ids', 'claim_token'}
        if payload.keys() - fields or not payload.get('group_id') or not payload.get('messages'):
            return
        messages = {message['id']: message for message in payload['messages']}
        context = set(payload.get('context_ids', ()))
        focus = messages.keys() - context
        limit = limits[prefix]
        if len(focus) >= limit:
            return
        rows = db.execute(
            "SELECT id,payload FROM jobs WHERE kind='memory' AND state='pending' AND attempts=0 "
            "AND last_error IS NULL AND next_attempt<=? AND id<>? AND priority=? "
            "AND source_time BETWEEN ? AND ? AND dedupe_key GLOB ? "
            "AND json_extract(payload,'$.group_id')=? ORDER BY source_time,created_at LIMIT 40",
            (now, job_id, job['priority'], job['source_time'], job['source_time'] + 900,
             prefix + ':*', payload['group_id']),
        ).fetchall()
        merged = []
        for row in rows:
            incoming = json.loads(row['payload'])
            if incoming.keys() - fields or not incoming.get('messages'):
                continue
            extra = {message['id']: message for message in incoming['messages']}
            extra_context = set(incoming.get('context_ids', ()))
            extra_focus = extra.keys() - extra_context
            combined_focus = focus | extra_focus
            combined_context = (context | extra_context) - combined_focus
            # Images on the same message can carry different descriptions for the same source ID.
            if (not extra_focus or focus & extra_focus or len(combined_focus) > limit
                    or len(combined_context) > 5):
                continue
            for mid, message in extra.items():
                if mid in extra_focus or mid not in messages:
                    messages[mid] = message
            focus, context = combined_focus, combined_context
            merged.append(row['id'])
            if len(focus) == limit:
                break
        if merged:
            payload.update(messages=sorted(messages.values(), key=lambda message: message['time']),
                           context_ids=[mid for mid in messages if mid in context])
            db.execute("UPDATE jobs SET payload=? WHERE id=?", (json.dumps(payload, ensure_ascii=False), job_id))
            db.executemany("UPDATE jobs SET state='skipped_merged',updated_at=?,"
                           "payload=json_set(payload,'$.audit_closure','已并入同会话记忆批次','$.merged_into',?) WHERE id=?",
                           [(now, job_id, mid) for mid in merged])

    def payload(self, jid: str, payload: dict):
        with self.store.transaction() as db:
            self._record_retry_threshold(jid, payload)
            # Checkpoints replace the business payload, never the current worker's claim.
            db.execute("UPDATE jobs SET payload=CASE WHEN state='running' "
                       "THEN json_set(?1,'$.claim_token',json_extract(payload,'$.claim_token')) "
                       "ELSE ?1 END,updated_at=?2 WHERE id=?3",
                       (json.dumps(payload, ensure_ascii=False), time.time(), jid))

    def _record_retry_threshold(self, jid, payload):
        rounds = job_failures(payload)
        if rounds < 3 or payload.get('retry_threshold_logged'):
            return
        payload['retry_threshold_logged'] = True
        self.store.event('job', '任务已累计三轮或更多失败',
                         {'job_id': jid, 'failed_rounds': rounds, 'reason': payload.get('last_failure') or
                                 (payload.get('review_feedback') or {}).get('reason')})

    def finish(self, jid: str, state: str = "succeeded", *, ready_at: float | None = None):
        with self.store.transaction() as db:
            if state == 'succeeded':
                job = self.get(jid)
                if job and job['state'] != 'succeeded':
                    payload = job['payload']
                    failures = payload.get('failure_count', 0)
                    corrections = (payload.get('output_corrections', 0)
                                   + payload.get('memory_review_corrections', 0)
                                   + payload.get('correction_attempts', 0))
                    if job_failures(payload) >= 3:
                        self.store.event('job', '任务经过多轮重试后完成',
                            {'job_id': jid, 'kind': job['kind'], 'failures': failures,
                             'corrections': corrections, 'queue_claims': job['attempts'],
                             'last_failure': payload.get('last_failure') or
                                             (payload.get('review_feedback') or {}).get('reason')})
            db.execute("UPDATE jobs SET state=?,updated_at=?,last_error=NULL,"
                       "next_attempt=COALESCE(?,next_attempt),"
                       "attempts=CASE WHEN ?='pending' THEN 0 ELSE attempts END WHERE id=? AND state!='failed_review'",
                       (state, time.time(), ready_at, state, jid))
        if state == 'pending':
            self._notify()

    def defer(self, jid: str, reason: str, *, now: float, retry_after: float = 0,
              needs_attention: bool = False, review_only: bool = False, count_failure: bool = True,
              stage: str | None = None, shared_wait: bool = False, record_detail: bool = False,
              gateway_wait_lane: str | None = None, correction: bool = False, short_backoff: bool = False):
        with self.store.transaction() as db:
            job = self.get(jid)
            if not job or delivery_terminal(job['state']):
                return
            payload = job['payload']
            if count_failure:
                payload['failure_count'] = payload.get('failure_count', 0) + 1
            if count_failure or record_detail:
                reason = record_failure(payload, stage or payload.get('stage') or job['kind'], reason, now)
            if count_failure:
                self._record_retry_threshold(jid, payload)
            review_only = review_only or (count_failure and job_failures(payload) > MAX_JOB_RETRIES)
            state = 'failed_review' if review_only else 'needs_attention' if needs_attention else 'retry_wait'
            if correction and state == 'retry_wait':
                state = 'pending'
            payload.pop('gateway_wait_lane', None)
            if gateway_wait_lane and state == 'retry_wait':
                payload['gateway_wait_lane'] = gateway_wait_lane
            schedule = [5, 15, 30, 60] if short_backoff else [30, 120, 300, 900]
            delay = (retry_after if shared_wait else
                     max(retry_after, schedule[min(max(job["attempts"] - 1, 0), 3)]))
            if not retry_after:
                delay += random.uniform(0, 3)
            if state == 'pending':
                delay = .5
            db.execute("UPDATE jobs SET state=?,last_error=?,next_attempt=?,updated_at=?,payload=? "
                       f"WHERE id=? AND {NONTERMINAL_SQL}",
                       (state, reason[:500], 0 if review_only else now + delay, now,
                        json.dumps(payload, ensure_ascii=False), jid))
        self._notify()

    def retry(self, jid: str):
        with self.store.transaction() as db:
            job = self.get(jid)
            if not job or job['state'] not in {'needs_attention', 'retry_wait'}:
                return False
            payload = job['payload']
            if job['state'] == 'needs_attention' and (job['last_error'] or '').startswith(
                    '记忆模型输出修正后仍无效：'):
                payload.pop('output_corrected', None)
                payload.pop('output_corrections', None)
            if job['kind'] == 'consolidate' and payload.get('last_rejection'):
                # Re-adopt from the original evidence; never retry the same rejected cached plan.
                payload['review_feedback'] = payload.pop('last_rejection')
                for field in ('result','prepared_candidates','origin_model','reviewed','reviewed_batches','review_policy'):
                    payload.pop(field, None)
            db.execute("UPDATE jobs SET state='pending',attempts=0,next_attempt=0,last_error=NULL,payload=?,updated_at=? WHERE id=?",
                       (json.dumps(payload,ensure_ascii=False),time.time(),jid))
        self._notify()
        return True

    def resume_gateway_lane(self, lane, now):
        with self.store.transaction() as db:
            count = db.execute("UPDATE jobs SET next_attempt=? WHERE state='retry_wait' AND next_attempt>? "
                              "AND json_extract(payload,'$.gateway_wait_lane')=?", (now, now, lane)).rowcount
        if count:
            self._notify()
        return count

    def requeue_model_corrections(self, now):
        output_errors = ('invalid or truncated model response', 'model output reached its token limit')
        with self.store.transaction() as db:
            count = db.execute("""UPDATE jobs SET state='pending',next_attempt=?,updated_at=?
                WHERE state='retry_wait' AND (
                    last_error IN (?,?,?,?)
                    OR (kind='memory' AND last_error LIKE '记忆模型输出待修正：%')
                    OR (kind='scan' AND last_error LIKE '话题判断校验失败：%')
                )""", (now, now, *output_errors, '; '.join(output_errors),
                       '; '.join(reversed(output_errors)))).rowcount
        if count:
            self._notify()
        return count

    def parked_gateway_kinds(self):
        return {row['kind'] for row in self.store.rows("SELECT DISTINCT kind FROM jobs WHERE state='needs_attention' "
                                                       "AND last_error IN (?,?,?,?)", GATEWAY_FAILURES)}

    def recover_gateway_jobs(self, now, *, primary, auxiliary, vision=False):
        kinds = []
        if primary:
            kinds.extend(('scan', 'reply', 'tool', 'initiative'))
        if vision:
            kinds.append('image')
            if auxiliary:
                kinds.append('forward-images')
        if primary and auxiliary:
            kinds.extend(('memory', 'consolidate', 'sticker', 'learning'))
        if not kinds:
            return 0
        marks = ','.join('?' for _ in kinds)
        with self.store.transaction() as db:
            count = db.execute(f"""UPDATE jobs SET state='pending',last_error=NULL,next_attempt=?,updated_at=?,
                payload=json_set(payload,'$.last_failure',last_error)
                WHERE id IN (
                    SELECT id FROM jobs WHERE state='needs_attention' AND kind IN ({marks})
                    AND last_error IN (?,?,?,?)
                    ORDER BY priority,created_at LIMIT 8
                )""", (now, now, *kinds, *GATEWAY_FAILURES)).rowcount
        if count:
            self._notify()
        return count


class Coordinator:
    def __init__(self, store: Store, qq, settings: Settings,
                 *, allowed: Callable[[], bool] | None = None, channels: ChannelRegistry | None = None):
        self.store, self.settings = store, settings
        self.channels = channels if channels is not None else builtin_channels()
        if qq is not None:
            self.qq = qq
        self.queue = JobQueue(store)
        self.archive = MessageArchive(store)
        self.lock = asyncio.Lock()
        self.allowed = allowed or (lambda: True)
        self.send_allowed = self._channel_ready
        self.qq_voice: QQVoice | None = None
        self.draft_fingerprint: Callable[[], str] | None = None
        store.connection.executescript("""
            CREATE TABLE IF NOT EXISTS outgoing(
                job_id TEXT PRIMARY KEY REFERENCES jobs(id), group_id TEXT NOT NULL,
                reply_id TEXT, segments TEXT NOT NULL, started_at REAL NOT NULL,
                status TEXT NOT NULL, qq_message_id TEXT);
            CREATE INDEX IF NOT EXISTS outgoing_group_status_time ON outgoing(group_id,status,started_at);
            CREATE INDEX IF NOT EXISTS outgoing_sent_native ON outgoing(group_id,qq_message_id)
                WHERE status='sent';
            CREATE INDEX IF NOT EXISTS outgoing_status ON outgoing(status);
        """)

    @property
    def qq(self):
        """Legacy adapter injection for existing embedders."""
        return self.channels.instance("qq")

    @qq.setter
    def qq(self, value):
        self.channels.bind("qq", value)

    def _channel_ready(self, key):
        key = key or self.settings.group_id
        if not key or not self.allowed():
            return False
        ref = ConversationRef.from_key(key)
        channel = self.channels.resolve(ref)
        return (channel is not None and getattr(channel, "connected", True)
                and (ref.channel_id != "qq" or self.settings.qq_enabled))

    async def commit(self, operation: Callable, *, background: bool = False):
        async with self.lock:
            if background and not self.allowed():
                raise WorkPaused("后台结果已保存，等待恢复运行后提交")
            token = _committing.set(True)
            try:
                return operation()
            finally:
                _committing.reset(token)

    async def effect(self, operation: Callable):
        """Serialize a channel-owned asynchronous effect with sends and formal commits."""
        async with self.lock:
            if not self.allowed():
                raise WorkPaused("操作等待恢复运行")
            token = _committing.set(True)
            try:
                return await operation()
            finally:
                _committing.reset(token)

    def response_history(self, jid):
        return [{'job_id':row['job_id'],'persona_id':json.loads(row['payload']).get('persona_id'),
                 'segments':json.loads(row['segments'])} for row in self.store.rows(
            "SELECT o.job_id,o.segments,j.payload FROM outgoing o JOIN jobs j ON j.id=o.job_id "
            "WHERE o.status='sent' AND json_extract(j.payload,'$.delivery_parent')=? "
            "ORDER BY o.started_at,j.rowid",(jid,))]

    def discard_ambient_draft(self, jid, payload, *, ready_at=None):
        """Charge both generation and delivery invalidations to the root reply."""
        for key in ('delivery_job_id', 'response_batches', 'response_has_non_text',
                    'segments', 'persona_hash', 'feeling_recalls'):
            payload.pop(key, None)
        payload['ambient_refreshes'] = int(payload.get('ambient_refreshes', 0)) + 1
        exhausted = payload['ambient_refreshes'] >= 3
        with self.store.transaction():
            if exhausted:
                payload['silence_reason'] = '群内连续出现新消息，停止重复重算非定向回复'
                self.store.event('decision', payload['silence_reason'], {'job_id': jid})
            self.queue.payload(jid, payload)
            self.queue.finish(jid, 'skipped_silent' if exhausted else 'pending',
                              ready_at=None if exhausted else ready_at)

    def refresh_ambient(self, job):
        """Under the send lock, discard only unsent drafts overtaken by new chat."""
        root = self.queue.get(job['payload'].get('delivery_parent','')) if job['kind']=='delivery' else job
        if not root or root['kind']!='reply' or not root['payload'].get('ambient_participation'):
            return False
        payload = root['payload']
        if payload.get('ambient_order') == self.archive.incoming_order(
                payload.get('group_id',self.settings.group_id),self.settings.self_id):
            return False
        child = self.queue.get(payload.get('delivery_job_id',''))
        ids = [root['id']] + ([child['id']] if child else [])
        records = [row for jid in ids for row in self.store.rows(
            'SELECT status FROM outgoing WHERE job_id=?',(jid,))]
        if any(row['status'] in {'inflight','uncertain'} for row in records):
            return False  # Reconcile ambiguous sends before replacing any remaining draft.
        with self.store.transaction():
            if child:
                if child['state']!='succeeded':
                    self.queue.finish(child['id'],'skipped_expired')
                payload['delivery_serial'] = payload.get('delivery_serial',0)+1
            self.discard_ambient_draft(root['id'], payload)
        return True

    def _consume_response_child(self, root, child, now, finish_root):
        """Checkpoint a delivered batch, including receipts recovered after a restart."""
        payload = root['payload']
        batches = payload['response_batches']
        if child['state'] == 'succeeded':
            confirmed = batches[0] if batches else child['payload'].get('segments', [])
            payload['response_batches'] = batches[1:]
            for part in confirmed:
                if part['type'] in {'image', 'video'} and (uri := part['data'].get('file')):
                    payload.setdefault('confirmed_attachments', []).append(uri)
        elif child['state'] == 'skipped_uncertain' and not finish_root:
            # Never resend an ambiguous prefix. The tool itself still needs to run.
            payload.update(response_batches=[], response_unconfirmed=True)
        else:
            return False
        payload.pop('delivery_job_id')
        payload['delivery_serial'] = payload.get('delivery_serial', 0) + 1
        pending = bool(payload['response_batches']) or not finish_root
        if not finish_root and not payload['response_batches']:
            payload.update(tool_ack_done=True, tool_ack_unconfirmed=bool(payload.get('response_unconfirmed')))
            payload.pop('response_batches')
            payload.pop('segments', None)
        with self.store.transaction():
            self.queue.payload(root['id'], payload)
            self.queue.finish(root['id'], 'pending' if pending else 'succeeded', ready_at=now+0.5)
        return True

    async def continue_response(self, jid, *, now, finish_root=True):
        """One durable child per opportunity; existing send/reconcile remains the only boundary."""
        async with self.lock:
            root = self.queue.get(jid)
            if not root or delivery_terminal(root['state']):
                return True
            payload = root['payload']
            if 'response_batches' not in payload:
                return False
            child = self.queue.get(payload.get('delivery_job_id',''))
            if child and self._consume_response_child(root, child, now, finish_root):
                return True
            if child and child['state'] == 'failed_review':
                self.queue.defer(jid, child['last_error'] or '分条回复重试耗尽', now=now,
                                 review_only=True, count_failure=False)
                return True
            if child and child['state'].startswith('skipped_'):
                self.queue.finish(jid, child['state'])
                return True
            if self.refresh_ambient(root):
                return True
            if not self.allowed() or not self.send_allowed(payload.get('group_id')):
                self.queue.finish(jid,'pending')
                return True
            record = self.store.rows('SELECT status FROM outgoing WHERE job_id=?',(child['id'],)) if child else []
            ambiguous = bool(record and record[0]['status'] in {'inflight','uncertain'})
            if (not ambiguous and self.draft_fingerprint
                    and payload.get('persona_hash') != self.draft_fingerprint()):
                with self.store.transaction():
                    if child:
                        self.queue.finish(child['id'],'skipped_expired')
                        payload['delivery_serial'] = payload.get('delivery_serial',0) + 1
                    for key in ('delivery_job_id', 'response_batches', 'response_has_non_text',
                                'segments', 'persona_hash'):
                        payload.pop(key,None)
                    self.queue.payload(jid,payload)
                    self.queue.finish(jid,'pending')
                return True
            if not child:
                if not payload['response_batches']:
                    self.queue.finish(jid,'succeeded' if finish_root else 'pending')
                    return True
                fields = ('group_id','reply_id','reply_source_id','source_message_ids','messages',
                          'persona_id','persona_hash','batch_id')
                draft = {key:payload[key] for key in fields if key in payload}
                draft.update(delivery_parent=jid, segments=payload['response_batches'][0],
                             response_has_non_text=_response_has_non_text(payload))
                if origin := payload.get('origin_job_id') or payload.get('delivery_parent'):
                    draft['origin_job_id'] = origin
                with self.store.transaction():
                    cid = self.queue.enqueue('delivery',draft,
                        dedupe_key=f"delivery:{jid}:{payload.get('delivery_serial',0)}",
                        priority=root['priority'],source_time=root['source_time'])
                    if self.queue.get(cid)['state'] == 'pending':
                        self.queue.finish(cid,'held')
                    payload['delivery_job_id'] = cid
                    self.queue.payload(jid,payload)
                child = self.queue.get(cid)
            if child['state']=='retry_wait' and child['next_attempt'] > now:
                self.queue.finish(jid,'retry_wait',ready_at=child['next_attempt'])
                return True
        if not delivery_terminal(child['state']):
            await self.send(child['id'],child['payload']['segments'],now=now)
        async with self.lock:
            child = self.queue.get(child['id'])
            root = self.queue.get(jid)
            payload = root['payload']
            if payload.get('delivery_job_id') != child['id']:
                return True  # The final send check already invalidated this child.
            if self._consume_response_child(root, child, now, finish_root):
                return True
            if child['state'].startswith('skipped_'):
                self.queue.finish(jid,child['state'])
            elif child['state'] == 'failed_review':
                self.queue.defer(jid, child['last_error'] or '分条回复重试耗尽', now=now,
                                 review_only=True, count_failure=False)
            elif child['state']=='needs_attention':
                self.queue.defer(jid,child['last_error'] or '分条回复等待处理',now=now,needs_attention=True)
            else:
                self.queue.finish(jid,'retry_wait' if child['state']=='retry_wait' else 'pending',
                    ready_at=child['next_attempt'] if child['state']=='retry_wait' else now+0.5)
        return True

    async def send(self, jid: str, segments: list[dict], *, now: float | None = None,
                   greeting: bool = False):
        now = now if now is not None else time.time()
        request = await self._send_checked(jid, segments, now, greeting)
        if request is not None:
            # Never wait for a cold model under the commit lock. Recheck the job, recall,
            # destination, persona and current plugin settings before sending anything.
            started = time.monotonic()
            record = await self.qq_voice.record(*request)
            await self._send_checked(jid, segments, now + (time.monotonic() - started), greeting,
                                     prepared=(request, record))

    async def _send_checked(self, jid, segments, now, greeting, *, prepared=None):
        async with self.lock:
            job = self.queue.get(jid)
            if not job or delivery_terminal(job['state']):
                return
            existing = self.store.connection.execute(
                "SELECT * FROM outgoing WHERE job_id=?", (jid,)
            ).fetchone()
            if existing and existing["status"] == "sent":
                self.queue.finish(jid)
                return
            if greeting or job["kind"] == "greeting":
                self.queue.finish(jid, "skipped_expired")
                return
            if not self.settings.runtime_enabled or not self.allowed():
                self.queue.finish(jid, "pending")
                return
            target = job["payload"].get("group_id") or self.settings.group_id
            if not self.settings.allows_conversation(target):
                self.queue.defer(jid, "会话未启用，不能发送", now=now, needs_attention=True)
                return
            if not self.send_allowed(target):
                self.queue.finish(jid, "pending")
                return
            if existing and existing["status"] in {"inflight", "uncertain"}:
                await self._reconcile(existing)
                return
            if self.refresh_ambient(job):
                return
            payload = job["payload"]
            if job['kind']=='delivery':
                parent = self.queue.get(payload.get('delivery_parent',''))
                if (not parent or delivery_terminal(parent['state'])
                        or parent['payload'].get('delivery_job_id') != jid):
                    self.queue.finish(jid,'skipped_expired')
                    return
                if 'response_has_non_text' not in payload:
                    # A delivery already queued before the upgrade may need a retry.
                    payload['response_has_non_text'] = _response_has_non_text(parent['payload'])
            if job['kind'] == 'initiative' and not initiative_valid(self.store,self.store.settings()[0],payload,now,jid):
                self.queue.finish(jid,'skipped_expired')
                return
            if job['kind'] == 'initiative' and not getattr(self,'optional_send_allowed',lambda:True)():
                self.queue.finish(jid,'pending')
                return
            source_ids = payload.get("source_message_ids", [])
            canonical = {self.archive.canonical_id(key) for key in source_ids}
            if canonical and canonical != set(source_ids):
                # A delivery belongs to its immediate owner, which may itself be
                # a tool continuing a partially delivered reply.
                request_ids = {jid, payload.get('delivery_parent'), payload.get('origin_job_id')}
                if job['kind'] == 'delivery':
                    request_ids.update((parent['payload'].get('delivery_parent'),
                                        parent['payload'].get('origin_job_id')))
                request_ids.discard(None)
                answered = set()
                for prior in self.store.rows("SELECT j.id,j.payload FROM outgoing o JOIN jobs j ON j.id=o.job_id "
                                             "WHERE o.group_id=? AND o.status='sent' AND o.job_id<>?",
                                             (target, jid)):
                    prior_payload = json.loads(prior['payload'])
                    if (prior['id'] in request_ids or prior_payload.get('delivery_parent') in request_ids
                            or prior_payload.get('origin_job_id') in request_ids):
                        continue
                    if prior_payload.get('persona_id', self.settings.persona_id) == self.settings.persona_id:
                        answered.update(self.archive.canonical_id(key)
                                        for key in prior_payload.get('source_message_ids', []))
                if canonical <= answered:
                    self.queue.finish(jid, 'skipped_duplicate')
                    self.store.event('skip', '切换接入程序后的同一消息已有回复', {'job_id': jid})
                    return
            reply_id = payload.get("reply_id")
            for key in payload.get("source_message_ids", []):
                row = self.store.connection.execute(
                    "SELECT recalled,message_id FROM messages WHERE id=?", (self.archive.canonical_id(key),)
                ).fetchone()
                is_anchor = key == payload.get("reply_source_id") or (
                    not payload.get("reply_source_id") and row and row["message_id"] == reply_id)
                if row and row["recalled"] and is_anchor:
                    self.queue.finish(jid, "skipped_recalled")
                    self.store.event("skip", "原消息已撤回，无法引用", {"job_id": jid})
                    return
                if row and is_anchor:
                    reply_id = row["message_id"]
            group = target
            if (job["kind"] in {"reply", "tool", "initiative", "delivery"} and self.draft_fingerprint
                    and payload.get("persona_hash") != self.draft_fingerprint()):
                self.queue.finish(jid, "pending")
                self.store.event("draft", "核心设定已更新，待发内容重新生成", {"job_id":jid})
                return
            ref = ConversationRef.from_key(group)
            channel = self.channels.resolve(ref)
            if channel is None:
                self.queue.finish(jid, "pending")
                return
            if (self.channels.supports(ref, "standalone_video") and len(segments) == 1
                    and segments[0].get("type") == "video"):
                reply_id = None
            record = None
            if (self.qq_voice and ref.channel_id == "qq"
                    and job["kind"] in {"reply", "delivery", "tool"}):
                request = self.qq_voice.request(payload, segments)
                if request and prepared is None:
                    return request
                if prepared and request == prepared[0]:
                    record = prepared[1]
            # Keep a verifiable receipt while in flight, then archive the original text.
            receipt = ([{"type": "record", "digest": record_digest(record), "transcript": segments}]
                       if record else segments)
            with self.store.transaction() as db:
                updated = db.execute(
                    "UPDATE jobs SET state='running',attempts=attempts+? WHERE id=? "
                    f"AND {NONTERMINAL_SQL} AND NOT EXISTS "
                    "(SELECT 1 FROM outgoing WHERE job_id=jobs.id AND status='sent')",
                    (1 if job["kind"] == "delivery" else 0, jid))
                if not updated.rowcount:
                    return
                db.execute("INSERT INTO outgoing VALUES(?,?,?,?,?,'inflight',NULL) "
                           "ON CONFLICT(job_id) DO UPDATE SET segments=excluded.segments,"
                           "reply_id=excluded.reply_id,started_at=excluded.started_at,status='inflight'",
                           (jid, group, reply_id, json.dumps(receipt, ensure_ascii=False), now))
            try:
                if record:
                    try:
                        # A OneBot record must stand alone, without even a reply segment.
                        result = await channel.send(group, [record], None)
                    except SendUncertain:
                        raise
                    except ChannelError:
                        with self.store.transaction() as db:
                            db.execute("UPDATE outgoing SET segments=? WHERE job_id=?",
                                       (json.dumps(segments, ensure_ascii=False), jid))
                        result = await channel.send(group, segments, reply_id)
                else:
                    result = await channel.send(group, segments, reply_id)
            except SendUncertain:
                with self.store.transaction() as db:
                    db.execute("UPDATE outgoing SET status='uncertain' WHERE job_id=?", (jid,))
                self.store.event("send_uncertain", "发送结果不明，等待核对", {"job_id": jid})
                return
            except ChannelError as exc:
                with self.store.transaction() as db:
                    db.execute("UPDATE outgoing SET status='failed' WHERE job_id=?", (jid,))
                self.queue.defer(jid, str(exc), now=now)
                return
            self._sent(jid, result, now=now)

    def _sent(self, jid: str, message_id: str, *, now: float | None = None):
        with self.store.transaction() as db:
            updated = db.execute("UPDATE jobs SET state='succeeded',last_error=NULL,updated_at=? "
                                 f"WHERE id=? AND {NONTERMINAL_SQL}", (time.time(), jid))
            if not updated.rowcount:
                return
            db.execute("UPDATE outgoing SET status='sent',qq_message_id=? WHERE job_id=?",
                       (message_id, jid))
            job = self.queue.get(jid)
            payload = job["payload"]
            outgoing = db.execute("SELECT * FROM outgoing WHERE job_id=?", (jid,)).fetchone()
            segments = json.loads(outgoing["segments"]) if outgoing else []
            if len(segments) == 1 and segments[0].get("type") == "record" and "transcript" in segments[0]:
                segments = segments[0]["transcript"]
                db.execute("UPDATE outgoing SET segments=? WHERE job_id=?",
                           (json.dumps(segments, ensure_ascii=False), jid))
            if job["kind"] in {"reply", "tool", "initiative", "delivery"} and payload.get("persona_id") and outgoing:
                text = "\n".join(str(s.get("data", {}).get("text", ""))
                                 for s in segments if s.get("type") == "text").strip()
                if text:
                    sources = payload.get("messages", [])
                    identity = self.settings.bot_identity(outgoing["group_id"])
                    own = {"id":"outgoing:" + jid, "message_id":message_id,
                           "group_id":outgoing["group_id"], "user_id":identity,
                           "self_id":identity, "time":outgoing["started_at"],
                           "display_name":self.settings.persona_name,
                           "nickname":self.settings.persona_name, "text":text, "segments":segments}
                    self.queue.enqueue("memory", {"group_id":outgoing["group_id"],
                        "persona_id":payload["persona_id"], "messages":[*sources, own],
                        "context_ids":[m["id"] for m in sources]},
                        dedupe_key="memory:sent:" + jid, priority=2,
                        source_time=outgoing["started_at"])
        # The receipt has committed. A bookkeeping failure must never trigger another send.
        try:
            self.store.event("reply", "消息发送成功", {"job_id": jid, "qq_message_id": message_id})
        except Exception:
            logging.getLogger(__name__).exception("Failed to log delivery %s", jid)
        if now is not None:
            try:
                self.store.set_state("last_spoke", now)
            except Exception:
                logging.getLogger(__name__).exception("Failed to record last_spoke for %s", jid)

    async def _reconcile(self, outgoing):
        job = self.queue.get(outgoing["job_id"])
        if not job or delivery_terminal(job["state"]):
            return
        if not self.settings.allows_conversation(outgoing["group_id"]):
            self.queue.defer(outgoing["job_id"], "会话未启用，发送核对等待人工确认",
                             now=time.time(), needs_attention=True)
            return
        if not self.send_allowed(outgoing["group_id"]):
            return
        channel = self.channels.resolve(ConversationRef.from_key(outgoing["group_id"]))
        if channel is None:
            return
        if getattr(channel, "receipt_only", False):
            # Local delivery is visible only after the receipt transaction commits.
            self._sent(outgoing["job_id"], uuid.uuid4().hex, now=outgoing["started_at"])
            return
        try:
            records = await channel.history(outgoing["group_id"])
        except ChannelError:
            records = []
        expected = json.loads(outgoing["segments"])
        matches = []
        for row in records:
            sender = str(row.get("user_id") or row.get("sender", {}).get("user_id", ""))
            if (sender != self.settings.bot_identity(outgoing["group_id"])
                    or row.get("time", 0) < outgoing["started_at"] - 5):
                continue
            parts = row.get("message", [])
            if not isinstance(parts, list):
                continue
            reply = next((str(p.get("data", {}).get("id")) for p in parts
                          if p.get("type") == "reply"), None)
            body = [p for p in parts if p.get("type") != "reply"]
            if len(expected) == 1 and expected[0].get("type") == "record" and expected[0].get("digest"):
                if (reply is None and len(body) == 1 and body[0].get("type") == "record"
                        and record_digest(body[0]) == expected[0]["digest"]):
                    matches.append(str(row["message_id"]))
            elif reply == outgoing["reply_id"] and body == expected:
                matches.append(str(row["message_id"]))
        if len(matches) == 1:
            self._sent(outgoing["job_id"], matches[0])
        else:
            with self.store.transaction() as db:
                updated = db.execute("UPDATE jobs SET state='skipped_uncertain',updated_at=? "
                                     f"WHERE id=? AND {NONTERMINAL_SQL}",
                                     (time.time(), outgoing["job_id"]))
                if not updated.rowcount:
                    return
                db.execute("UPDATE outgoing SET status='unconfirmed' WHERE job_id=?",
                           (outgoing["job_id"],))
            self.store.event("skip", "无法可靠确认发送结果，按约定跳过", {"job_id": outgoing["job_id"]})

    def reset_running(self):
        """Only call after all old workers have stopped, never on a live reconnect."""
        with self.store.transaction() as db:
            db.execute("UPDATE jobs SET state='pending' WHERE state='running' AND id NOT IN "
                       "(SELECT job_id FROM outgoing WHERE status IN ('inflight','uncertain'))")

    def resume_qq_sends(self, *, now):
        with self.store.transaction() as db:
            db.execute("""WITH unsent AS (
                SELECT j.id FROM jobs j JOIN outgoing o ON o.job_id=j.id
                WHERE j.state='retry_wait' AND j.last_error='QQ connection unavailable' AND o.status='failed'
            )
            UPDATE jobs SET next_attempt=?
            WHERE state='retry_wait' AND next_attempt>? AND (
                id IN (SELECT id FROM unsent)
                OR json_extract(payload,'$.delivery_job_id') IN (SELECT id FROM unsent)
            )""", (now, now))
            # sqlite3 reports rowcount=-1 for statements starting with WITH.
            return db.execute("SELECT changes()").fetchone()[0]

    async def recover(self, *, reset_running: bool = True):
        async with self.lock:
            for row in self.store.connection.execute(
                "SELECT * FROM outgoing WHERE status IN ('inflight','uncertain')"
            ).fetchall():
                if not self.allowed():
                    break
                await self._reconcile(row)
            if reset_running:
                self.reset_running()
