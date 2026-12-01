"""
模块名称：src/simdeliver/daemon.py

功能概述：
    - 管理 SimDeliver 全栈 Web 管理工作台的后台常驻守护进程（启动、停止、健康探活、日志读取与自动保活）
    - 支持 CLI 命令无感自动拉起后台 Web 服务，并提供 macOS `launchd` 开机自启配置生成能力，
      实现“打开浏览器输入网址即用，Web 操作与 CLI 命令共享同一数据仓实时协同”

对外接口清单 (Public Interfaces)：
    - Class `WorkbenchStatus`: Web 守护进程运行状态与健康快照模型
    - Func  `get_workbench_status(host: str | None = None, port: int | None = None) -> WorkbenchStatus`: 查询前端服务运行状态
    - Func  `start_workbench_daemon(host: str | None = None, port: int | None = None, wait_timeout_s: float = 10.0) -> WorkbenchStatus`: 幂等启动后台前端服务
    - Func  `stop_workbench_daemon(host: str | None = None, port: int | None = None) -> WorkbenchStatus`: 优雅停止后台前端服务
    - Func  `ensure_workbench_running() -> WorkbenchStatus | None`: 在非测试环境下自动确保后台前端已在线
    - Func  `read_workbench_logs(tail_lines: int = 80) -> str`: 读取后台前端服务最近日志
    - Func  `render_macos_launchd_plist(host: str | None = None, port: int | None = None) -> str`: 生成 macOS LaunchAgent 配置内容
    - Func  `install_macos_launch_agent(host: str | None = None, port: int | None = None) -> Path`: 安装并加载 macOS 登录自启服务
    - Func  `uninstall_macos_launch_agent() -> bool`: 卸载 macOS 登录自启服务

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用；命令行可通过 `simdeliver up / status / down / logs / service` 操作。
"""

from __future__ import annotations

import json
import logging
import os
import plistlib
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from simdeliver.config import get_settings
from simdeliver.models.common import StrictModel

__all__ = [
    "WorkbenchStatus",
    "ensure_workbench_running",
    "get_workbench_status",
    "install_macos_launch_agent",
    "read_workbench_logs",
    "render_macos_launchd_plist",
    "start_workbench_daemon",
    "stop_workbench_daemon",
    "uninstall_macos_launch_agent",
]

logger = logging.getLogger(__name__)

HEALTH_TIMEOUT_S = 0.45
STARTUP_POLL_INTERVAL_S = 0.2
STOP_WAIT_TIMEOUT_S = 5.0
LAUNCHD_LABEL = "com.simdeliver.workbench"


class WorkbenchStatus(StrictModel):
    """后台 Web 工作台运行状态与健康探活结果。"""

    running: bool
    url: str
    host: str
    port: int
    pid: int | None = None
    started_at: str | None = None
    log_path: str
    health: dict[str, Any] | None = None


def get_workbench_status(host: str | None = None, port: int | None = None) -> WorkbenchStatus:
    """探测指定地址上的 SimDeliver Web 工作台健康状态并合并本地 PID 元数据。"""
    settings = get_settings()
    target_host = host or settings.web_host
    target_port = port or settings.web_port
    probe_host = "127.0.0.1" if target_host in {"0.0.0.0", "::"} else target_host
    url = f"http://{probe_host}:{target_port}"
    log_path = _get_log_path()
    meta = _read_pid_meta()

    health = _probe_health(url)
    pid = meta.get("pid") if isinstance(meta.get("pid"), int) else None
    if pid is not None and not _is_pid_alive(pid):
        pid = None

    return WorkbenchStatus(
        running=health is not None,
        url=url,
        host=target_host,
        port=target_port,
        pid=pid,
        started_at=meta.get("started_at") if health is not None else None,
        log_path=str(log_path),
        health=health,
    )


def start_workbench_daemon(
    host: str | None = None,
    port: int | None = None,
    wait_timeout_s: float = 10.0,
) -> WorkbenchStatus:
    """以独立会话后台守护方式幂等启动 FastAPI Web 工作台。

    Args:
        host: 监听地址（默认读取 `SIMDELIVER_WEB_HOST` 或 `127.0.0.1`）。
        port: 监听端口（默认读取 `SIMDELIVER_WEB_PORT` 或 `8000`）。
        wait_timeout_s: 等待 `/api/health` 就绪的最大超时时间，单位秒 (s)。

    Returns:
        WorkbenchStatus: 就绪后的服务状态快照。

    Raises:
        RuntimeError: 在超时时间内后台进程退出或健康检查未通过。
    """
    current = get_workbench_status(host=host, port=port)
    if current.running:
        return current

    settings = get_settings()
    target_host = current.host
    target_port = current.port
    runtime_dir = settings.runtime_dir
    runtime_dir.mkdir(parents=True, exist_ok=True)
    log_path = _get_log_path()

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "simdeliver.registry_app.app:create_app",
        "--factory",
        "--host",
        target_host,
        "--port",
        str(target_port),
    ]
    env = os.environ.copy()
    src_dir = str((settings.project_root / "src").resolve())
    existing_py = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{existing_py}" if existing_py else src_dir

    # 使用 start_new_session=True 脱离当前终端控制组，使 CLI 命令结束后 Web 前端仍持续常驻后台
    with log_path.open("ab") as log_fh:
        proc = subprocess.Popen(
            cmd,
            cwd=str(settings.project_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    started_at = datetime.now(timezone.utc).isoformat()
    _write_pid_meta(
        {
            "pid": proc.pid,
            "host": target_host,
            "port": target_port,
            "started_at": started_at,
            "python": sys.executable,
        }
    )

    deadline = time.monotonic() + wait_timeout_s
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            tail = read_workbench_logs(tail_lines=30)
            raise RuntimeError(f"Web 工作台后台进程异常退出 (code={proc.returncode}):\n{tail}")
        status = get_workbench_status(host=target_host, port=target_port)
        if status.running:
            return status
        time.sleep(STARTUP_POLL_INTERVAL_S)

    raise RuntimeError(
        f"等待 Web 工作台就绪超时 ({wait_timeout_s}s)，请检查日志: {log_path}"
    )


def stop_workbench_daemon(host: str | None = None, port: int | None = None) -> WorkbenchStatus:
    """优雅终止由 SimDeliver 托管的后台 Web 工作台进程。"""
    meta = _read_pid_meta()
    pid = meta.get("pid") if isinstance(meta.get("pid"), int) else None
    if pid is not None and _is_pid_alive(pid) and _is_simdeliver_process(pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + STOP_WAIT_TIMEOUT_S
        while time.monotonic() < deadline and _is_pid_alive(pid):
            time.sleep(0.1)
        if _is_pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    _clear_pid_meta()
    return get_workbench_status(host=host, port=port)


def ensure_workbench_running() -> WorkbenchStatus | None:
    """在常规 CLI 执行期间自动保活 Web 前端（单元测试与显式禁用时跳过）。"""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    settings = get_settings()
    if not settings.auto_web:
        return None
    status = get_workbench_status()
    if status.running:
        return status
    try:
        started = start_workbench_daemon(wait_timeout_s=6.0)
        logger.info("已自动拉起后台 Web 工作台: %s (PID=%s)", started.url, started.pid)
        return started
    except Exception as exc:
        logger.warning("自动拉起后台 Web 工作台未成功（不影响当前 CLI 执行）: %s", exc)
        return None


def read_workbench_logs(tail_lines: int = 80) -> str:
    """读取后台 Web 工作台日志末尾若干行。"""
    log_path = _get_log_path()
    if not log_path.is_file():
        return "(暂无后台日志文件)"
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max(1, tail_lines) :])


def render_macos_launchd_plist(host: str | None = None, port: int | None = None) -> str:
    """生成 macOS `launchd` 用户级开机自启 plist XML 字符串。"""
    settings = get_settings()
    target_host = host or settings.web_host
    target_port = port or settings.web_port
    log_path = _get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [
            sys.executable,
            "-m",
            "uvicorn",
            "simdeliver.registry_app.app:create_app",
            "--factory",
            "--host",
            target_host,
            "--port",
            str(target_port),
        ],
        "WorkingDirectory": str(settings.project_root.resolve()),
        "EnvironmentVariables": {
            "PYTHONPATH": str((settings.project_root / "src").resolve()),
            "BLENDER_BIN": settings.blender_bin,
        },
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    return plistlib.dumps(payload).decode("utf-8")


def install_macos_launch_agent(host: str | None = None, port: int | None = None) -> Path:
    """写入 `~/Library/LaunchAgents/com.simdeliver.workbench.plist` 并通过 `launchctl` 启用。"""
    plist_dir = Path.home() / "Library" / "LaunchAgents"
    plist_dir.mkdir(parents=True, exist_ok=True)
    plist_path = plist_dir / f"{LAUNCHD_LABEL}.plist"

    stop_workbench_daemon(host=host, port=port)
    plist_path.write_text(render_macos_launchd_plist(host=host, port=port), encoding="utf-8")
    subprocess.run(["launchctl", "unload", str(plist_path)], check=False, capture_output=True)
    subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=True, capture_output=True)
    return plist_path


def uninstall_macos_launch_agent() -> bool:
    """卸载 macOS `launchd` 自启动配置。"""
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    if not plist_path.is_file():
        return False
    subprocess.run(["launchctl", "unload", "-w", str(plist_path)], check=False, capture_output=True)
    plist_path.unlink(missing_ok=True)
    return True


def _get_meta_path() -> Path:
    return get_settings().runtime_dir / "workbench.json"


def _get_log_path() -> Path:
    runtime_dir = get_settings().runtime_dir
    runtime_dir.mkdir(parents=True, exist_ok=True)
    return runtime_dir / "workbench.log"


def _read_pid_meta() -> dict[str, Any]:
    meta_path = _get_meta_path()
    if not meta_path.is_file():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_pid_meta(payload: dict[str, Any]) -> None:
    meta_path = _get_meta_path()
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def _clear_pid_meta() -> None:
    _get_meta_path().unlink(missing_ok=True)


def _probe_health(base_url: str) -> dict[str, Any] | None:
    req = urllib.request.Request(f"{base_url}/api/health", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=HEALTH_TIMEOUT_S) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data.get("status") == "ok":
                return data
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    return None


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _is_simdeliver_process(pid: int) -> bool:
    """校验目标 PID 命令行确实属于 uvicorn/simdeliver，防止 PID 复用误杀无关进程。"""
    try:
        res = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            check=False,
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        cmdline = res.stdout.strip().lower()
        return "uvicorn" in cmdline or "simdeliver" in cmdline
    except Exception:
        return False
