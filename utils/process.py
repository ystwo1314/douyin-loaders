"""统一的外部进程封装。

所有外部命令都必须从这里启动，避免打包后的窗口程序弹出控制台黑窗：
Windows 统一带 ``CREATE_NO_WINDOW``，其他平台统一使用独立会话。
同时提供进程树回收与取消令牌，保证取消或退出应用时不留下孤儿进程。
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
from typing import Any, Callable, Dict, List, Optional

from utils.logger import setup_logger

logger = setup_logger("Process")

IS_WINDOWS = os.name == "nt"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def windowless_kwargs(**options: Any) -> Dict[str, Any]:
    """补充无窗口启动参数，同时保留调用方原有的标准流与环境设置。"""
    kwargs = dict(options)
    if IS_WINDOWS:
        if _CREATE_NO_WINDOW:
            kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | _CREATE_NO_WINDOW
    else:
        # 独立会话便于取消时按进程组回收，也避免子进程继承终端控制信号。
        kwargs["start_new_session"] = True
    return kwargs


async def spawn(*args: Any, **options: Any) -> "asyncio.subprocess.Process":
    """异步启动外部命令；这是生产代码唯一的 ``create_subprocess_exec`` 入口。"""
    return await asyncio.create_subprocess_exec(*args, **windowless_kwargs(**options))


def popen(args: Any, **options: Any) -> "subprocess.Popen":
    """同步启动但不等待外部命令。"""
    return subprocess.Popen(args, **windowless_kwargs(**options))


def run(args: Any, **options: Any) -> "subprocess.CompletedProcess":
    """同步运行并等待外部命令。"""
    return subprocess.run(args, **windowless_kwargs(**options))


def check_output(args: Any, **options: Any) -> Any:
    """同步运行并返回标准输出。"""
    return subprocess.check_output(args, **windowless_kwargs(**options))


async def kill_process_tree(proc: Any) -> None:
    """终止进程及其子进程并回收句柄；重复调用或进程已退出时直接返回。"""
    if proc is None:
        return
    # 测试替身可能使用任意伪 PID，绝不能对其执行真实 taskkill/killpg。
    real_process = isinstance(proc, asyncio.subprocess.Process)
    if real_process and proc.returncode is not None:
        return

    if IS_WINDOWS and real_process:
        try:
            killer = await spawn(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(proc.pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await killer.wait()
        except Exception as exc:  # noqa: BLE001 — taskkill 不可用时继续兜底 kill
            logger.warning("taskkill pid=%s failed: %r", proc.pid, exc)
    elif not IS_WINDOWS and real_process:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        except Exception as exc:  # noqa: BLE001 — 非进程组启动时退回单进程 kill
            logger.warning("kill process group pid=%s failed: %r", proc.pid, exc)

    try:
        proc.kill()
    except ProcessLookupError:
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("kill pid=%s failed: %r", proc.pid, exc)

    try:
        await asyncio.wait_for(proc.wait(), timeout=10)
    except Exception:  # noqa: BLE001 — 已退出或回收超时都不能阻塞取消
        pass


class ProcessCanceled(Exception):
    """外部进程所属任务已被用户取消。"""


class CancelRejected(Exception):
    """任务已结束，不能再次取消。"""


class CancelToken:
    """任务取消令牌：取消时立即终止当前挂接的全部外部进程树。"""

    def __init__(
        self,
        error_factory: Optional[Callable[[str], Exception]] = None,
        message: str = "任务已取消",
    ) -> None:
        self.message = message
        self._error_factory = error_factory
        self._event = asyncio.Event()
        self._procs: List[Any] = []

    @property
    def canceled(self) -> bool:
        return self._event.is_set()

    def raise_if_canceled(self) -> None:
        if not self.canceled:
            return
        if self._error_factory is not None:
            raise self._error_factory(self.message)
        raise ProcessCanceled(self.message)

    def attach(self, proc: Any) -> None:
        self._procs.append(proc)
        if self.canceled:
            asyncio.ensure_future(kill_process_tree(proc))

    def detach(self, proc: Any) -> None:
        try:
            self._procs.remove(proc)
        except ValueError:
            pass

    async def cancel(self) -> None:
        self._event.set()
        for proc in list(self._procs):
            await kill_process_tree(proc)
        self._procs.clear()


__all__ = [
    "CancelRejected",
    "CancelToken",
    "IS_WINDOWS",
    "ProcessCanceled",
    "check_output",
    "kill_process_tree",
    "popen",
    "run",
    "spawn",
    "windowless_kwargs",
]
