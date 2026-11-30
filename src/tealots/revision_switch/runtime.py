from ..settings import WORKBENCH, source_records
from .journal import RevisionJournal
from .service import DEFAULT_BATCH_LIMIT, RevisionService

_SERVICE = None


def get_revision_service(batch_limit=DEFAULT_BATCH_LIMIT):
    """进程内单例：换版作业与回执持久化在 workbench，重启可恢复。"""
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = RevisionService(source_records(),
                                   RevisionJournal(WORKBENCH / 'revision_switch'),
                                   batch_limit=batch_limit)
    return _SERVICE


def reset_revision_service():
    """仅供测试与运维清空：重置内存单例（磁盘日志需另行清理）。"""
    global _SERVICE
    if _SERVICE is not None:
        _SERVICE.journal.reset()
    _SERVICE = None
