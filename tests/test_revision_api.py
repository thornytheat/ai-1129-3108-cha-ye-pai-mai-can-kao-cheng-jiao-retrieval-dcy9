"""成交更正与换版的 HTTP 接口测试。"""
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from tealots.api import app
from tealots.revision_switch.runtime import get_revision_service, reset_revision_service
from tealots.settings import case_records, source_records

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_service():
    reset_revision_service()
    yield
    reset_revision_service()


def _requests():
    return [deepcopy(entry['request']) for entry in case_records()]


def _queue_index():
    service = get_revision_service()
    return {service.queue_key(request): request for request in _requests()}


def _correct_l31():
    base = next(r for r in source_records() if r['id'] == 'L-31')
    response = client.post('/api/v1/revision_switch/corrections', json={
        'lot_id': 'L-31', 'facts': {**base['facts'], 'hammer': 9999},
        'published_at': '2026-11-29T14:00:00+08:00',
        'effective_from': '2026-11-20T08:00:00+08:00'})
    assert response.status_code == 200
    return response


def test_correction_unknown_lot_returns_404():
    response = client.post('/api/v1/revision_switch/corrections',
                           json={'lot_id': 'NO-SUCH'})
    assert response.status_code == 404


def test_full_switch_lifecycle_over_http():
    _correct_l31()
    job = client.post('/api/v1/revision_switch/jobs',
                      json={'requests': _requests(),
                            'as_of': '2026-11-29T15:00:00+08:00'}).json()
    assert job['affected_lot_ids'] == ['L-31']
    job_id = job['job_id']

    first = client.post(f'/api/v1/revision_switch/jobs/{job_id}/rounds',
                        json={'requests_by_id': _queue_index(), 'limit': 2,
                              'now': '2026-11-29T16:00:00+08:00'}).json()
    assert first['job']['status'] == 'interrupted'
    assert len(first['round']['deferred']) == 1

    client.post(f'/api/v1/revision_switch/jobs/{job_id}/resume')
    second = client.post(f'/api/v1/revision_switch/jobs/{job_id}/rounds',
                         json={'requests_by_id': _queue_index(),
                               'now': '2026-11-29T16:05:00+08:00'}).json()
    assert second['round']['deferred'] == []
    completed = client.post(f'/api/v1/revision_switch/jobs/{job_id}/complete').json()
    assert completed['status'] == 'completed'
    assert len(client.get('/api/v1/revision_switch/receipts').json()) == 3


def test_unknown_job_and_receipt_return_404():
    assert client.get('/api/v1/revision_switch/jobs/missing').status_code == 404
    assert client.get('/api/v1/revision_switch/receipts/missing').status_code == 404


def test_receipt_immutable_and_fetchable():
    primary = deepcopy(case_records()[0]['request'])
    first = client.post('/api/v1/revision_switch/receipts',
                        json={'request': primary,
                              'acceptance_at': '2026-11-29T10:00:00+08:00'}).json()
    second = client.post('/api/v1/revision_switch/receipts',
                         json={'request': deepcopy(primary),
                               'acceptance_at': '2026-11-29T10:00:00+08:00'}).json()
    assert first['sheet_id'] == second['sheet_id']
    fetched = client.get(f"/api/v1/revision_switch/receipts/{first['sheet_id']}").json()
    assert fetched == first['payload']


def test_withdrawal_blocks_new_ticket_over_http():
    primary = deepcopy(case_records()[0]['request'])
    client.post('/api/v1/revision_switch/receipts',
                json={'request': primary,
                      'acceptance_at': '2026-11-29T10:00:00+08:00'})
    client.post('/api/v1/revision_switch/corrections', json={
        'lot_id': 'L-31', 'withdrawn': True,
        'published_at': '2026-11-29T11:30:00+08:00',
        'effective_from': '2026-11-29T12:00:00+08:00'})
    later = client.post('/api/v1/revision_switch/receipts',
                        json={'request': deepcopy(primary),
                              'acceptance_at': '2026-11-29T12:30:00+08:00'}).json()
    assert all(row['id'] != 'L-31' for row in later['payload']['results'])
    assert 'L-31' in later['withdrawn_lot_ids']
    # 撤回前已发回执仍可查
    old = client.get('/api/v1/revision_switch/receipts').json()
    assert len(old) == 2


def test_invalid_request_body_is_422():
    bad = {'text': '', 'as_of': 'not-a-time', 'criteria': {}}
    response = client.post('/api/v1/revision_switch/receipts',
                           json={'request': bad})
    assert response.status_code == 422
    assert response.json()['code'] == 'REQUEST_INVALID'
