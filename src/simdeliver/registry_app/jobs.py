"""
模块名称：src/simdeliver/registry_app/jobs.py

功能概述：
    - 提供全栈 Web 工作台与 CLI 共用的任务状态中心 `JobManager`
    - 支持在后台线程池异步执行耗时的 3D 后道生产（`run`）与批量良率管线（`batch-run`），
      按线程隔离捕获实时日志流、阶段进度百分比，并将历史记录持久化至运行时 JSON 以便 CLI 与前端双向同步查看

对外接口清单 (Public Interfaces)：
    - Class `JobRecord`: 单次异步/CLI 任务的进度、日志与结果契约模型
    - Class `JobManager`: 线程安全的后台任务调度与状态持久化管理器
    - Func  `record_cli_job_event(...) -> JobRecord`: 记录由终端 CLI 触发的任务完成事件

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from simdeliver.config import get_settings
from simdeliver.models.common import StrictModel

__all__ = [
    "JobManager",
    "JobRecord",
    "record_cli_job_event",
]

logger = logging.getLogger(__name__)

MAX_PERSISTED_JOBS = 60
MAX_JOB_LOG_LINES = 250


class JobRecord(StrictModel):
    """Web 异步作业或 CLI 同步作业的统一追踪记录模型。"""

    job_id: str
    job_type: str
    source: Literal["web", "cli"] = "web"
    title: str
    cli_equiv: str = ""
    status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED"]
    progress_pct: int = Field(default=0, ge=0, le=100)
    current_stage: str = "排队等待中"
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    elapsed_s: float = 0.0
    logs: list[str] = Field(default_factory=list)
    result: dict[str, Any] | None = None
    error: str | None = None


class _ThreadScopedLogHandler(logging.Handler):
    """仅捕获当前后台工作线程日志并实时推送至对应任务缓冲区的 Handler。"""

    def __init__(self, target_ident: int, sink: Callable[[str], None]) -> None:
        super().__init__(level=logging.INFO)
        self._target_ident = target_ident
        self._sink = sink
        self.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        if record.thread != self._target_ident:
            return
        try:
            self._sink(self.format(record))
        except Exception:
            pass


class JobManager:
    """管理 Web 后台异步作业队列并与磁盘历史记录双向同步。"""

    def __init__(self, history_path: Path | None = None, max_workers: int = 2) -> None:
        default_dir = get_settings().runtime_dir
        default_dir.mkdir(parents=True, exist_ok=True)
        self._history_path = history_path or (default_dir / "jobs_history.json")
        self._lock = threading.Lock()
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="simdeliver-job")
        self._active_jobs: dict[str, JobRecord] = {}

    def submit(
        self,
        job_type: str,
        title: str,
        cli_equiv: str,
        runner: Callable[[Callable[[str, int], None], Callable[[str], None]], dict[str, Any]],
    ) -> JobRecord:
        """提交一个后台异步任务，立即返回 `QUEUED` 状态的 `JobRecord`。"""
        now_iso = datetime.now(timezone.utc).isoformat()
        job_id = f"job_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        rec = JobRecord(
            job_id=job_id,
            job_type=job_type,
            source="web",
            title=title,
            cli_equiv=cli_equiv,
            status="QUEUED",
            progress_pct=2,
            current_stage="任务已入队，等待执行器调度",
            created_at=now_iso,
            logs=[f"[{now_iso[11:19]}] 任务已创建: {title}"],
        )
        with self._lock:
            self._active_jobs[job_id] = rec
            self._persist_locked(rec)

        self._pool.submit(self._execute_worker, job_id, runner)
        return rec

    def list_jobs(self, limit: int = 30) -> list[JobRecord]:
        """合并内存活跃任务与磁盘历史任务（含 CLI 写入的记录），按创建时间倒序返回。"""
        with self._lock:
            disk_records = _load_history_file(self._history_path)
            merged: dict[str, JobRecord] = {r.job_id: r for r in disk_records}
            for jid, active in self._active_jobs.items():
                merged[jid] = active
            ordered = sorted(merged.values(), key=lambda r: r.created_at, reverse=True)
            return ordered[: max(1, limit)]

    def get_job(self, job_id: str) -> JobRecord | None:
        """按 `job_id` 查询单个任务的最新进度与日志。"""
        with self._lock:
            if job_id in self._active_jobs:
                return self._active_jobs[job_id]
            for item in _load_history_file(self._history_path):
                if item.job_id == job_id:
                    return item
        return None

    def _execute_worker(
        self,
        job_id: str,
        runner: Callable[[Callable[[str, int], None], Callable[[str], None]], dict[str, Any]],
    ) -> None:
        t0 = time.monotonic()
        started_iso = datetime.now(timezone.utc).isoformat()
        self._mutate(
            job_id,
            status="RUNNING",
            started_at=started_iso,
            progress_pct=5,
            current_stage="正在初始化执行上下文",
        )

        def _on_progress(stage: str, pct: int) -> None:
            clamped = max(0, min(100, int(pct)))
            self._append_log(job_id, f"▶ [{clamped}%] {stage}")
            self._mutate(
                job_id,
                progress_pct=clamped,
                current_stage=stage,
                elapsed_s=round(time.monotonic() - t0, 2),
            )

        def _on_log(line: str) -> None:
            self._append_log(job_id, line)

        root_logger = logging.getLogger("simdeliver")
        handler = _ThreadScopedLogHandler(threading.get_ident(), _on_log)
        root_logger.addHandler(handler)
        try:
            result_payload = runner(_on_progress, _on_log)
            elapsed = round(time.monotonic() - t0, 2)
            self._append_log(job_id, f"✓ 任务执行完成（耗时 {elapsed}s）")
            self._mutate(
                job_id,
                status="SUCCEEDED",
                progress_pct=100,
                current_stage="已完成",
                finished_at=datetime.now(timezone.utc).isoformat(),
                elapsed_s=elapsed,
                result=result_payload,
            )
        except Exception as exc:
            elapsed = round(time.monotonic() - t0, 2)
            logger.exception("后台任务 %s 执行失败: %s", job_id, exc)
            self._append_log(job_id, f"✗ 任务失败: {exc}")
            self._mutate(
                job_id,
                status="FAILED",
                current_stage="执行异常中断",
                finished_at=datetime.now(timezone.utc).isoformat(),
                elapsed_s=elapsed,
                error=str(exc),
            )
        finally:
            root_logger.removeHandler(handler)
            with self._lock:
                done_rec = self._active_jobs.pop(job_id, None)
                if done_rec is not None:
                    self._persist_locked(done_rec)

    def _append_log(self, job_id: str, line: str) -> None:
        with self._lock:
            rec = self._active_jobs.get(job_id)
            if rec is None:
                return
            logs = list(rec.logs)
            logs.append(line)
            if len(logs) > MAX_JOB_LOG_LINES:
                logs = logs[-MAX_JOB_LOG_LINES:]
            self._active_jobs[job_id] = rec.model_copy(update={"logs": logs})

    def _mutate(self, job_id: str, **updates: Any) -> None:
        with self._lock:
            rec = self._active_jobs.get(job_id)
            if rec is None:
                return
            updated = rec.model_copy(update=updates)
            self._active_jobs[job_id] = updated
            self._persist_locked(updated)

    def _persist_locked(self, record: JobRecord) -> None:
        existing = [r for r in _load_history_file(self._history_path) if r.job_id != record.job_id]
        existing.insert(0, record)
        trimmed = existing[:MAX_PERSISTED_JOBS]
        _write_history_file(self._history_path, trimmed)


def record_cli_job_event(
    job_type: str,
    title: str,
    cli_equiv: str,
    succeeded: bool,
    elapsed_s: float = 0.0,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> JobRecord:
    """供终端 CLI 命令写入执行记录，使前端工作台可统一检视 CLI 与 Web 的全部生产轨迹。"""
    now_iso = datetime.now(timezone.utc).isoformat()
    rec = JobRecord(
        job_id=f"cli_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}",
        job_type=job_type,
        source="cli",
        title=title,
        cli_equiv=cli_equiv,
        status="SUCCEEDED" if succeeded else "FAILED",
        progress_pct=100 if succeeded else 0,
        current_stage="CLI 执行完成" if succeeded else "CLI 执行失败",
        created_at=now_iso,
        started_at=now_iso,
        finished_at=now_iso,
        elapsed_s=round(max(0.0, elapsed_s), 2),
        logs=[f"[CLI] {cli_equiv}"],
        result=result,
        error=error,
    )
    runtime_dir = get_settings().runtime_dir
    runtime_dir.mkdir(parents=True, exist_ok=True)
    history_path = runtime_dir / "jobs_history.json"
    existing = _load_history_file(history_path)
    existing.insert(0, rec)
    _write_history_file(history_path, existing[:MAX_PERSISTED_JOBS])
    return rec


def _load_history_file(path: Path) -> list[JobRecord]:
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        return [JobRecord.model_validate(item) for item in raw]
    except Exception:
        return []


def _write_history_file(path: Path, records: list[JobRecord]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    payload = [r.model_dump(mode="json") for r in records]
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
