"""成交更正与换版的边界测试。

覆盖：
- 更正以高修订号事件进入台账，换版期间未受影响单据照常出回执；
- 每轮全量重算有笔数上限，排队分批，可中断/恢复；
- 过渡期回执的得分与排序等于该单时点的全量重算；
- 未通过准入的成交仍影响文本召回（IDF/关键词通路排序）；
- 撤回生效后受理的新单不得捞回该笔成交，已发回执原样可查；
- 进程重启后作业与回执可从日志恢复。
"""
from copy import deepcopy
from datetime import datetime, timezone

import pytest

from tealots.flow import run_search
from tealots.settings import case_records, source_records
from tealots.revision_switch.journal import RevisionJournal
from tealots.revision_switch.service import RevisionService, build_correction_event

HORIZON = '2026-11-29T15:00:00+08:00'
LATER = '2026-11-29T16:00:00+08:00'


@pytest.fixture()
def workspace(tmp_path):
    journal = RevisionJournal(tmp_path)
    service = RevisionService(source_records(), journal, batch_limit=2)
    return tmp_path, service


def _requests():
    return [deepcopy(entry['request']) for entry in case_records()]


def _index(service):
    return {service.queue_key(request): request for request in _requests()}


# ---- 更正事件建模 -------------------------------------------------------

def test_correction_is_higher_revision_event(workspace):
    _, service = workspace
    correction = service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    assert correction.revision == 2 and correction.withdrawn is False
    event = service._correction_events[-1]
    assert event['id'] == 'L-31' and event['revision'] == 2 and event['status'] == 'live'
    # 更正发布前不可见，发布后按生效区间取高修订号
    before = service.current_snapshot('2026-11-29T13:59:00+08:00')
    after = service.current_snapshot(HORIZON)
    assert next(r for r in before.rows if r.key == 'L-31').revision == 1
    assert next(r for r in after.rows if r.key == 'L-31').revision == 2
    assert next(r for r in after.rows if r.key == 'L-31').facts['hammer'] == 9999


def test_correction_revision_must_be_greater(workspace):
    _, service = workspace
    with pytest.raises(ValueError, match='修订号'):
        build_correction_event(source_records(), 'L-31', revision=1)


def test_unknown_lot_cannot_be_corrected(workspace):
    _, service = workspace
    with pytest.raises(KeyError):
        service.register_correction('NO-SUCH-LOT')


# ---- 换版、笔数上限与中断恢复 -------------------------------------------

def test_round_limit_defers_and_unaffected_still_gets_receipt(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    requests = _requests()
    job = service.open_switch(requests, as_of=HORIZON)
    assert job.affected_lot_ids == ('L-31',)
    assert job.status == 'running' and len(job.pending_ticket_ids) == 3

    by_id = _index(service)
    job, first, _ = service.run_round(job.job_id, by_id, now=LATER)
    # 笔数上限 2：第三单顺延，作业进入中断态
    assert len(first.recomputed) + len(first.unaffected) == 2
    assert len(first.deferred) == 1
    assert job.status == 'interrupted' and job.pending_ticket_ids == first.deferred

    # 顺延单与受影响成交无关，重算时标 unaffected，但回执照常发出
    job = service.resume(job.job_id)
    assert job.status == 'running'
    job, second, issued_second = service.run_round(job.job_id, by_id, now=LATER)
    assert second.unaffected == first.deferred and second.deferred == ()
    # 未受影响单据同样拿到回执
    assert set(issued_second) == set(second.unaffected)
    job = service.complete(job.job_id)
    assert job.status == 'completed' and job.completed_at is not None
    assert len(service.list_receipts()) == 3
    modes = {record['mode'] for record in service.list_receipts()}
    assert modes == {'recomputed'}


def test_cannot_complete_with_pending_tickets(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 10},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    job = service.open_switch(_requests(), as_of=HORIZON)
    service.run_round(job.job_id, _index(service), now=LATER)
    with pytest.raises(ValueError, match='未完成重算'):
        service.complete(job.job_id)


def test_interrupted_round_is_resumable_and_receipts_unchanged(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    job = service.open_switch(_requests(), as_of=HORIZON)
    by_id = _index(service)
    job, first, issued = service.run_round(job.job_id, by_id, now=LATER)
    sent_first = {record.ticket_id: record.payload for record in issued.values()}
    service.interrupt(job.job_id)
    job = service.resume(job.job_id)
    job, _, _ = service.run_round(job.job_id, by_id, now=LATER)
    service.complete(job.job_id)
    for ticket, payload in sent_first.items():
        assert service.journal.receipt_for_ticket(ticket).payload == payload


# ---- 过渡期回执 == 时点全量重算 -----------------------------------------

def test_transition_receipt_matches_point_in_time_full_recompute(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    job = service.open_switch(_requests(), as_of=HORIZON)
    service.run_round(job.job_id, _index(service), limit=10, now=LATER)
    service.complete(job.job_id)
    for record in service.list_receipts():
        full = service.full_recompute(record['request'])
        assert record['payload'] == full
        # 回执 stamp 等于该单 as_of 时点的权威快照（而非换版作业时点）
        assert record['payload']['audit']['snapshot_stamp'] == \
            service.current_snapshot(record['request']['as_of']).stamp


def test_receipts_remain_available_after_switch(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    job = service.open_switch(_requests(), as_of=HORIZON)
    service.run_round(job.job_id, _index(service), limit=10, now=LATER)
    service.complete(job.job_id)
    for record in service.list_receipts():
        assert service.fetch_receipt(record['sheet_id']) == record['payload']


# ---- 未过准入的成交仍影响文本召回 ---------------------------------------

def test_gate_failed_lot_still_shapes_text_recall(workspace):
    _, service = workspace
    # 把 L-15（关联买方，必被准入拦截）的文本改成查询强相关词，
    # 业务事实保持不变，故它仍过不了准入。
    base = next(r for r in source_records() if r['id'] == 'L-15')
    service.register_correction(
        'L-15', facts=deepcopy(base['facts']),
        index_text='西湖 龙井 明前 烘炒 西湖 龙井 明前 烘炒',
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    # 单据时点晚于更正发布，更正进入时点视图
    primary = deepcopy(case_records()[0]['request'])
    primary['as_of'] = HORIZON
    requests = [primary]
    job = service.open_switch(requests, as_of=HORIZON)
    # L-15 在受影响集合，且在 primary 单上被准入拦截
    assert 'L-15' in job.affected_lot_ids
    assert 'L-15' in job.gate_failed_ids

    # 对比：没有这条更正时，同一单据的召回与排序
    baseline = run_search(primary, source_records()).receipt()
    record = service.issue_receipt(primary, acceptance_at=LATER)
    # L-15 仍被准入拦截，不进 results
    assert all(row['id'] != 'L-15' for row in record.payload['results'])
    assert any(row['id'] == 'L-15' for row in record.payload['rejections'])
    # 但其文本进入了词频统计：其它候选的关键词原始分（IDF）相对基线发生变化。
    # 融合 relevance 基于相对排名（RRF 尺度不变，见 TRAP-50），故这里核对原始文本分。
    from tealots.valuation_request.service import parse as _parse
    from tealots.terroir_similarity.service import retrieve as _retrieve
    from tealots.hammer_register.service import snapshot as _snapshot
    query = _parse(primary)
    old_recall = _retrieve(query, _snapshot(source_records(), query.as_of))
    new_recall = _retrieve(query, service._snapshot(query.as_of))
    old_text = {h.key: h.raw_scores['text'] for h in old_recall.results if 'text' in h.raw_scores}
    new_text = {h.key: h.raw_scores['text'] for h in new_recall.results if 'text' in h.raw_scores}
    assert any(new_text[key] != old_text.get(key) for key in new_text)
    # L-15 自身在两版召回里都存在（未被快照剔除），只是准入被拦
    assert any(h.key == 'L-15' for h in new_recall.results)
    # 全量重算与在线受理回执完全一致（过渡期一致性）
    assert record.payload == service.full_recompute(primary)


# ---- 撤回护栏 -----------------------------------------------------------

def test_withdrawal_blocks_new_ticket_but_keeps_old_receipt(workspace):
    _, service = workspace
    primary = deepcopy(case_records()[0]['request'])
    # 换版前先出一版回执（L-31 在列）
    earlier = service.issue_receipt(primary, acceptance_at='2026-11-29T10:00:00+08:00')
    assert any(row['id'] == 'L-31' for row in earlier.payload['results'])
    old_sheet = earlier.sheet_id
    old_payload = deepcopy(earlier.payload)

    # 撤回 L-31，撤回 12:00 生效
    service.register_correction(
        'L-31', withdrawn=True,
        published_at='2026-11-29T11:30:00+08:00',
        effective_from='2026-11-29T12:00:00+08:00')

    # 撤回生效后受理的新单：即使 as_of 回溯到更早，也不得捞回 L-31
    later_request = deepcopy(primary)
    later = service.issue_receipt(later_request,
                                  acceptance_at='2026-11-29T12:30:00+08:00')
    assert all(row['id'] != 'L-31' for row in later.payload['results'])
    assert all(row['id'] != 'L-31' for row in later.payload['rejections'])
    assert 'L-31' in later.withdrawn_lot_ids
    assert any(issue.key == 'L-31' and issue.reason == '成交更正已撤回'
               for issue in service.view_at(primary['as_of'],
                                             acceptance_at='2026-11-29T12:30:00+08:00').isolated)

    # 撤回生效前受理的单据不受护栏影响
    pre = service.issue_receipt(deepcopy(primary),
                                acceptance_at='2026-11-29T11:59:00+08:00')
    assert any(row['id'] == 'L-31' for row in pre.payload['results'])

    # 已发回执仍按原样可查
    assert service.fetch_receipt(old_sheet) == old_payload


def test_retired_correction_does_not_reactivate_old_revision(workspace):
    _, service = workspace
    service.register_correction(
        'L-31', withdrawn=True,
        published_at='2026-11-29T11:30:00+08:00',
        effective_from='2026-11-29T12:00:00+08:00')
    view = service.view_at(HORIZON, acceptance_at=LATER)
    assert all(row.key != 'L-31' for row in view.rows)


# ---- 持久化与恢复 -------------------------------------------------------

def test_state_survives_process_restart(workspace):
    directory, service = workspace
    service.register_correction(
        'L-31', facts={**next(r for r in source_records() if r['id'] == 'L-31')['facts'],
                       'hammer': 9999},
        published_at='2026-11-29T14:00:00+08:00',
        effective_from='2026-11-20T08:00:00+08:00')
    job = service.open_switch(_requests(), as_of=HORIZON)
    job, _, _ = service.run_round(job.job_id, _index(service), now=LATER)
    service.interrupt(job.job_id)
    pending_after_round = job.pending_ticket_ids
    issued_before = {r['sheet_id']: r['payload'] for r in service.list_receipts()}

    # 模拟进程重启：重新构建服务，从日志恢复
    restarted = RevisionService(source_records(), RevisionJournal(directory), batch_limit=2)
    recovered = restarted.journal.get_job(job.job_id)
    assert recovered.status == 'interrupted'
    assert recovered.pending_ticket_ids == pending_after_round
    assert len(restarted._correction_events) == 1
    for sheet_id, payload in issued_before.items():
        assert restarted.fetch_receipt(sheet_id) == payload

    # 恢复后继续跑完换版
    restarted.resume(job.job_id)
    restarted.run_round(job.job_id, _index(restarted), now=LATER)
    finished = restarted.complete(job.job_id)
    assert finished.status == 'completed' and len(restarted.list_receipts()) == 3
    # 恢复后 pending 已清空
    assert restarted.journal.get_job(job.job_id).pending_ticket_ids == ()


def test_withdrawal_replays_after_restart(workspace):
    directory, service = workspace
    service.register_correction(
        'L-31', withdrawn=True,
        published_at='2026-11-29T11:30:00+08:00',
        effective_from='2026-11-29T12:00:00+08:00')
    restarted = RevisionService(source_records(), RevisionJournal(directory))
    view = restarted.view_at(HORIZON, acceptance_at=LATER)
    assert all(row.key != 'L-31' for row in view.rows)


def test_same_ticket_reuses_immutable_receipt(workspace):
    _, service = workspace
    primary = deepcopy(case_records()[0]['request'])
    first = service.issue_receipt(primary, acceptance_at=LATER)
    second = service.issue_receipt(deepcopy(primary), acceptance_at=LATER)
    assert first is second
    assert len(service.list_receipts()) == 1
