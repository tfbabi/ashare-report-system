#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全市场快照拉取跨进程互斥锁（2026-12-16 用户拍板修竞价限流）。

背景：竞价时段 auction_fetch（新浪8+东财8+腾讯5 并发）与 09:30 起的
节拍器/预热循环/滚动自拉（intraday_digest 新浪竞速6+腾讯5）可能同时
全市场拉取，叠加打爆本机代理/源站——12-07/12-10/12-15 三次竞价快照
降级（12-15 仅 819/5378 只）。此前只有 advisory 在途标记（可被绕过、
auction_fetch 根本不写）。

机制：flock 文件锁，同一时刻只许一个进程做全市场拉取；等锁超时则
放行（宁可并发拉也不许任务饿死），并在 stderr 留痕。锁文件里写持有者
pid/脚本/开始时间，供排查。进程退出自动释放（flock 语义），无残留锁。
"""
import contextlib
import fcntl
import json
import os
import sys
import time

LOCK_PATH = os.path.expanduser(
    "~/workspace/market-data/snapshots/.sina-pull.lock")


@contextlib.contextmanager
def sina_pull_lock(timeout=180, who=""):
    """全市场拉取互斥。timeout 秒内等不到锁则无锁放行（留痕）。"""
    os.makedirs(os.path.dirname(LOCK_PATH), exist_ok=True)
    fh = open(LOCK_PATH, "a+", encoding="utf-8")
    deadline = time.time() + timeout
    locked = False
    while True:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            break
        except OSError:
            if time.time() >= deadline:
                print(f"[sina_pull_lock] {who or sys.argv[0]} 等锁 "
                      f"{timeout}s 超时，无锁放行拉取", file=sys.stderr)
                break
            time.sleep(0.5)
    if locked:
        try:
            fh.seek(0)
            fh.truncate()
            fh.write(json.dumps(
                {"pid": os.getpid(), "who": who or sys.argv[0],
                 "started_at": time.time()}, ensure_ascii=False))
            fh.flush()
        except Exception:
            pass
    try:
        yield locked
    finally:
        try:
            if locked:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except Exception:
            pass
        fh.close()
