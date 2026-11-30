from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

SwitchStatus = Literal['planned', 'running', 'interrupted', 'completed']
TicketState = Literal['pending', 'recomputed', 'unaffected']
ReceiptMode = Literal['online', 'recomputed']


@dataclass(frozen=True, slots=True)
class Correction:
    """一笔成交更正：同一标识的更高修订号事件。"""
    lot_id: str
    revision: int
    published_at: datetime
    effective_from: datetime
    withdrawn: bool = False

    def as_dict(self):
        return {'lot_id': self.lot_id, 'revision': self.revision,
                'published_at': self.published_at.isoformat(),
                'effective_from': self.effective_from.isoformat(),
                'withdrawn': self.withdrawn}

    @classmethod
    def from_dict(cls, data):
        return cls(data['lot_id'], data['revision'],
                   datetime.fromisoformat(data['published_at']),
                   datetime.fromisoformat(data['effective_from']),
                   data.get('withdrawn', False))


@dataclass(frozen=True, slots=True)
class RoundReport:
    """一轮全量重算的处理范围与笔数守恒。"""
    round_no: int
    recomputed: tuple[str, ...]
    unaffected: tuple[str, ...]
    deferred: tuple[str, ...]

    def as_dict(self):
        return {'round_no': self.round_no, 'recomputed': list(self.recomputed),
                'unaffected': list(self.unaffected), 'deferred': list(self.deferred)}

    @classmethod
    def from_dict(cls, data):
        return cls(data['round_no'], tuple(data['recomputed']),
                   tuple(data['unaffected']), tuple(data['deferred']))


@dataclass(frozen=True, slots=True)
class SwitchJob:
    job_id: str
    status: SwitchStatus
    opened_at: datetime
    base_stamp: str
    target_stamp: str
    affected_lot_ids: tuple[str, ...]
    gate_failed_ids: tuple[str, ...]
    rounds: tuple[RoundReport, ...] = field(default=())
    pending_ticket_ids: tuple[str, ...] = field(default=())
    completed_at: datetime | None = None

    def as_dict(self):
        return {'job_id': self.job_id, 'status': self.status,
                'opened_at': self.opened_at.isoformat(),
                'base_stamp': self.base_stamp, 'target_stamp': self.target_stamp,
                'affected_lot_ids': list(self.affected_lot_ids),
                'gate_failed_ids': list(self.gate_failed_ids),
                'rounds': [report.as_dict() for report in self.rounds],
                'pending_ticket_ids': list(self.pending_ticket_ids),
                'completed_at': self.completed_at.isoformat() if self.completed_at else None}

    @classmethod
    def from_dict(cls, data):
        return cls(data['job_id'], data['status'],
                   datetime.fromisoformat(data['opened_at']),
                   data['base_stamp'], data['target_stamp'],
                   tuple(data['affected_lot_ids']), tuple(data['gate_failed_ids']),
                   tuple(RoundReport.from_dict(item) for item in data.get('rounds', [])),
                   tuple(data.get('pending_ticket_ids', [])),
                   datetime.fromisoformat(data['completed_at']) if data.get('completed_at') else None)


@dataclass(frozen=True, slots=True)
class ReceiptRecord:
    """回执登记：已发回执按原快照不可变留存。"""
    ticket_id: str
    sheet_id: str
    snapshot_stamp: str
    issued_at: datetime
    mode: ReceiptMode
    request: dict[str, Any]
    payload: dict[str, Any]
    withdrawn_lot_ids: tuple[str, ...] = field(default=())

    def as_dict(self):
        return {'ticket_id': self.ticket_id, 'sheet_id': self.sheet_id,
                'snapshot_stamp': self.snapshot_stamp,
                'issued_at': self.issued_at.isoformat(), 'mode': self.mode,
                'request': self.request, 'payload': self.payload,
                'withdrawn_lot_ids': list(self.withdrawn_lot_ids)}

    @classmethod
    def from_dict(cls, data):
        return cls(data['ticket_id'], data['sheet_id'], data['snapshot_stamp'],
                   datetime.fromisoformat(data['issued_at']), data['mode'],
                   data['request'], data['payload'],
                   tuple(data.get('withdrawn_lot_ids', [])))
