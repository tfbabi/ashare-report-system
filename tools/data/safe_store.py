#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""safe_store —— 原子写＋防覆盖＋写锁＋安全读（运维甲，2026-11-08 建）。

背景：2026-11-05 竞价快照被测试脚本误覆盖、竞价额永久丢失；且常有两条
工作线并行往同一数据目录写文件。本模块把四件保护做成全舰队共用工具：

1. atomic_write(path, data)
   先写同目录临时文件（文件名带 pid＋随机后缀，多进程同写一个目标也不撞
   临时名），flush＋fsync 后 os.replace 原子改名，再 fsync 目录。
   写一半崩溃/断电：目标文件要么是旧版完好、要么是新版完好，绝不留半成品；
   失败时临时文件自动清理。

2. write_once(path, data)
   给竞价快照这类「不可再生」数据用：文件已存在直接抛 AlreadyExistsError
   拒绝写入。实现用临时文件＋os.link 硬链接落盘——link 本身是原子的且目标
   已存在时报 EEXIST，所以检查与落盘之间没有竞态窗口。

3. asset_lock(name, timeout=30)
   基于 flock 的上下文管理器：同一资产同时只许一个进程写。锁文件放在
   ~/workspace/market-data/.locks/<name>.lock。timeout 秒内抢不到抛
   LockTimeoutError；timeout=None 表示一直等。不同进程、不同线程（各自
   open）之间都互斥。

4. read_json_safe(path)
   读 JSON：文件不存在抛 FileNotFoundError（带路径），内容损坏抛
   CorruptDataError（带路径＋行列定位），绝不静默返空/返默认值掩盖损坏。
   missing_ok=True 时不存在返回 default（仅限「不存在」，损坏照样抛）。

附带 JSON 便捷封装：atomic_write_json / write_once_json。

用法：
    import sys, os
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from safe_store import atomic_write_json, write_once, asset_lock

    with asset_lock("picks_day"):
        atomic_write_json(path, payload, ensure_ascii=False, indent=1)
"""
import contextlib
import fcntl
import json
import os
import time
import uuid

LOCK_DIR = os.path.expanduser("~/workspace/market-data/.locks")
DEFAULT_LOCK_TIMEOUT = 30.0


class SafeStoreError(Exception):
    """safe_store 基础异常。"""


class AlreadyExistsError(SafeStoreError, FileExistsError):
    """write_once 目标已存在，拒绝覆盖。"""


class LockTimeoutError(SafeStoreError, TimeoutError):
    """asset_lock 等待超时。"""


class CorruptDataError(SafeStoreError, ValueError):
    """read_json_safe 读到损坏的 JSON。"""


# ---------------- 内部工具 ----------------

def _to_bytes(data, encoding):
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    if isinstance(data, str):
        return data.encode(encoding)
    raise TypeError(f"data 须为 str/bytes，got {type(data).__name__}")


def _fsync_dir(dirpath):
    """fsync 目录本身，保证改名/建链在断电后也落盘（失败不抛，尽力而为）。"""
    try:
        fd = os.open(dirpath or ".", os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _stage_tmp(path, data, encoding):
    """把数据写进与目标同目录的临时文件并 fsync，返回临时文件路径。"""
    dirpath = os.path.dirname(os.path.abspath(path))
    os.makedirs(dirpath, exist_ok=True)
    base = os.path.basename(path)
    tmp = os.path.join(
        dirpath, f".{base}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    with open(tmp, "wb") as f:
        f.write(_to_bytes(data, encoding))
        f.flush()
        os.fsync(f.fileno())
    return tmp


# ---------------- 1. 原子写 ----------------

def atomic_write(path, data, encoding="utf-8"):
    """原子地把 data（str/bytes）写到 path：临时文件→fsync→os.replace→fsync 目录。

    任意时刻崩溃，path 要么是旧内容、要么是新内容，不会出现半截文件。
    返回 path。
    """
    path = os.fspath(path)
    tmp = _stage_tmp(path, data, encoding)
    try:
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    _fsync_dir(os.path.dirname(os.path.abspath(path)))
    return path


def atomic_write_json(path, obj, encoding="utf-8", **json_kwargs):
    """atomic_write 的 JSON 版：先序列化再原子落盘。"""
    return atomic_write(path, json.dumps(obj, **json_kwargs), encoding=encoding)


# ---------------- 2. 防覆盖写 ----------------

def write_once(path, data, encoding="utf-8"):
    """只许新建：path 已存在抛 AlreadyExistsError，绝不覆盖。

    落盘用「临时文件＋os.link」：link 是原子操作且目标存在时失败，
    因此不存在「先检查不存在、落盘前被别人抢先写」的竞态窗口。
    返回 path。
    """
    path = os.fspath(path)
    if os.path.exists(path):
        raise AlreadyExistsError(f"write_once 拒绝覆盖已存在文件：{path}")
    tmp = _stage_tmp(path, data, encoding)
    try:
        os.link(tmp, path)
    except FileExistsError:
        raise AlreadyExistsError(f"write_once 拒绝覆盖已存在文件：{path}")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    _fsync_dir(os.path.dirname(os.path.abspath(path)))
    return path


def write_once_json(path, obj, encoding="utf-8", **json_kwargs):
    """write_once 的 JSON 版。"""
    return write_once(path, json.dumps(obj, **json_kwargs), encoding=encoding)


# ---------------- 3. 资产写锁 ----------------

def _lock_name_sanitized(name):
    keep = []
    for ch in str(name):
        keep.append(ch if (ch.isalnum() or ch in "-_.") else "_")
    return "".join(keep) or "asset"


@contextlib.contextmanager
def asset_lock(name, timeout=DEFAULT_LOCK_TIMEOUT, poll=0.1):
    """同一资产的跨进程写锁（flock）。

    with asset_lock("picks_day"): ...        # 最多等 30 秒
    with asset_lock("min5-000021", timeout=5): ...
    timeout=None 表示阻塞一直等。
    """
    os.makedirs(LOCK_DIR, exist_ok=True)
    lock_path = os.path.join(LOCK_DIR, _lock_name_sanitized(name) + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        if timeout is None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise LockTimeoutError(
                            f"asset_lock({name!r}) 等待 {timeout}s 超时"
                            f"（锁文件 {lock_path}）")
                    time.sleep(poll)
        try:
            yield lock_path
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------- 4. 安全读 ----------------

_MISSING = object()


def read_json_safe(path, default=_MISSING, missing_ok=False):
    """读 JSON 文件，损坏时明确报错，绝不静默返空。

    - 文件不存在：missing_ok=True 时返回 default（须显式传），否则抛
      FileNotFoundError；
    - 文件存在但 JSON 损坏/不是合法 UTF-8：抛 CorruptDataError，
      消息带路径与行列定位，方便当场定位是哪份数据坏了。
    """
    path = os.fspath(path)
    if not os.path.exists(path):
        if missing_ok:
            return default
        raise FileNotFoundError(f"read_json_safe：文件不存在 {path}")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except UnicodeDecodeError as e:
        raise CorruptDataError(f"read_json_safe：{path} 不是合法 UTF-8：{e}") from e
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise CorruptDataError(
            f"read_json_safe：{path} JSON 损坏（第 {e.lineno} 行第 {e.colno} 列："
            f"{e.msg}）") from e
