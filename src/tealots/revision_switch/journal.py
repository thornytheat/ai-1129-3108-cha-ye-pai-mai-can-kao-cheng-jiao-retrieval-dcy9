import json
import os
import tempfile
from datetime import datetime
from pathlib import Path

from .contracts import ReceiptRecord, SwitchJob

JOURNAL_NAME = 'revision_journal.json'


class RevisionJournal:
    """换版作业与回执的落盘日志；崩溃后可从磁盘完整恢复。"""

    def __init__(self, directory):
        self.path = Path(directory) / JOURNAL_NAME
        self.jobs = {}
        self.receipts = {}
        self.ticket_index = {}
        self.correction_events = []
        self._load()

    def _load(self):
        if not self.path.exists():
            return
        raw = json.loads(self.path.read_text(encoding='utf-8'))
        self.jobs = {item['job_id']: SwitchJob.from_dict(item) for item in raw.get('jobs', [])}
        self.receipts = {item['sheet_id']: ReceiptRecord.from_dict(item)
                         for item in raw.get('receipts', [])}
        self.ticket_index = {record.ticket_id: sheet_id
                             for sheet_id, record in self.receipts.items()}
        self.correction_events = list(raw.get('correction_events', []))

    def _flush(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {'jobs': [job.as_dict() for job in self.jobs.values()],
                   'receipts': [record.as_dict() for record in self.receipts.values()],
                   'correction_events': self.correction_events}
        descriptor, temporary = tempfile.mkstemp(prefix='.journal-', suffix='.tmp',
                                                 dir=self.path.parent)
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                json.dump(payload, handle, ensure_ascii=False, allow_nan=False,
                          default=self._json_default)
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def save_job(self, job):
        self.jobs[job.job_id] = job
        self._flush()

    def get_job(self, job_id):
        return self.jobs.get(job_id)

    def latest_job(self):
        if not self.jobs:
            return None
        return max(self.jobs.values(), key=lambda job: job.opened_at)

    def save_receipt(self, record):
        if record.sheet_id in self.receipts:
            existing = self.receipts[record.sheet_id]
            if existing.payload != record.payload:
                raise ValueError('同一回执编号不得覆盖为不同内容')
            return existing
        self.receipts[record.sheet_id] = record
        self.ticket_index[record.ticket_id] = record.sheet_id
        self._flush()
        return record

    def get_receipt(self, sheet_id):
        return self.receipts.get(sheet_id)

    def receipt_for_ticket(self, ticket_id):
        sheet_id = self.ticket_index.get(ticket_id)
        return None if sheet_id is None else self.receipts[sheet_id]

    def save_correction_event(self, event, correction):
        self.correction_events.append({'event': event, 'correction': correction.as_dict()})
        self._flush()

    @staticmethod
    def _json_default(value):
        if isinstance(value, datetime):
            return value.isoformat()
        raise TypeError(f'无法序列化类型 {type(value)!r}')

    def reset(self):
        self.jobs.clear()
        self.receipts.clear()
        self.ticket_index.clear()
        self.correction_events.clear()
        if self.path.exists():
            self.path.unlink()
