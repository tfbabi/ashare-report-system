# -*- coding: utf-8 -*-
"""数据维护独立守护 data_keeper（2026-11-08 建）。

把原本挂在 20:50 LLM 记账任务正文里的每日数据增量，复制成纯脚本守护：
零 LLM、独立跑完。编排层严格串行错峰——各步依次执行、步间 sleep 留间隔，
不许多源齐发；每步独立 try，失败只记录、不中断后续步。

步骤（与 update_archive_daily.py 的覆盖面核对后定，避免重复执行同一子步）：
  1) update_archive_daily.py 主流程——它内部已串：日K增量 + market_data.build
     （基础信息/收盘快照）+ pools（涨跌停池）+ fetch_exdiv（除权日历）
     + fetch_events（事件三表）+ emotion_series（breadth_series）+ 概念过期检查。
     以上子步本守护不再单独重跑。
  2) auction_series append——源快照目录里有归档未收的新日期才逐日 append，
     无新快照则跳过并记录。
  3) focus_min5.py --update——重点池 5 分钟线增量（其内部并发硬上限 5、自带退避）。
  4) board_series.py 重建——纯本地自算（读日K档+成分），不占源站。

状态：~/workspace/market-data/keeper_status.json（每步 name/last_ok/成败/耗时
+ 每项资产水位线，水位全部从资产文件实际读取，不硬编码）。
日志：~/workspace/market-data/keeper.log（同时打印 stdout）。
锁：~/workspace/market-data/.keeper.lock（防定时与手动撞车；PID 存活则让行）。

用法：python3 data_keeper.py [--skip 1,3] [--only 2] [--no-wait]
定时：systemd 系统级 timer data-keeper.timer（Mon–Fri 20:40 Asia/Shanghai）。
注：本机 systemctl --user 无 user bus、crontab 未安装，故用系统级 timer 新建挂载。
"""
import json, os, re, resource, subprocess, sys, time, random, glob
from datetime import datetime
from pathlib import Path

QT = Path(__file__).resolve().parent   # 不依赖 HOME：systemd 下 root 的 HOME=/root 会指错
WS = QT.parent
MD = WS / "market-data"
STATUS = MD / "keeper_status.json"
LOGF = MD / "keeper.log"
LOCK = MD / ".keeper.lock"
AUCTION_SRC = WS / "goals" / "goal" / "hidden_files"
STEP_GAP = (4, 8)          # 步间间隔秒（随机抖动）：错峰串行
TIMEOUTS = {"archive_daily": 10800, "auction_append": 900,
            "focus_min5": 3600, "board_series": 1800, "auction_prep": 900,
            "auction_night_prep": 600}
# archive_daily 实测（2026-11-08 首跑）：腾讯经代理吞吐约 2682 只/小时，
# 全市场 5579 只增量约 2.1 小时，故上限给 3 小时（含尾部共享层维护）。
WAIT_FOR_CONFLICT_MAX = 900  # 开跑前最多等同名进程（主线链）15 分钟

_log_fh = None


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(msg):
    line = f"{now_str()} [keeper] {msg}"
    print(line, flush=True)
    try:
        _log_fh.write(line + "\n"); _log_fh.flush()
    except Exception:
        pass


def gap():
    s = random.uniform(*STEP_GAP)
    log(f"步间间隔 {s:.1f}s")
    time.sleep(s)


# ---------------- 子进程执行 ----------------

MEM_CAP_BYTES = int(float(os.environ.get("MEM_CAP_GB", "3.5")) * 1024 ** 3)


def _cap_child():
    # 子进程内存软上限（2026-11-08 用户定：重活限额、别影响效率）——
    # 正常步骤峰值远低于此值、零开销；只有单步跑飞时才被限住，
    # 宁可该步失败记账，也不让它挤爆整机内存。
    try:
        resource.setrlimit(resource.RLIMIT_AS, (MEM_CAP_BYTES, MEM_CAP_BYTES))
    except Exception:
        pass


def run_cmd(name, cmd, timeout):
    """跑一步：返回 (ok, elapsed_s, detail)。失败不抛。"""
    log(f"▶ {name}: {' '.join(cmd)}")
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(QT), timeout=timeout,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, errors="replace", preexec_fn=_cap_child)
        el = time.time() - t0
        tail = "\n".join((p.stdout or "").strip().splitlines()[-6:])
        ok = p.returncode == 0
        log(f"{'✔' if ok else '✘'} {name} rc={p.returncode} {el:.1f}s")
        return ok, round(el, 1), tail[-800:]
    except subprocess.TimeoutExpired:
        el = time.time() - t0
        log(f"✘ {name} 超时 {el:.1f}s（上限 {timeout}s）")
        return False, round(el, 1), f"timeout>{timeout}s"
    except Exception as e:
        el = time.time() - t0
        log(f"✘ {name} 异常 {e!r}")
        return False, round(el, 1), repr(e)[:300]


# ---------------- 各步 ----------------

def step_archive_daily():
    return run_cmd("archive_daily",
                   [sys.executable, str(QT / "update_archive_daily.py")],
                   TIMEOUTS["archive_daily"])


def step_auction_append():
    """源目录有新竞价快照（归档里没有的日期）才 append，逐日串行。"""
    name = "auction_append"
    t0 = time.time()
    try:
        archived = {p.stem for p in (MD / "auction").glob("20*.json")}
        srcs = sorted(AUCTION_SRC.glob("auction-snapshot-*.json"))
        srcs = [f for f in srcs if not f.name.endswith(".test")]
        new = []
        for f in srcs:
            d = f.name.replace("auction-snapshot-", "").replace(".json", "")
            if d not in archived:
                new.append((d, f))
        if not new:
            el = round(time.time() - t0, 1)
            msg = f"无新快照（源 {len(srcs)} 日，归档最新 {max(archived) if archived else '无'}），跳过"
            log(f"▷ {name} 跳过：{msg}")
            return "skipped", el, msg
        details = []
        for d, f in new:
            ok, el, tail = run_cmd(f"{name}:{d}",
                                   [sys.executable, str(QT / "auction_series.py"),
                                    "append", "--file", str(f), "--date", d],
                                   TIMEOUTS["auction_append"])
            details.append(f"{d}:{'ok' if ok else 'FAIL'}")
            if not ok:
                return False, round(time.time() - t0, 1), "; ".join(details) + " | " + tail
            time.sleep(random.uniform(0.3, 0.8))
        return True, round(time.time() - t0, 1), "append " + "; ".join(details)
    except Exception as e:
        return False, round(time.time() - t0, 1), repr(e)[:300]


def step_focus_min5():
    return run_cmd("focus_min5",
                   [sys.executable, str(QT / "focus_min5.py"), "--update"],
                   TIMEOUTS["focus_min5"])


def step_board_series():
    return run_cmd("board_series",
                   [sys.executable, str(QT / "board_series.py")],
                   TIMEOUTS["board_series"])


def step_auction_prep():
    # 竞价预备池脚本版（2026-11-08 用户定）：归档更新后用最新收盘数据
    # 生成下一交易日的 auction-prep/universe，次晨 09:25 直接用。
    return run_cmd("auction_prep",
                   [sys.executable, str(QT / "auction_prep_local.py")],
                   TIMEOUTS["auction_prep"])


def step_auction_night_prep():
    # 竞价晚间预做工（2026-11-10 用户点选提速 1）：用今晚已刷新的题材周期
    # 台账＋预备池，为下一工作日预生成题材周期草稿与利空本地预筛，
    # 次晨竞价只做确认、不做研究。目标日期取下一工作日（跳周末；
    # 节假日顺延的偏差由次晨 08:50 核查趟按当日日期重跑本脚本修正）。
    from datetime import timedelta
    d = datetime.now() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    target = d.strftime("%Y-%m-%d")
    return run_cmd("auction_night_prep",
                   [sys.executable, str(QT / "auction_night_prep.py"), target],
                   TIMEOUTS["auction_night_prep"])


STEPS = [("archive_daily", step_archive_daily),
         ("auction_append", step_auction_append),
         ("focus_min5", step_focus_min5),
         ("board_series", step_board_series),
         ("auction_prep", step_auction_prep),
         ("auction_night_prep", step_auction_night_prep)]


# ---------------- 水位线（全部实读资产文件） ----------------

def _tail_dates(path, pattern=r"20\d{2}-\d{2}-\d{2}", nbytes=1024):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            sz = fh.tell()
            fh.seek(max(0, sz - nbytes))
            txt = fh.read().decode("utf-8", errors="ignore")
        ds = re.findall(pattern, txt)
        return max(ds) if ds else None
    except Exception:
        return None


def watermarks():
    wm = {}
    # 日K档：全档文件尾部日期取最大（尾部字节正则，不全量解析）
    qd = None
    for p in (MD / "qfq5y").glob("*.json"):
        if len(p.stem) == 6 and p.stem.isdigit():
            d = _tail_dates(p)
            if d and (qd is None or d > qd):
                qd = d
    wm["qfq_daily"] = qd
    # breadth_series（emotion 产物）
    try:
        b = json.load(open(MD / "breadth_series.json"))
        wm["breadth_series"] = max(b.get("series", {}).keys()) if b.get("series") else None
    except Exception:
        wm["breadth_series"] = None
    # 涨跌停池
    for kind in ("zt", "dt"):
        fs = sorted((MD / "pools").glob(f"{kind}-*.json"))
        wm[f"pools_{kind}"] = fs[-1].stem.split("-", 1)[1] if fs else None
    # 收盘快照
    fs = sorted((MD / "snapshots").glob("close-*.json"))
    wm["close_snapshot"] = fs[-1].stem.replace("close-", "") if fs else None
    # 竞价序列
    try:
        meta = json.load(open(MD / "auction" / "_meta.json"))
        wm["auction"] = max(meta.keys()) if meta else None
    except Exception:
        fs = sorted((MD / "auction").glob("20*.json"))
        wm["auction"] = fs[-1].stem if fs else None
    # min5：文件内最大 datetime 的日期
    m5 = None
    for p in (MD / "min5").glob("*.json"):
        if p.name.startswith("pool-"):
            continue
        d = _tail_dates(p)
        if d and (m5 is None or d > m5):
            m5 = d
    wm["min5"] = m5
    # 板块序列
    try:
        bs = json.load(open(MD / "boards" / "board_series.json"))
        wm["board_series"] = (bs.get("window") or {}).get("end")
    except Exception:
        wm["board_series"] = None
    # 除权日历：events 内最大除权日
    try:
        ex = json.load(open(MD / "exdiv_calendar.json"))
        evs = ex.get("events") or []
        dates = [str(e.get("ex_date") or e.get("EX_DATE") or "")[:10] for e in evs]
        wm["exdiv_max_exdate"] = max([d for d in dates if d], default=None)
    except Exception:
        wm["exdiv_max_exdate"] = None
    # 概念表 built_at
    try:
        cj = json.load(open(MD / "concepts.json"))
        wm["concepts_built_at"] = cj.get("built_at")
    except Exception:
        wm["concepts_built_at"] = None
    return wm


# ---------------- 状态落盘 ----------------

def load_status():
    try:
        return json.load(open(STATUS))
    except Exception:
        return {"steps": {}, "runs": []}


def save_status(st):
    tmp = STATUS.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=1))
    tmp.replace(STATUS)


# ---------------- 冲突等待 ----------------

def conflicting_pids():
    try:
        out = subprocess.run(["pgrep", "-af",
                              r"python3.*(update_archive_daily|emotion_series|build_concepts)[.]py"],
                             capture_output=True, text=True).stdout
        me = str(os.getpid())
        return [ln for ln in out.splitlines()
                if "data_keeper" not in ln and not ln.startswith(me)]
    except Exception:
        return []


def wait_conflicts(max_s):
    t0 = time.time()
    announced = False
    while time.time() - t0 < max_s:
        conf = conflicting_pids()
        if not conf:
            if announced:
                log(f"同名进程已结束（等待 {time.time()-t0:.0f}s），继续")
            return True
        if not announced:
            announced = True
            log(f"检测到同名进程在跑，等它结束（最长 {max_s}s）：{conf[0][:100]}")
        time.sleep(15)
    log("等待超时，仍有同名进程——本趟放弃，避免撞车")
    return False


# ---------------- 主流程 ----------------

def main():
    global _log_fh
    args = sys.argv[1:]
    only = set()
    skip = set()
    no_wait = "--no-wait" in args
    for a in args:
        if a.startswith("--only="):
            only = {x.strip() for x in a[7:].split(",") if x.strip()}
        if a.startswith("--skip="):
            skip = {x.strip() for x in a[7:].split(",") if x.strip()}
    name_by_idx = {str(i + 1): n for i, (n, _) in enumerate(STEPS)}
    if only:
        only = {name_by_idx.get(x, x) for x in only}
    if skip:
        skip = {name_by_idx.get(x, x) for x in skip}

    MD.mkdir(parents=True, exist_ok=True)
    _log_fh = open(LOGF, "a", encoding="utf-8")

    # 锁：已有存活 PID 则让行
    if LOCK.exists():
        try:
            pid = int(LOCK.read_text().strip())
            os.kill(pid, 0)
            log(f"锁被 PID {pid} 占用（存活），本趟让行退出")
            return 3
        except (ValueError, ProcessLookupError, PermissionError):
            pass  # 残锁/已死 → 接管
    LOCK.write_text(str(os.getpid()))

    run_rec = {"started_at": now_str(), "steps": {}}
    st = load_status()
    try:
        if not no_wait and not wait_conflicts(WAIT_FOR_CONFLICT_MAX):
            run_rec["aborted"] = "conflict_timeout"
            st.setdefault("runs", []).append(run_rec)
            st["runs"] = st["runs"][-30:]
            save_status(st)
            return 4
        log("=" * 20 + f" data_keeper 开跑 only={sorted(only) or 'all'} skip={sorted(skip)}")
        t_all = time.time()
        first = True
        for name, fn in STEPS:
            if only and name not in only:
                continue
            if name in skip:
                run_rec["steps"][name] = {"ok": None, "note": "skip by arg"}
                continue
            if not first:
                gap()
            first = False
            ts = now_str()
            try:
                ok, el, detail = fn()
            except Exception as e:  # 兜底：单步炸了不中断后续
                ok, el, detail = False, 0.0, repr(e)[:300]
            entry = st["steps"].setdefault(name, {})
            entry.update({"last_run": ts, "last_elapsed_s": el,
                          "last_ok": entry.get("last_ok"),
                          "detail": detail})
            if ok == "skipped":
                entry.update({"last_status": "skipped", "last_ok": entry.get("last_ok")})
                run_rec["steps"][name] = {"status": "skipped", "elapsed_s": el}
            elif ok:
                entry.update({"last_status": "ok", "last_ok": ts})
                run_rec["steps"][name] = {"status": "ok", "elapsed_s": el}
            else:
                entry.update({"last_status": "fail"})
                run_rec["steps"][name] = {"status": "fail", "elapsed_s": el}
            st["watermarks"] = watermarks()
            st["updated_at"] = now_str()
            save_status(st)
        total = round(time.time() - t_all, 1)
        run_rec["total_elapsed_s"] = total
        run_rec["finished_at"] = now_str()
        st.setdefault("runs", []).append(run_rec)
        st["runs"] = st["runs"][-30:]
        st["watermarks"] = watermarks()
        st["updated_at"] = now_str()
        save_status(st)
        fails = [k for k, v in run_rec["steps"].items() if v.get("status") == "fail"]
        log(f"全部结束 总耗时 {total}s 失败步：{fails or '无'} 水位：{st['watermarks']}")
        return 1 if fails else 0
    finally:
        try:
            LOCK.unlink()
        except Exception:
            pass
        try:
            _log_fh.close()
        except Exception:
            pass


if __name__ == "__main__":
    sys.exit(main())
