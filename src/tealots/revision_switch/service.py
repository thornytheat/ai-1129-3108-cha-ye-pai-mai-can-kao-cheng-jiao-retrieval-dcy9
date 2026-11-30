import hashlib
from dataclasses import replace
from datetime import datetime, timezone

from ..flow import SearchPipeline
from ..hammer_register.contracts import Isolation
from ..hammer_register.mapping import canonical, utc
from ..hammer_register.service import snapshot, reconcile_snapshots
from ..terroir_similarity.service import retrieve
from ..comparable_gate.service import assess
from ..weighted_estimate.service import select
from ..valuation_request.service import parse
from .contracts import Correction, ReceiptRecord, RoundReport, SwitchJob
from .journal import RevisionJournal

DEFAULT_BATCH_LIMIT = 50
UTC = timezone.utc


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('业务时间必须带时区')
    return value.astimezone(UTC)


def build_correction_event(base_events, lot_id, facts=None, *, withdrawn=False,
                           revision=None, published_at=None, effective_from=None,
                           title=None, index_text=None, group=None):
    """以同一标识的更高修订号构造更正/撤回台账事件。"""
    lineage = [event for event in base_events if event.get('id') == lot_id]
    if not lineage:
        raise KeyError(f'台账不存在成交标识 {lot_id}')
    latest = max(lineage, key=lambda event: (event['revision'], event['published_at']))
    now = datetime.now(UTC)
    published = _utc(published_at) if published_at else now
    effective = _utc(effective_from) if effective_from else published
    next_revision = revision if revision is not None else latest['revision'] + 1
    if next_revision <= latest['revision']:
        raise ValueError('更正修订号必须高于既有最高修订号')
    event = dict(latest)
    event.update({'revision': next_revision,
                  'published_at': published.isoformat(),
                  'effective_from': effective.isoformat(),
                  'effective_to': None,
                  'status': 'retired' if withdrawn else 'live'})
    if title is not None:
        event['title'] = title
    if index_text is not None:
        event['index_text'] = index_text
    if group is not None:
        event['group'] = group
    if facts is not None:
        event['facts'] = dict(facts)
    if withdrawn:
        event.pop('future_fixture', None)
    return event, Correction(lot_id, next_revision, published, effective, withdrawn)


class RevisionService:
    """成交更正、换版重算与回执登记的应用服务。"""

    def __init__(self, base_events, journal: RevisionJournal,
                 batch_limit=DEFAULT_BATCH_LIMIT):
        if not isinstance(batch_limit, int) or not 1 <= batch_limit <= 5000:
            raise ValueError('每轮重算笔数上限需在 1 到 5000 之间')
        self.base_events = list(base_events)
        self.journal = journal
        self.batch_limit = batch_limit
        self.corrections = []
        self._correction_events = []
        self._replay_corrections()

    def _replay_corrections(self):
        """进程重启后从日志重建更正台账与撤回护栏。"""
        for entry in self.journal.correction_events:
            self._correction_events.append(dict(entry['event']))
            self.corrections.append(Correction.from_dict(entry['correction']))

    @staticmethod
    def _normalize_event(event):
        """统一把事件时间字段转为带时区 datetime。

        台账原始记录与日志重放记录都可能是 ISO 字符串，而 materialize 会
        缓存解析后的 datetime，混类型比较会抛错，故入口处一次性规范化。
        """
        normalized = dict(event)
        for field_name in ('published_at', 'effective_from', 'effective_to'):
            value = normalized.get(field_name)
            if isinstance(value, str):
                normalized[field_name] = utc(value)
        return normalized

    # ---- 台账视图 ------------------------------------------------------

    def _all_events(self):
        return [self._normalize_event(event)
                for event in (*self.base_events, *self._correction_events)]

    def _withdrawn_at(self, when):
        moment = _utc(when)
        return {item.lot_id for item in self.corrections
                if item.withdrawn and _utc(item.effective_from) <= moment}

    def _snapshot(self, as_of):
        return snapshot(self._all_events(), _utc(as_of))

    def view_at(self, as_of, *, acceptance_at=None):
        """构建查询时点视图；撤回生效后受理的新单不得捞回该笔成交。

        `as_of` 决定快照版本；`acceptance_at`（受理时点）决定撤回护栏，
        因此即使新单回溯更早的 `as_of`，已撤回成交也不会被捞回。
        """
        view = self._snapshot(as_of)
        acceptance = _utc(acceptance_at) if acceptance_at else datetime.now(UTC)
        visible = {row.key for row in view.rows}
        barred = self._withdrawn_at(acceptance) & visible
        if not barred:
            return view
        rows = tuple(row for row in view.rows if row.key not in barred)
        isolated = (*view.isolated,
                    *(Isolation(lot_id, '成交更正已撤回') for lot_id in sorted(barred)))
        return replace(view, rows=rows, isolated=isolated,
                       stamp=self._stamp_for(rows))

    @staticmethod
    def _stamp_for(rows):
        table = [(line.key, line.revision, line.title, line.group,
                  line.index_text, line.facts) for line in rows]
        return hashlib.sha256(canonical(table).encode('utf-8')).hexdigest()

    # ---- 更正登记 ------------------------------------------------------

    def register_correction(self, lot_id, facts=None, **kwargs):
        event, correction = build_correction_event(self._all_events(), lot_id,
                                                   facts, **kwargs)
        self._correction_events.append(event)
        self.corrections = [item for item in self.corrections
                            if not (item.lot_id == lot_id
                                    and item.withdrawn == correction.withdrawn)]
        self.corrections.append(correction)
        self.journal.save_correction_event(event, correction)
        return correction

    def current_snapshot(self, as_of):
        return self._snapshot(as_of)

    # ---- 换版作业 ------------------------------------------------------

    def open_switch(self, ticket_requests, *, as_of=None, opened_at=None):
        opened = _utc(opened_at) if opened_at else datetime.now(UTC)
        horizon = _utc(as_of) if as_of else opened
        before = snapshot([self._normalize_event(event) for event in self.base_events], horizon)
        after = self._snapshot(horizon)
        diff = reconcile_snapshots(before, after)
        affected = tuple(diff['added'] + diff['removed'] + diff['updated'])
        gate_failed = self._gate_failed_ids(after, affected, ticket_requests)
        job_id = 'switch-' + after.stamp[:12]
        if self.journal.get_job(job_id) is not None:
            raise ValueError(f'换版作业 {job_id} 已存在，重复开启被拒绝')
        pending = tuple(self.queue_key(item) for item in ticket_requests)
        if len(set(pending)) != len(pending):
            raise ValueError('换版重算队列中存在重复审价单')
        job = SwitchJob(job_id, 'running', opened, before.stamp, after.stamp,
                        affected, gate_failed, (), pending)
        self.journal.save_job(job)
        return job

    def _gate_failed_ids(self, view, affected, ticket_requests):
        """受影响但在某在册单据上未通过准入的成交标识。

        准入按单据条件逐单裁决：标识不进该单 `results`，但仍留在快照内，
        其文本字段继续参与 IDF 与关键词通路排序，故会改变文本召回与排序。
        真正的拦截证据由各单回执的 `rejections` 保留。
        """
        affected_set = set(affected)
        blocked = set()
        for request in ticket_requests:
            pipeline = self._pipeline_on_view(request, view)
            blocked.update(decision.key for decision in pipeline.eligibility.rejected
                           if decision.key in affected_set)
        return tuple(sorted(blocked))

    def register_ticket(self, job_id, request):
        job = self._require_job(job_id)
        if job.status == 'completed':
            raise ValueError('换版已完成，新单走在线受理而非重算队列')
        ticket = self.queue_key(request)
        if ticket in job.pending_ticket_ids:
            return job
        job = replace(job, status='running',
                      pending_ticket_ids=(*job.pending_ticket_ids, ticket))
        self.journal.save_job(job)
        return job

    def run_round(self, job_id, requests_by_id, *, limit=None, now=None):
        job = self._require_job(job_id)
        if job.status not in ('running', 'interrupted'):
            raise ValueError(f'作业 {job_id} 状态 {job.status} 不可执行重算')
        cap = self.batch_limit if limit is None else limit
        if not isinstance(cap, int) or cap <= 0:
            raise ValueError('每轮笔数上限须为正整数')
        issued = _utc(now) if now else datetime.now(UTC)
        queued = list(job.pending_ticket_ids)
        batch, deferred = queued[:cap], queued[cap:]
        affected = set(job.affected_lot_ids)
        recomputed, unaffected = [], []
        issued_records = {}
        for ticket in batch:
            request = requests_by_id[ticket]
            record = self._issue(request, issued, mode='recomputed',
                                 withdrawn=self._withdrawn_at(issued))
            issued_records[ticket] = record
            touches = bool(affected & self._lot_ids_in_receipt(record.payload))
            (recomputed if touches else unaffected).append(ticket)
        report = RoundReport(len(job.rounds) + 1, tuple(recomputed),
                             tuple(unaffected), tuple(deferred))
        status = 'interrupted' if deferred else 'running'
        job = replace(job, status=status, rounds=(*job.rounds, report),
                      pending_ticket_ids=tuple(deferred))
        self.journal.save_job(job)
        return job, report, issued_records

    def interrupt(self, job_id):
        job = self._require_job(job_id)
        if job.status not in ('running', 'interrupted'):
            raise ValueError(f'作业 {job_id} 状态 {job.status} 不可中断')
        job = replace(job, status='interrupted')
        self.journal.save_job(job)
        return job

    def resume(self, job_id):
        job = self._require_job(job_id)
        if job.status != 'interrupted':
            raise ValueError('仅中断中的作业可恢复')
        job = replace(job, status='running')
        self.journal.save_job(job)
        return job

    def complete(self, job_id, *, now=None):
        job = self._require_job(job_id)
        if job.pending_ticket_ids:
            raise ValueError('仍有审价单未完成重算，不能结束换版')
        finished = _utc(now) if now else datetime.now(UTC)
        job = replace(job, status='completed', completed_at=finished)
        self.journal.save_job(job)
        return job

    # ---- 在线受理与回执查询 --------------------------------------------

    def full_recompute(self, request):
        """在该单 as_of 时点的权威视图上跑完整流水线（全量重算基准）。"""
        view = self._snapshot(parse(request).as_of)
        return self._pipeline_on_view(request, view).receipt()

    def issue_receipt(self, request, *, acceptance_at=None):
        """受理新单：完整流水线出回执，撤回护栏在视图层生效。"""
        issued = _utc(acceptance_at) if acceptance_at else datetime.now(UTC)
        return self._issue(request, issued, mode='online',
                           withdrawn=self._withdrawn_at(issued))

    def _issue(self, request, issued, *, mode, withdrawn):
        identity = self.ticket_id(request, issued)
        existing = self.journal.receipt_for_ticket(identity)
        if existing is not None:
            return existing
        view = self.view_at(parse(request).as_of, acceptance_at=issued)
        pipeline = self._pipeline_on_view(request, view)
        payload = pipeline.receipt()
        record = ReceiptRecord(identity,
                               payload['audit']['valuation_sheet_id'],
                               view.stamp, issued, mode, request, payload,
                               tuple(sorted(withdrawn)))
        return self.journal.save_receipt(record)

    def _pipeline_on_view(self, request, view):
        query = parse(request)
        candidates = retrieve(query, view)
        decisions = assess(query, view, candidates)
        return SearchPipeline(query, view, candidates, decisions,
                              select(query, decisions))

    def fetch_receipt(self, sheet_id):
        record = self.journal.get_receipt(sheet_id)
        return None if record is None else record.payload

    def list_receipts(self):
        return [record.as_dict() for record in self.journal.receipts.values()]

    # ---- 辅助 ----------------------------------------------------------

    def _require_job(self, job_id):
        job = self.journal.get_job(job_id)
        if job is None:
            raise KeyError(f'换版作业不存在 {job_id}')
        return job

    @staticmethod
    def ticket_id(request, accepted_at=None):
        """回执票据身份：纳入受理时点，撤回前后受理的同一单据为不同票据。"""
        query = parse(request)
        moment = '' if accepted_at is None else '|' + _utc(accepted_at).isoformat()
        return RevisionService.queue_key(request) + moment

    @staticmethod
    def queue_key(request):
        """换版重算队列的稳定键，只取决于单据内容，与受理时点无关。"""
        query = parse(request)
        return 'ticket|' + query.as_of.isoformat() + '|' + query.text + '|' + \
            str(sorted(query.comparable_profile.items())) + '|' + str(query.top_k)

    @staticmethod
    def _lot_ids_in_receipt(payload):
        ids = {row['id'] for row in payload['results']}
        ids.update(row['id'] for row in payload['alternatives'])
        ids.update(row['id'] for row in payload['rejections'])
        return ids
