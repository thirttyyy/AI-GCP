"""后台任务：模型调用往往要几十秒，接口先返回任务编号，前端轮询进度。

原型是单进程（SQLite），任务表放在内存里；进程重启后进行中的任务会丢失，界面会提示重试。
JOBS_INLINE=true 时同步执行（测试用）。
"""
from __future__ import annotations

import logging
import secrets
import threading
from dataclasses import asdict, dataclass, field
from typing import Callable

from app.timeutil import iso_cn, now_utc

log = logging.getLogger(__name__)
_lock = threading.Lock()
_jobs: dict[str, "Job"] = {}
MAX_KEEP = 200


@dataclass
class Job:
    id: str
    kind: str
    user_id: str
    steps: list[dict]                          # [{key, label, status: waiting|running|done|failed}]
    status: str = "running"                    # running | done | failed
    result: dict = field(default_factory=dict)
    error: str = ""
    created: str = field(default_factory=lambda: iso_cn(now_utc()))

    def progress(self, key: str, status: str) -> None:
        with _lock:
            for st in self.steps:
                if st["key"] == key:
                    st["status"] = status

    def label(self, key: str, label: str) -> None:
        with _lock:
            for st in self.steps:
                if st["key"] == key:
                    st["label"] = label

    def as_dict(self) -> dict:
        with _lock:
            return asdict(self)


def start(kind: str, user_id: str, steps: list[tuple[str, str]], fn: Callable[[Job], dict],
          *, inline: bool = False) -> Job:
    job = Job(id=secrets.token_hex(6), kind=kind, user_id=user_id,
              steps=[{"key": k, "label": label, "status": "waiting"} for k, label in steps])
    with _lock:
        _jobs[job.id] = job
        if len(_jobs) > MAX_KEEP:
            for old in list(_jobs)[: len(_jobs) - MAX_KEEP]:
                _jobs.pop(old, None)

    def run() -> None:
        try:
            result = fn(job)
            with _lock:
                job.result, job.status = result or {}, "done"
        except Exception as exc:  # noqa: BLE001  (shown to the user as a failed job, details in the log)
            if isinstance(exc, JobError):          # expected outcome (e.g. guards rejected the draft): one line
                log.warning("job %s (%s) ended without a result: %s", job.id, kind, exc)
            else:
                log.exception("job %s (%s) failed", job.id, kind)
            with _lock:
                job.status = "failed"
                job.error = exc.user_message if isinstance(exc, JobError) else (
                    f"任务未完成，请查看服务端日志。任务编号 {job.id}"
                )
                for st in job.steps:
                    if st["status"] == "running":
                        st["status"] = "failed"

    if inline:
        run()
    else:
        threading.Thread(target=run, daemon=True, name=f"job-{kind}").start()
    return job


def running() -> int:
    """正在运行的任务数（重置演示数据前检查）。"""
    with _lock:
        return sum(1 for j in _jobs.values() if j.status == "running")


def get(job_id: str) -> Job | None:
    with _lock:
        return _jobs.get(job_id)


class JobError(Exception):
    """带给用户看的中文说明的任务失败。"""

    def __init__(self, user_message: str):
        super().__init__(user_message)
        self.user_message = user_message
