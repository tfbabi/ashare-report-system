#!/usr/bin/env python3
"""盘中盯盘确定性摘要：新浪全市场快照 + 腾讯指数 → 一页紧凑摘要。

用途：供盘中滚动盯盘任务降本——脚本先把全市场数据压成摘要文件，
盯盘 agent 只读摘要做判断，不再把数千只快照读进上下文。

数据源（本机只能走 HTTP 代理，urllib 自动读环境变量）：
- 全市场快照：新浪 Market_Center.getHQNodeData（node=hs_a，num=50 分页）
  ＋腾讯 qt.gtimg.cn 完整版批量报价双通道竞速——并集覆盖宇宙（base_info）
  缺口 ≤5 只即收工合并，竞速段缺口未达标走原分页补拉（2026-11-20 竞速
  改造，细节见 _pull_snapshot 注释）
- 腾讯 qt.gtimg.cn 完整版指数（上证/深成指/创业板/科创50）
- 外围联动：Yahoo chart API（韩/日/台指数）+ 新浪 hf_ 期货（美股期货/A50），
  细节与陈旧值陷阱见 fetch_external 上方注释；外围失败不影响 A 股部分与退出码。

产出：~/workspace/discipline-line/盯盘摘要-最新.md（同时打印到 stdout）。
整体失败（快照拉不到可用数据）时：摘要文件首行写明失败原因，退出码非 0。
无第三方依赖，仅标准库。
"""
import glob
import json
import os
import re
import sys
import time
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
OUT_PATH = os.path.join(HOME, "workspace/discipline-line/盯盘摘要-最新.md")
# 名单核对数据源＝当日合集 盘中滚动-<日期>.md（见 parse_watchlist，2026-11-17 改）
SCREENER_DIR = os.path.join(HOME, "workspace/stock-screener")

SINA_URL = (
    "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "Market_Center.getHQNodeData?page={page}&num=50&sort=symbol&asc=1"
    "&node=hs_a&symbol=&_s_r_a=page"
)
TENCENT_CODES = ["sh000001", "sz399001", "sz399006", "sh000688"]
# 注意：qt.gtimg 的 s_ 简版指数在本机代理下返回陈旧错值（2026-10-22 实测
# 上证报 3876.02/-0.27%，与新浪及腾讯完整版 3679.86/-0.89% 均不符），
# 故用完整版 q= 代码格式，涨跌幅由 现价/昨收 自行计算，不依赖字段位。
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
    "Referer": "https://finance.sina.com.cn",
}
PAGE_NUM = 50
PAGE_WORKERS = 4  # 分页拉取并发度（2026-11-19 由 3 升 4，见下方稳定性注）
MAX_PAGES = 160
MIN_STOCKS = 3000  # 低于此数视为快照整体失败（≥5000 即使有缺页也可用）
# 2026-10-22 稳定性修复：当日上午 num=100＋8 并发运行正常，午后 14:00、
# 14:15 两趟连续失败——本机代理对大响应/高并发不稳定，num=100 分页被
# 截断、低并发回退仍缺页（覆盖仅 85–92%）。故改小页 num=50、每页重试
# 4 次（递增间隔 0.5/1/2/4s），并在第一轮后对缺页做第二轮补拉；
# 补拉后仍缺页只在摘要注明，不再判失败（失败线仍是总数 <3000）。
# 2026-11-19 并发提速（用户点选「先只做并发提速」，保 09:30–09:42 窗口
# 速度）：num=50 不动（截断教训在），并发度 3→4（PAGE_WORKERS）；当日
# 串行实测一拉 239–342 秒，午间实测后以实测结果定版。
RETRY_BACKOFF = (0.5, 1.0, 2.0, 4.0)  # 每页首次失败后的重试间隔（共 4 次重试）
# 2026-11-20 竞速改造（竞价提速复用第 1 项，用户点选）：拉取层改双通道
# 竞速＋覆盖收工，细节与口径见 _pull_snapshot 注释。并发取值依据：竞价侧
# auction_fetch 实测安全值（腾讯批量 60 只/批×并发 5、新浪 num=100×并发 8）；
# 本处新浪保持 num=50（2026-10-22 大响应截断教训在本文件），响应减半，
# 并发保守取 6——在途响应量仍低于竞价侧实测组合。腾讯前复权 K 线接口
# 并发 ≤5 的教训不适用快照接口，此处从竞价快照实测口径。
RACE_COVER_TOLERANCE = 5    # 并集覆盖缺口 ≤ 此数即收工（对齐 auction_fetch）
RACE_DEADLINE_SECS = 150    # 竞速段软上限（竞价侧 130s 量级，盘中留余量）
SINA_RACE_WORKERS = 6       # 竞速段新浪分页并发（见上注）
TENCENT_BATCH = 60          # 腾讯每批代码数（auction_fetch 实测口径）
TENCENT_WORKERS = 5         # 腾讯批量并发（auction_fetch 实测口径）
BASE_INFO_PATH = os.path.join(HOME, "workspace/market-data/base_info.json")
LAST_PULL_META = {}         # 最近一拉覆盖/耗时元信息（随共享缓存 payload["pull"] 落盘）


def fetch_text(url, timeout=25):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("gbk", errors="replace")


def fetch_page(page):
    """单页快照，失败最多重试 4 次（间隔 0.5/1/2/4s 递增）；最终失败抛异常。"""
    last_err = None
    for attempt in range(len(RETRY_BACKOFF) + 1):
        try:
            raw = fetch_text(SINA_URL.format(page=page))
            data = json.loads(raw)
            if not isinstance(data, list):
                raise ValueError(f"返回非列表: {raw[:80]}")
            return data
        except Exception as e:  # noqa: BLE001
            last_err = e
            if attempt < len(RETRY_BACKOFF):
                time.sleep(RETRY_BACKOFF[attempt])
    raise RuntimeError(f"第 {page} 页拉取失败: {last_err}")


def _end_and_missing(pages_rows):
    """由已拉页推断 (末页, 缺页)：连续 2 个空页才确认列表结束（防单个空页
    误判丢掉尾页），第一个空页的前一页为末页；末页之前的失败页（None）、
    以及非末页的不足页都算缺页。尚未确认结束时末页返回 None。
    """
    run = 0
    end_empty = None
    for p in sorted(pages_rows):
        rows = pages_rows[p]
        if rows is not None and len(rows) == 0:
            run += 1
            if run >= 2:
                end_empty = p - 1  # 连续空页的第一个
                break
        else:
            run = 0
    if end_empty is None:
        return None, [p for p in sorted(pages_rows) if pages_rows[p] is None]
    last_page = end_empty - 1
    missing = [p for p in range(1, last_page + 1)
               if pages_rows.get(p) is None
               or (p != last_page and len(pages_rows[p]) < PAGE_NUM)]
    return last_page, missing


def _fetch_forward(ex, pages_rows, start):
    """从 start 起按批（12 页/批，池内 PAGE_WORKERS 并发）往后拉，直到确认结束或 MAX_PAGES。"""
    while start <= MAX_PAGES:
        batch_pages = [p for p in range(start, min(start + 12, MAX_PAGES + 1))
                       if p not in pages_rows]
        if batch_pages:
            futs = {p: ex.submit(_safe_page, p) for p in batch_pages}
            for p in batch_pages:
                pages_rows[p] = futs[p].result()
        start += 12
        last_page, _ = _end_and_missing(pages_rows)
        if last_page is not None:
            break


SHARED_CACHE = os.path.expanduser("~/workspace/market-data/snapshots/intraday-latest.json")
CACHE_MAX_AGE = 240  # 秒：盘中多趟任务共享一份快照（2026-11-08 接入共享数据层）


def _shared_cache_rows(max_age=CACHE_MAX_AGE):
    try:
        import time as _t
        with open(SHARED_CACHE, encoding="utf-8") as f:
            d = json.load(f)
        if _t.time() - float(d.get("fetched_at", 0)) <= max_age:
            return d.get("rows") or None
    except Exception:
        pass
    return None


def _metro_active():
    """快照节拍器窗口（2026-11-26 用户定，晚间三版）：节拍器早盘 09:30–10:00
    每 200 秒拉一份、10:00 后按 15 分钟网格（:00/:15/:30/:45，至 11:30 与
    13:00–15:00）拉一份落盘；消费方在 09:28–15:15 内只读已落盘快照复用、
    不再各自拉取或等在途（年龄上限：10:02 前 420 秒、之后 1200 秒，覆盖
    网格间隔＋拉取耗时）；无新鲜落盘（节拍器异常）时回落原拉取路径，
    不空等。09:32 趟自拉走 SNAPSHOT_SELF_PULL 分支、不经本闸。"""
    if os.environ.get("METRO_FORCE") == "1":
        return True
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        return now.weekday() < 5 and "09:28" <= now.strftime("%H:%M") <= "15:15"
    except Exception:
        return False


def _after_1002():
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        return now.strftime("%H:%M") > "10:02"
    except Exception:
        return False


def _metro_max_age():
    """节拍器读闸的年龄上限（秒）：早盘网格密 420 秒，10:02 后 1200 秒。"""
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        return 420 if now.strftime("%H:%M") <= "10:02" else 1200
    except Exception:
        return 420


def _write_shared_cache(stocks):
    try:
        import time as _t
        os.makedirs(os.path.dirname(SHARED_CACHE), exist_ok=True)
        payload = {"fetched_at": _t.time(), "rows": list(stocks.values())}
        if LAST_PULL_META:
            payload["pull"] = dict(LAST_PULL_META)
        with open(SHARED_CACHE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        _archive_snapshot(payload)
    except Exception:
        pass


def _archive_snapshot(payload):
    """快照留存（2026-11-17 用户定）：每次抓取的快照按时点另存一份，
    snapshots/intraday-<日期>-<时分秒>.json，滚动保留最近 7 天、过期自动清。
    竞价快照与收盘快照本就按日期落盘、不在此列。失败静默、不阻断主流程。"""
    try:
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        snap_dir = os.path.dirname(SHARED_CACHE)
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        arc = os.path.join(snap_dir, now.strftime("intraday-%Y-%m-%d-%H%M%S.json"))
        if not os.path.exists(arc):
            with open(arc, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
        # 午间定格（2026-11-18 补）：落盘时点在 11:25–11:35 窗口内时，同步落一份
        # snapshots/midday-<日期>.json，供午间扫描面与午间事实底稿取数（原由图形线
        # 午间场生成、该场停用后断档）；同日多次命中覆盖同一文件、内容同源。
        if (11, 25) <= (now.hour, now.minute) <= (11, 35):
            mid = os.path.join(snap_dir, now.strftime("midday-%Y-%m-%d.json"))
            with open(mid, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
        cutoff = (now - timedelta(days=7)).strftime("%Y-%m-%d")
        for name in os.listdir(snap_dir):
            if name.startswith("intraday-2") and name.endswith(".json") and name[9:19] < cutoff:
                try:
                    os.remove(os.path.join(snap_dir, name))
                except Exception:
                    pass
    except Exception:
        pass


# ---------------- 在途等待（2026-11-19 用户定，仅 09:31 趟开启） ----------------
# 背景：09:30:30 预热拉与 09:31 趟现拉时点相撞，两拉并发互抢代理、新浪源
# 越挤越慢。机制：任何一次实际拉取全程在快照目录留一个在途标记（内含开始
# 时间戳）；开启等待模式的调用方（模块开关 INFLIGHT_WAIT=True 或环境变量
# INFLIGHT_WAIT=1，目前只有 09:31 趟）在自己拉之前先查标记——有拉在跑就
# 等它落盘、直接复用那份快照（同一时点数据、不亏新鲜度），不再另起一拉。
# 标记靠时间戳判死：超过 INFLIGHT_STALE_SECS 视为拉取进程异常退出的残留、
# 忽略不等待。等待模式默认关，其他调用方行为不变（只多写/清一个标记）。
INFLIGHT_WAIT = False         # 模块开关（09:31 趟在调用处置 True）
INFLIGHT_STALE_SECS = 600     # 在途标记判死阈值（秒）
INFLIGHT_WAIT_MAX = 420       # 等待模式最长等待（秒），等满仍未落盘则自己拉
INFLIGHT_POLL = 10            # 等待轮询间隔（秒）
INFLIGHT_FRESH_SLACK = 120    # 等到的快照 fetched_at 不早于开工前此秒数即复用


def _inflight_marker_path():
    return os.path.join(os.path.dirname(SHARED_CACHE),
                        "intraday-fetch-inflight.json")


def _read_inflight_marker():
    """返回在途拉取的开始时间戳（epoch 秒）；无标记/已残留返回 None。"""
    try:
        with open(_inflight_marker_path(), encoding="utf-8") as f:
            started = float(json.load(f).get("started_at", 0))
        if started and time.time() - started <= INFLIGHT_STALE_SECS:
            return started
    except Exception:
        pass
    return None


def _mark_inflight():
    try:
        path = _inflight_marker_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"started_at": time.time(), "pid": os.getpid()}, f)
    except Exception:
        pass


def _clear_inflight():
    try:
        os.remove(_inflight_marker_path())
    except OSError:
        pass


def _inflight_wait_enabled():
    return bool(INFLIGHT_WAIT) or os.environ.get("INFLIGHT_WAIT") == "1"


def _rows_to_stocks(rows):
    """共享缓存 rows → {code: row}；不足 MIN_STOCKS 返回 None。"""
    stocks = {}
    for r in rows or []:
        code = str(r.get("code", "")).zfill(6)
        if code:
            stocks[code] = r
    return stocks if len(stocks) >= MIN_STOCKS else None


def _wait_for_inflight(run_started):
    """等在途拉取落盘并复用其快照；复用成功返回 stocks，否则返回 None。

    本脚本的标记是在共享缓存落盘之后才清除的（见 fetch_snapshot 的
    finally），故标记消失时缓存已是新数据；再核 fetched_at 不早于
    run_started - INFLIGHT_FRESH_SLACK，防复用到上一拉的旧缓存或失败拉
    的空结果。等满 INFLIGHT_WAIT_MAX 标记仍在 → 返回 None、由调用方自己拉。
    """
    if _read_inflight_marker() is None:
        return None
    deadline = time.time() + INFLIGHT_WAIT_MAX
    while time.time() < deadline:
        time.sleep(INFLIGHT_POLL)
        if _read_inflight_marker() is None:
            break
    else:
        return None
    try:
        with open(SHARED_CACHE, encoding="utf-8") as f:
            d = json.load(f)
        if float(d.get("fetched_at", 0)) >= run_started - INFLIGHT_FRESH_SLACK:
            return _rows_to_stocks(d.get("rows"))
    except Exception:
        pass
    return None


def fetch_snapshot():
    """分页拉全市场快照（num=50，PAGE_WORKERS 并发），返回 {code: row} 与仍缺页列表。

    第一轮按批拉到「连续 2 空页」确认结束；第二轮只补缺页，并复核末页后
    的第一个空页（防空页误报丢尾页）——复核回来非空则继续往后拉。
    补拉后仍缺的页如实返回，由摘要注明；是否判整体失败看总数（见 main）。
    在途等待开启时（见上方 INFLIGHT_WAIT 段注），先等在途拉取落盘并复用
    其快照、不再另起一拉；实际拉取全程持有在途标记（finally 里清除）。
    """
    run_started = time.time()
    if os.environ.get("SNAPSHOT_SELF_PULL") == "1":
        # 自拉口径（2026-11-26 用户定：09:32 趟自己拉）：不复用任何已落盘
        # 快照；有在途拉取先等它清场（只等标记消失、不复用其结果），
        # 等满 INFLIGHT_WAIT_MAX 仍不清场才不等了、按标记残留口径自己拉。
        deadline = time.time() + INFLIGHT_WAIT_MAX
        while (_read_inflight_marker() is not None
               and time.time() < deadline):
            time.sleep(INFLIGHT_POLL)
        _mark_inflight()
        try:
            return _pull_snapshot()
        finally:
            _clear_inflight()
    if _metro_active():
        rows = _shared_cache_rows(_metro_max_age())  # 节拍器窗口：只读落盘快照
        if not rows and _after_1002():
            # 10:02 后任务一律不自拉（2026-11-26 用户定）：网格快照超龄也用
            # 最近一份落盘的，报告快照戳按实际落盘时间注明；落盘根本不
            # 存在才回落拉取保命。10:02 前仍走下方原路径（含回落拉取）。
            rows = _shared_cache_rows(86400)
        if rows:
            stocks = _rows_to_stocks(rows)
            if stocks is not None:
                return stocks, []
    cached = _shared_cache_rows()
    if cached:
        stocks = _rows_to_stocks(cached)
        if stocks is not None:
            return stocks, []
    if _inflight_wait_enabled():
        waited = _wait_for_inflight(run_started)
        if waited is not None:
            return waited, []
    _mark_inflight()
    try:
        return _pull_snapshot()
    finally:
        _clear_inflight()


_UNIVERSE = None  # None=未加载；False=不可用（回落原单通道逻辑）


def _load_universe():
    """宇宙清单＝base_info 全部代码（覆盖收工的分母）；不可用返回 None。"""
    global _UNIVERSE
    if _UNIVERSE is None:
        try:
            with open(BASE_INFO_PATH, encoding="utf-8") as f:
                codes = {str(c).zfill(6) for c in json.load(f)}
            _UNIVERSE = codes if len(codes) >= MIN_STOCKS else False
        except Exception:  # noqa: BLE001
            _UNIVERSE = False
    return _UNIVERSE or None


def _symbol_of(code):
    """代码→腾讯 symbol（与 table_fields.symbol_of / auction_fetch 同规则）。"""
    if code.startswith("92"):
        return "bj" + code
    if code.startswith(("60", "68")):
        return "sh" + code
    return "sz" + code


def _fetch_tencent_batch(symbols):
    """腾讯完整版批量报价 → {code: 新浪口径行}（供并集补缺）。

    字段位按 intraday_buckets / auction_fetch 现行用法：f[3] 现价、f[4] 昨收、
    f[5] 今开、f[6] 成交量（手）、f[33]/f[34] 高/低、f[37] 成交额（万元）、
    f[38] 换手、f[39] PE、f[44]/f[45] 流通/总市值（亿）、f[46] PB、
    f[30] 时间戳。涨跌幅由现价/昨收自算（不用任何源站涨跌幅字段）；
    现价为 0（停牌）按昨收定格，与新浪停牌行同义。合成行标 src=tencent，
    单位换算到新浪口径（量 手→股、额 万元→元、市值 亿→万元）。
    """
    # 传输走 curl（intraday_buckets.fetch_liangbi 现行路线）：urllib 经本机
    # 代理拉 qt.gtimg 实测超时（2026-11-20 晚复测 http/https 均超时、curl
    # 通），单批 -m 45 秒（与 fetch_indices 的腾讯超时同档：本机代理单请求
    # 延迟以连接/隧道为主、与批量大小关系不大，实测 2–5 只也要约 21 秒，
    # -m 20 会把正常批整批误杀）；超时/失败抛错由池层吞掉、不拖新浪池。
    import subprocess
    url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
    raw = subprocess.run(["curl", "-s", "-m", "45", url],
                         capture_output=True).stdout.decode("gbk",
                                                            errors="replace")
    out = {}
    for part in raw.split(";"):
        part = part.strip()
        if not part.startswith("v_") or '="' not in part:
            continue
        sym = part[2:part.index("=")]
        f = part.split('="', 1)[1].rstrip('"').split("~")
        if len(f) < 47:
            continue
        code = sym[2:]
        price, prev = fnum(f[3]), fnum(f[4])
        if prev <= 0:
            continue
        if price <= 0:
            price = prev  # 停牌：腾讯现价 0，按昨收定格
        ts = f[30] if len(f) > 30 else ""
        tick = f"{ts[8:10]}:{ts[10:12]}:{ts[12:14]}" if len(ts) >= 14 else ""
        out[code] = {
            "symbol": sym, "code": code, "name": f[1],
            "trade": f"{price:.2f}",
            "pricechange": round(price - prev, 2),
            "changepercent": round((price / prev - 1) * 100, 2),
            "buy": f[9], "sell": f[19],
            "settlement": f"{prev:.2f}", "open": f"{fnum(f[5]):.2f}",
            "high": f"{fnum(f[33]):.2f}", "low": f"{fnum(f[34]):.2f}",
            "volume": int(fnum(f[6]) * 100),
            "amount": int(fnum(f[37]) * 10000),
            "ticktime": tick,
            "per": fnum(f[39]), "pb": fnum(f[46]),
            "mktcap": fnum(f[45]) * 10000, "nmc": fnum(f[44]) * 10000,
            "turnoverratio": fnum(f[38]),
            "src": "tencent",
        }
    return out


def _run_tencent_pool(universe, sink, deadline):
    """腾讯第二通道：全宇宙按 TENCENT_BATCH 分批、TENCENT_WORKERS 并发，
    逐批并入 sink。前 8 批全部无返回视为通道不可用、整条放弃（竞价侧探活
    纪律），不陪死通道耗到截止；本池异常不外抛、不拖新浪池。"""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    symbols = [_symbol_of(c) for c in sorted(universe)]
    batches = [symbols[i:i + TENCENT_BATCH]
               for i in range(0, len(symbols), TENCENT_BATCH)]
    ex = ThreadPoolExecutor(max_workers=TENCENT_WORKERS)
    try:
        futs = [ex.submit(_fetch_tencent_batch, b) for b in batches]
        done_n = 0
        for fut in as_completed(futs):
            done_n += 1
            try:
                sink.update(fut.result())
            except Exception:  # noqa: BLE001
                pass
            if done_n >= 8 and not sink:
                return  # 探活失败，放弃该通道
            if time.time() > deadline:
                return
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _fetch_page_race(page):
    """竞速段单页：轻重试 2 次（间隔 0.3s，auction 同款）；失败返回 None，
    缺页是否补由调用方按并集覆盖缺口决定（走 _grind_pages 全重试栈）。"""
    for attempt in range(2):
        try:
            raw = fetch_text(SINA_URL.format(page=page), timeout=10)
            data = json.loads(raw)
            if not isinstance(data, list):
                raise ValueError(f"返回非列表: {raw[:80]}")
            return data
        except Exception:  # noqa: BLE001
            if attempt == 0:
                time.sleep(0.3)
    return None


def _codes_of(pages_rows):
    out = set()
    for rows in pages_rows.values():
        if rows:
            out.update(str(r.get("code", "")).zfill(6) for r in rows)
    return out


def _run_sina_race(pages_rows, covered, deadline):
    """新浪竞速池：滑动窗口并发拉页（SINA_RACE_WORKERS），无 12 页批屏障——
    每页一完成就查并集覆盖／列表结束／软截止，任一达标即收工（在途的尾页
    外请求直接放弃）。返回收工原因：coverage／complete／deadline。"""
    from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

    ex = ThreadPoolExecutor(max_workers=SINA_RACE_WORKERS)
    pending = {}  # fut -> page
    nxt = 1
    try:
        while True:
            while nxt <= MAX_PAGES and len(pending) < SINA_RACE_WORKERS * 2:
                if time.time() > deadline:
                    break
                last_page, _ = _end_and_missing(pages_rows)
                if last_page is not None and nxt > last_page + 2:
                    break  # 结束已确认，不再往尾页外多拉（+2 为两个确认空页）
                pending[ex.submit(_fetch_page_race, nxt)] = nxt
                nxt += 1
            if not pending:
                return "complete"
            done, _ = wait(list(pending), timeout=1.0,
                           return_when=FIRST_COMPLETED)
            for fut in done:
                p = pending.pop(fut)
                try:
                    pages_rows[p] = fut.result()
                except Exception:  # noqa: BLE001
                    pages_rows[p] = None
            if covered():
                return "coverage"
            if time.time() > deadline:
                return "deadline"
            last_page, missing = _end_and_missing(pages_rows)
            if (last_page is not None and not missing
                    and all(pg > last_page for pg in pending.values())):
                return "complete"  # 末页已确认、范围内无缺页（在途仅确认空页）
    finally:
        ex.shutdown(wait=False, cancel_futures=True)


def _grind_pages(pages_rows):
    """原分页补全逻辑：往后拉到「连续 2 空页」确认结束＋最多 3 轮补缺页
    （每页全重试栈）。pages_rows 可预置竞速段已拉页、缺的才补；第 1 页
    失败（已含重试）直接抛 → 整体失败，与改造前一致。"""
    from concurrent.futures import ThreadPoolExecutor

    if pages_rows.get(1) is None:
        pages_rows[1] = fetch_page(1)  # 第 1 页失败直接抛 → 整体失败
    with ThreadPoolExecutor(max_workers=PAGE_WORKERS) as ex:
        if len(pages_rows[1]) >= PAGE_NUM:
            _fetch_forward(ex, pages_rows, 2)
        for _ in range(3):  # 补拉轮（每轮内部每页再走完整重试）
            last_page, missing = _end_and_missing(pages_rows)
            targets = set(missing)
            if last_page is not None:
                nxt = pages_rows.get(last_page + 1)
                if nxt is not None and len(nxt) == 0:
                    targets.add(last_page + 1)  # 复核第一个空页
            if not targets:
                break
            futs = {p: ex.submit(_safe_page, p) for p in targets}
            changed = False
            for p, fut in futs.items():
                rows = fut.result()
                if rows is not None and rows != pages_rows.get(p):
                    pages_rows[p] = rows
                    changed = True
            new_last, _ = _end_and_missing(pages_rows)
            if new_last is None or (last_page is not None and new_last > last_page):
                _fetch_forward(ex, pages_rows, (last_page or 1) + 1)
            if not changed:
                break
    return pages_rows


def _assemble_stocks(pages_rows):
    """已拉页 → ({code: row}, 缺页列表)。原 _pull_snapshot 尾段口径；
    仅多一道竞速保险：已确认末页之后若还有非空页（乱序到达时空页误判
    结束），末页以有行的最大页为准，不丢已拉到的行。"""
    last_page, missing = _end_and_missing(pages_rows)
    if last_page is None:  # 始终未确认结束（极端情况）：以已拉最大页为界
        last_page = max(pages_rows) if pages_rows else 1
        missing = [p for p in range(1, last_page + 1)
                   if pages_rows.get(p) is None]
    else:
        beyond = [p for p, rows in pages_rows.items() if rows and p > last_page]
        if beyond:
            last_page = max(beyond)
            missing = [p for p in range(1, last_page + 1)
                       if pages_rows.get(p) is None
                       or (p != last_page and len(pages_rows[p]) < PAGE_NUM)]
    stocks = {}
    for p in range(1, last_page + 1):
        rows = pages_rows.get(p)
        if not rows:
            continue
        for r in rows:
            code = str(r.get("code", "")).zfill(6)
            if code:
                stocks[code] = r
    return stocks, missing


def _pull_snapshot_legacy():
    """原单通道分页拉取（竞速改造前的 _pull_snapshot 行为原样）：宇宙清单
    不可用时的回落路径。"""
    global LAST_PULL_META
    t0 = time.time()
    stocks, missing = _assemble_stocks(_grind_pages({}))
    LAST_PULL_META = {"universe": 0, "sina_rows": len(stocks),
                      "tencent_rows": 0, "tencent_filled": 0,
                      "merged_rows": len(stocks), "gap": 0,
                      "missing_codes": [], "stopped_by": "legacy",
                      "channel_elapsed_sec": {},
                      "elapsed_sec": round(time.time() - t0, 1)}
    if len(stocks) >= MIN_STOCKS:
        _write_shared_cache(stocks)
    return stocks, missing


def _pull_snapshot():
    """实际拉取入口（2026-12-16 限流修复）：全程持跨进程拉取锁
    （sina_pull_lock），与竞价 auction_fetch/节拍器/预热/滚动自拉互斥，
    不再多进程同时全市场打源。等锁期间已有进程刚拉完落盘的，直接复用
    那份快照（fetched_at 不早于本趟开始前 5 秒），不重复拉。"""
    t_start = time.time()
    sys.path.insert(0, HERE)
    from sina_pull_lock import sina_pull_lock
    with sina_pull_lock(timeout=180, who="intraday_digest"):
        try:
            with open(SHARED_CACHE, encoding="utf-8") as f:
                d = json.load(f)
            if float(d.get("fetched_at", 0)) >= t_start - 5:
                stocks = _rows_to_stocks(d.get("rows"))
                if stocks is not None:
                    return stocks, []
        except Exception:
            pass
        return _pull_snapshot_locked()


def _pull_snapshot_locked():
    """实际拉取（fetch_snapshot 的拉取段），返回 {code: row} 与缺页列表。

    2026-11-20 竞速改造：有宇宙清单（base_info）时走双通道竞速——新浪
    分页与腾讯批量并行拉、逐段并入，每完成一段查并集覆盖，缺口
    ≤RACE_COVER_TOLERANCE 即双池收工（个别停牌/无报价代码三通道都可能
    不出行，为等它们跑满全程不值，与竞价侧同口径；缺口如实记元信息）；
    竞速段结束仍有缺口的，走原分页补全逻辑（_grind_pages，全重试栈）
    补新浪缺页，最后以腾讯合成行补仍缺的宇宙代码。宇宙不可用时整段
    回落原逻辑（_pull_snapshot_legacy）。覆盖数与逐通道耗时记
    LAST_PULL_META 并随共享缓存 payload["pull"] 落盘。
    """
    global LAST_PULL_META
    universe = _load_universe()
    if universe is None:
        return _pull_snapshot_legacy()
    from concurrent.futures import ThreadPoolExecutor

    t0 = time.time()
    deadline = t0 + RACE_DEADLINE_SECS
    pages_rows = {}
    tencent_rows = {}
    chan = {}
    t_done = {}

    def covered():
        return len(universe - _codes_of(pages_rows)
                   - set(tencent_rows)) <= RACE_COVER_TOLERANCE

    def _tencent_timed():
        _run_tencent_pool(universe, tencent_rows, deadline)
        t_done["at"] = time.time()

    outer = ThreadPoolExecutor(max_workers=1)
    try:
        fut_t = outer.submit(_tencent_timed)
        ts = time.time()
        stopped = _run_sina_race(pages_rows, covered, deadline)
        chan["sina"] = round(time.time() - ts, 1)
        # 新浪先收工时给腾讯最多 10 秒补缺（竞价侧「不等死通道」纪律）；
        # 腾讯先完则 result 立即返回、不耗这 10 秒。
        try:
            fut_t.result(timeout=10)
        except Exception:  # noqa: BLE001
            pass
        chan["tencent"] = round(t_done.get("at", time.time()) - t0, 1)
    finally:
        outer.shutdown(wait=False, cancel_futures=True)

    if len(universe - _codes_of(pages_rows) - set(tencent_rows)) > RACE_COVER_TOLERANCE:
        _grind_pages(pages_rows)  # 竞速段缺口未达标：原补全逻辑补新浪缺页
    stocks, missing = _assemble_stocks(pages_rows)
    filled = 0
    for code in sorted(universe - set(stocks)):
        row = tencent_rows.get(code)
        if row is not None:
            stocks[code] = row
            filled += 1
    gap_codes = sorted(universe - set(stocks))
    LAST_PULL_META = {"universe": len(universe),
                      "sina_rows": len(stocks) - filled,
                      "tencent_rows": len(tencent_rows),
                      "tencent_filled": filled,
                      "merged_rows": len(stocks),
                      "gap": len(gap_codes),
                      "missing_codes": gap_codes[:50],
                      "stopped_by": stopped,
                      "channel_elapsed_sec": chan,
                      "elapsed_sec": round(time.time() - t0, 1)}
    if len(stocks) >= MIN_STOCKS:
        _write_shared_cache(stocks)
    # 覆盖达标时缺页列表报空（摘要口径不变）；未达标如实报新浪缺页
    return stocks, ([] if len(gap_codes) <= RACE_COVER_TOLERANCE else missing)


def _safe_page(page):
    try:
        return fetch_page(page)
    except RuntimeError:
        return None


def fnum(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _parse_tencent_indices(raw):
    out = []
    for line in raw.strip().splitlines():
        if '="' not in line:
            continue
        payload = line.partition('="')[2].rstrip('";').strip()
        f = payload.split("~")
        if len(f) < 5:
            continue
        point, prev = fnum(f[3]), fnum(f[4])
        if not point or not prev:
            continue
        out.append((f[1], point, (point - prev) / prev * 100))
    return out


def fetch_indices():
    """腾讯完整版指数（http；https 多代码会被重置，代理延迟高，超时给 45s）。

    批量请求最多试 2 次，能解析几只算几只；全失败返回 None
    （不影响宽度与名单核对）。
    """
    url = "http://qt.gtimg.cn/q=" + ",".join(TENCENT_CODES)
    for attempt in range(2):
        try:
            out = _parse_tencent_indices(fetch_text(url, timeout=45))
            if out:
                return out
        except Exception:  # noqa: BLE001
            pass
        if attempt == 0:
            time.sleep(3)
    return None


# ---------------- 外围联动 ----------------
# 最终数据源（2026-10-22 午间逐一实测，均验过时间戳新鲜度）：
# - 韩国KOSPI / 日经225 / 台湾加权：Yahoo Finance chart API
#   （query1.finance.yahoo.com/v8/finance/chart/%5EKS11|%5EN225|%5ETWII），
#   meta.regularMarketTime 是 UTC epoch，可换算北京时间验日期；
#   延迟数分钟（台湾实测可达约 20 分钟），摘要如实标数据时间。
# - 道指期货 / 纳指期货 / 富时中国A50期货：新浪 hq.sinajs.cn 的 hf_ 代码
#   （hf_YM / hf_NQ / hf_CHA50CFD），字段[6]=北京时间、[12]=日期，实时。
# 陈旧值陷阱（勿用）：
# - 新浪 int_ 全球指数（int_nikkei 等）无时间戳且数值严重陈旧：
#   2026-10-22 实测日经报 44,946.64，同期 Yahoo 为 63,306，差出一个年代。
# - 腾讯 qt.gtimg 的 usDJI/usIXIC 等全球代码经本机代理 http 返回空。
# - Stooq q/l 在本机代理下返回空响应或错误页，不可用。
YAHOO_INDICES = [
    ("韩国KOSPI", "%5EKS11"),
    ("日经225", "%5EN225"),
    ("台湾加权", "%5ETWII"),
]
SINA_HF_FUTURES = [
    ("道指期货", "hf_YM"),
    ("纳指期货", "hf_NQ"),
    ("富时中国A50期货", "hf_CHA50CFD"),
]
EXT_NAMES = [n for n, _ in YAHOO_INDICES] + [n for n, _ in SINA_HF_FUTURES]


def _fmt_ext_time(dt, today):
    """外围数据时间：今日只给 HH:MM，非今日带月-日，便于识别定格旧值。"""
    if dt.date() == today:
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


def _fetch_yahoo_index(name, symbol):
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
           "?interval=5m&range=1d")
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    meta = data["chart"]["result"][0]["meta"]
    price = fnum(meta.get("regularMarketPrice"))
    ts = int(meta.get("regularMarketTime") or 0)
    if not price or not ts:
        raise ValueError(f"Yahoo {symbol} meta 缺字段")
    # 涨跌幅优先用官方 regularMarketChangePercent：^TWII 的 previousClose
    # 字段与官方涨幅对不上（2026-10-22 实测 prev=46292.9  implied -0.01%，
    # 官方为 -1.26%，真实昨收约 46887.8），用价/昨收自算会出错。
    if meta.get("regularMarketChangePercent") is not None:
        pct = fnum(meta["regularMarketChangePercent"])
    else:
        prev = fnum(meta.get("previousClose") or meta.get("chartPreviousClose"))
        if not prev:
            raise ValueError(f"Yahoo {symbol} 无昨收可算涨跌幅")
        pct = (price - prev) / prev * 100
    dt = datetime.fromtimestamp(ts, CST)
    return name, price, pct, dt


def _fetch_sina_hf():
    """新浪 hf_ 期货批量拉取，返回 {显示名: (价, 涨跌幅%, 时间datetime)}。"""
    codes = ",".join(c for _, c in SINA_HF_FUTURES)
    raw = fetch_text(f"https://hq.sinajs.cn/list={codes}", timeout=15)
    by_code = {}
    for line in raw.splitlines():
        m = re.search(r'hq_str_(\w+)="([^"]*)"', line)
        if not m:
            continue
        f = m.group(2).split(",")
        if len(f) < 13:
            continue
        price, prev = fnum(f[0]), fnum(f[7])
        if not price or not prev:
            continue
        try:
            dt = datetime.strptime(f"{f[12]} {f[6]}", "%Y-%m-%d %H:%M:%S")
            dt = dt.replace(tzinfo=CST)
        except ValueError:
            continue
        by_code[m.group(1)] = (price, (price - prev) / prev * 100, dt)
    return {name: by_code[code] for name, code in SINA_HF_FUTURES
            if code in by_code}


def fetch_external():
    """外围六品种：返回 (行列表[(名称,价,幅,时间dt)], 未取到名单)。

    每个品种独立容错：单个失败只进「未取到」，整体异常返回全未取到，
    绝不向上抛——外围失败不能拖垮 A 股摘要。
    """
    from concurrent.futures import ThreadPoolExecutor

    got = {}
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            futs = {name: ex.submit(_fetch_yahoo_index, name, sym)
                    for name, sym in YAHOO_INDICES}
            fut_hf = ex.submit(_fetch_sina_hf)
            for name, fut in futs.items():
                try:
                    _, price, pct, dt = fut.result()
                    got[name] = (price, pct, dt)
                except Exception:  # noqa: BLE001
                    pass
            try:
                got.update(fut_hf.result())
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    rows = [(n, *got[n]) for n in EXT_NAMES if n in got]
    missing = [n for n in EXT_NAMES if n not in got]
    return rows, missing


def find_pool():
    """在 stock-screener 目录找最新合格池缓存，返回 (代码列表, 来源文件名) 或 (None, None)。

    线索优先级：文件名含 池/pool 的 json → 其余 *.json 按修改时间倒序，
    结构认 {hits:[{code}...]} 或 [{code}...] 或 {codes:[...]}。
    """
    candidates = []
    for path in glob.glob(os.path.join(SCREENER_DIR, "*.json")):
        name = os.path.basename(path)
        hint = 0 if ("池" in name or "pool" in name.lower()) else 1
        candidates.append((hint, -os.path.getmtime(path), path))
    candidates.sort()
    for _, _, path in candidates:
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:  # noqa: BLE001
            continue
        codes = None
        if isinstance(data, dict) and isinstance(data.get("hits"), list):
            codes = [str(h.get("code", "")).zfill(6) for h in data["hits"]
                     if isinstance(h, dict) and h.get("code")]
        elif isinstance(data, dict) and isinstance(data.get("codes"), list):
            codes = [str(c).zfill(6) for c in data["codes"]]
        elif isinstance(data, list):
            codes = [str(h.get("code", "")).zfill(6) for h in data
                     if isinstance(h, dict) and h.get("code")]
        if codes and 30 <= len(codes) <= 5000:
            return codes, os.path.basename(path)
    return None, None


def _file_code_map(text):
    """从状态文件正文的「名称 代码」出现处建名称→代码映射。

    衔接段只有「名称 数值」没有代码，靠正文核对/名单段里现成的代码补齐。
    """
    cmap = {}
    for m in re.finditer(r"([一-龥][一-龥A-Za-z0-9]*?)\s+(\d{6})(?!\d)", text):
        cmap.setdefault(m.group(1), m.group(2))
    return cmap


def _cum_rolling_paths():
    """当日合集 盘中滚动-<日期>.md 候选路径（与 mention_collect 同序：
    discipline-line 优先，goals/goal/hidden_files 兜底）。"""
    date = datetime.now(CST).strftime("%Y-%m-%d")
    return [
        os.path.join(HOME, "workspace/discipline-line", f"盘中滚动-{date}.md"),
        os.path.join(HOME, "workspace/goals/goal/hidden_files",
                     f"盘中滚动-{date}.md"),
    ]


def parse_watchlist(stocks=None):
    """解析当日合集各趟名单表格，返回 [(名称, 代码, 不买线)]（保序去重）。

    2026-11-17 修复：旧数据源 盘中滚动名单-最新.md 自 2026-10-23 后未再
    更新（只剩 14 只旧票及当时证伪线），名单核对近三周一直在拿旧名单核
    当日破线、结论不可用。改读当日合集 盘中滚动-<日期>.md：逐行扫名单
    表格行，复用 gen_status_update.parse_buypoints 的解析模式——行内
    「买点：…；不买：跌破 X」取不买线 X，名称取该行里能对上代码的格
    （名称格现行带 ** 加粗，先去星号），代码由快照名称映射（正文
    「名称 代码」映射兜底）补齐。合集不存在或解析 0 只时返回 []，
    名单核对段如实显示 0 只，绝不回退旧文件。
    """
    text = None
    for path in _cum_rolling_paths():
        try:
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            break
        except OSError:
            continue
    if text is None:
        return []

    entries = {}  # code -> [name, line]
    order = []

    def _add(name, code, line):
        if code is None:
            return
        if code not in entries:
            entries[code] = [name, line]
            order.append(code)

    cmap = _file_code_map(text)
    snap_map = {}
    if stocks:
        for code, r in stocks.items():
            nm = re.sub(r"\s+", "", str(r.get("name", "")))
            if nm:
                snap_map.setdefault(nm, code)

    def _code_of(name):
        return cmap.get(name) or snap_map.get(name)

    for row in text.splitlines():
        if not row.startswith("|"):
            continue
        m = re.search(r"买点：(.{0,80}?)；不买：跌破.*?([0-9]+\.[0-9]+)", row)
        if not m:
            continue
        name = None
        for cell in row.strip().strip("|").split("|"):
            nm = re.sub(r"（.*）$", "", cell.replace("*", "").strip())
            nm = re.sub(r"\s+", "", nm)
            if nm and _code_of(nm):
                name = nm
                break
        if name is None:
            continue
        _add(name, _code_of(name), float(m.group(2)))

    return [(entries[c][0], c, entries[c][1]) for c in order]
def is_limit_board(code, pct):
    """【旧口径·保留可回退】涨跌停近似口径：创业板/科创 20%，其余 10%
    （阈值 9.8/19.6；北交所按 10% 计、会多计未封板票）。
    2026-11-11 起计数已切 is_limit_board_strict，本函数仅留作回退。"""
    if code.startswith(("300", "301", "688", "689")):
        return pct >= 19.6, pct <= -19.6
    return pct >= 9.8, pct <= -9.8


def board_limit_pct(code):
    """板块真实涨跌幅限（与 market_fact_sheet.limit_pct 同口径）：
    北交所 30%、创业板/科创 20%、其余主板 10%。"""
    if code.startswith(("920",)) or (
            code.startswith(("8", "4")) and not code.startswith("688")):
        return 30.0
    if code.startswith(("300", "301", "688", "689")):
        return 20.0
    return 10.0


def is_limit_board_strict(code, pct):
    """严格板限口径（2026-11-11 用户定，与 market_fact_sheet 严格口径、
    东财涨停池归档对齐）：阈值＝板限−容差（30%→29.7、20%→19.6、10%→9.8，
    容价格四舍五入），以时点价达到涨停价为准。
    注：ST 票涨停（5%）不计入——对齐的两个锚（fact_sheet 严格口径、
    东财池归档）均不计 ST 涨停；2026-11-11 实测本口径午间 51、收盘 85
    （＝东财池 85），若另按 ST 5% 计会得 53/89、与两锚不符。"""
    lim = board_limit_pct(code)
    thr = lim - 0.3 if lim == 30.0 else lim * 0.98
    return pct >= thr, pct <= -thr


def build_digest(stocks, failed_pages, indices, pool, pool_src, watchlist,
                 ext=None):
    now = datetime.now(CST)
    ticks = Counter(str(r.get("ticktime", "")) for r in stocks.values())
    tick = ticks.most_common(1)[0][0] if ticks else "未知"

    ups = downs = flats = lu = ld = 0
    total_amount = 0.0
    for r in stocks.values():
        pct = fnum(r.get("changepercent"))
        total_amount += fnum(r.get("amount"))
        if pct > 0:
            ups += 1
        elif pct < 0:
            downs += 1
        else:
            flats += 1
        up_lim, dn_lim = is_limit_board_strict(str(r.get("code", "")).zfill(6), pct)
        if up_lim:
            lu += 1
        if dn_lim:
            ld += 1

    lines = []
    lines.append(
        f"# 盯盘摘要 {now.strftime('%Y-%m-%d %H:%M:%S')}"
        f"（数据时点：新浪快照 ticktime {tick} 定格，共 {len(stocks)} 只"
        + (f"；缺页 {len(failed_pages)} 页（页号 {failed_pages}），覆盖以 {len(stocks)} 只为准"
           if failed_pages else "")
        + "）"
    )
    if indices:
        idx_txt = "｜".join(f"{n} {p:,.2f} {c:+.2f}%" for n, p, c in indices)
        lines.append(f"指数：{idx_txt}")
    else:
        lines.append("指数：腾讯指数拉取失败（宽度与名单核对不受影响）")
    lines.append(
        f"宽度：涨 {ups}／跌 {downs}／平 {flats}｜涨停 {lu}／跌停 {ld}"
        f"｜两市成交 {total_amount / 1e8:,.0f} 亿"
    )

    # 池内统计
    if pool:
        pool_rows = [stocks[c] for c in pool if c in stocks]
        reds = sum(1 for r in pool_rows if fnum(r.get("changepercent")) > 0)
        lines.append(
            f"池内（合格池 {len(pool)} 只，源 {pool_src}）："
            f"红盘 {reds}/{len(pool_rows)}（快照覆盖 {len(pool_rows)} 只）"
        )
        srt = sorted(pool_rows, key=lambda r: fnum(r.get("changepercent")),
                     reverse=True)
        lines.append("池内涨幅前10：")
        for r in srt[:10]:
            lines.append(
                f"- {r.get('name')} {str(r.get('code')).zfill(6)}｜"
                f"{fnum(r.get('trade')):,.2f}｜{fnum(r.get('changepercent')):+.2f}%"
            )
        lines.append("池内跌幅前10：")
        for r in srt[-10:][::-1]:
            lines.append(
                f"- {r.get('name')} {str(r.get('code')).zfill(6)}｜"
                f"{fnum(r.get('trade')):,.2f}｜{fnum(r.get('changepercent')):+.2f}%"
            )
    else:
        lines.append("池内：未找到合格池缓存（stock-screener 内无可解析的池文件），跳过池内统计")

    # 全市场涨跌前排（2026-10-22 应用户纠正补加：选股主业是扫描当下全市场
    # 形态好的个股，盯盘扫描面不能只有合格池——池外强势集群也要进视野；
    # 数据用已拉到的全市场快照现算，不新增请求）
    ranked = sorted(stocks.values(),
                    key=lambda r: fnum(r.get("changepercent")), reverse=True)

    def _mover_line(r):
        return (
            f"- {r.get('name')} {str(r.get('code')).zfill(6)}｜"
            f"{fnum(r.get('trade')):,.2f}｜{fnum(r.get('changepercent')):+.2f}%"
            f"｜额 {fnum(r.get('amount')) / 1e8:.2f} 亿"
            f"｜换手 {fnum(r.get('turnoverratio')):.2f}%"
        )

    lines.append("全市场涨幅前20：")
    for r in ranked[:20]:
        lines.append(_mover_line(r))
    lines.append("全市场跌幅前10：")
    for r in ranked[-10:][::-1]:
        lines.append(_mover_line(r))

    # 全市场宽扫描分桶（2026-11-03 用户纠正：选股要全市场筛、只剔 ST，
    # 不能只看涨幅前 20——没涨飞但资金已在动的票也要进扫描面。
    # 以下分桶全部由已拉到的全市场快照逐只现算，不新增请求。）
    def _not_limit_up(r):
        up_lim, _ = is_limit_board_strict(str(r.get("code", "")).zfill(6),
                                          fnum(r.get("changepercent")))
        return not up_lim

    lu_rows = sorted((r for r in stocks.values() if not _not_limit_up(r)),
                     key=lambda r: fnum(r.get("amount")), reverse=True)
    lines.append(f"涨停梯队（共 {len(lu_rows)} 只，按成交额前25）：")
    for r in lu_rows[:25]:
        lines.append(_mover_line(r))

    waking = sorted(
        (r for r in stocks.values()
         if 1.0 <= fnum(r.get("changepercent")) <= 7.5 and _not_limit_up(r)),
        key=lambda r: fnum(r.get("amount")), reverse=True)
    lines.append("放量走强未涨停（涨幅 1%–7.5%，按成交额前20）：")
    for r in waking[:20]:
        lines.append(_mover_line(r))

    strong_small = sorted(
        (r for r in stocks.values()
         if 3.0 <= fnum(r.get("changepercent")) < 9.8 and _not_limit_up(r)),
        key=lambda r: fnum(r.get("changepercent")), reverse=True)
    lines.append("走强未封板（涨幅 3%–9.8%，按涨幅前20，不看成交额——小成交票从这里出）：")
    for r in strong_small[:20]:
        lines.append(_mover_line(r))

    by_turnover = sorted(stocks.values(),
                         key=lambda r: fnum(r.get("turnoverratio")),
                         reverse=True)
    lines.append("换手活跃前15：")
    for r in by_turnover[:15]:
        lines.append(_mover_line(r))

    by_amount = sorted(stocks.values(),
                       key=lambda r: fnum(r.get("amount")), reverse=True)
    lines.append("成交额前15（容量核心）：")
    for r in by_amount[:15]:
        lines.append(_mover_line(r))

    # 名单核对
    lines.append(f"名单核对（{len(watchlist)} 只）：")
    if not watchlist:
        lines.append("⚠️ 名单解析失败/为空，请人工核对当日合集（盘中滚动-<日期>.md）")
    for name, code, line in watchlist:
        r = stocks.get(code)
        line_txt = f"{line:,.2f}" if line is not None else "未解析"
        if r is None:
            lines.append(f"- {name} {code}｜快照无此票｜证伪线 {line_txt}｜状态 未知")
            continue
        price = fnum(r.get("trade"))
        pct = fnum(r.get("changepercent"))
        high = fnum(r.get("high"))
        low = fnum(r.get("low"))
        amt = fnum(r.get("amount")) / 1e8
        if line is None:
            status = "证伪线未解析"
        else:
            dist = (price - line) / line * 100 if line else 0.0
            if price < line:
                status = f"🔴已破线 {dist:+.2f}%"
            elif low < line:
                status = f"⚠️盘中破线已收回 {dist:+.2f}%"
            else:
                status = f"守线 {dist:+.2f}%"
        lines.append(
            f"- {name} {code}｜{price:,.2f} {pct:+.2f}%｜高 {high:,.2f}／低 {low:,.2f}"
            f"｜额 {amt:.2f} 亿｜证伪线 {line_txt}｜{status}"
        )

    # 外围联动（A 股与韩/日/台及美股期货、A50 的跟随参照）
    ext_rows, ext_missing = ext if ext else ([], EXT_NAMES)
    lines.append("外围联动：")
    for ename, eprice, epct, edt in ext_rows:
        lines.append(
            f"- {ename}｜{eprice:,.2f}｜{epct:+.2f}%｜{_fmt_ext_time(edt, now.date())}"
        )
    if ext_missing:
        lines.append(f"未取到：{'、'.join(ext_missing)}")
    return "\n".join(lines) + "\n"


def write_out(text):
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    with open(OUT_PATH, "w", encoding="utf-8") as fh:
        fh.write(text)
    sys.stdout.write(text)


def main():
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=3) as ex:
        fut_idx = ex.submit(fetch_indices)  # 与快照并行，藏住腾讯的慢延迟
        fut_ext = ex.submit(fetch_external)  # 外围联动，内部已容错
        try:
            # 2026-11-10 修复：首跑整轮失败（新浪分页 IncompleteRead 把第 1 页
            # 重试耗尽后整轮抛错）时，脚本内自动整轮重试 2 次（间隔 15/30s），
            # 不再靠执行体人工发现失败再手动重跑（今早 9:35/9:55 两趟各因此
            # 晚约 5 分钟）。
            last_err = None
            stocks = failed_pages = None
            for round_no in range(3):
                try:
                    stocks, failed_pages = fetch_snapshot()
                    if len(stocks) < MIN_STOCKS:
                        raise RuntimeError(
                            f"快照仅取到 {len(stocks)} 只（<{MIN_STOCKS}），视为整体失败"
                        )
                    break
                except Exception as e:  # noqa: BLE001
                    last_err = e
                    stocks = None
                    if round_no < 2:
                        print(f"intraday_digest 第 {round_no + 1} 轮取数失败"
                              f"（{e}），{15 * (round_no + 1)}s 后整轮重试",
                              file=sys.stderr)
                        time.sleep(15 * (round_no + 1))
            if stocks is None:
                raise RuntimeError(str(last_err))
        except Exception as e:  # noqa: BLE001
            now = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
            write_out(f"# 盯盘摘要 拉取失败 {now}：{e}\n")
            print(f"intraday_digest 失败: {e}", file=sys.stderr)
            return 1
        indices = fut_idx.result()
        try:
            ext = fut_ext.result()
        except Exception:  # noqa: BLE001
            ext = ([], EXT_NAMES)
    pool, pool_src = find_pool()
    watchlist = parse_watchlist(stocks)
    write_out(build_digest(stocks, failed_pages, indices, pool, pool_src,
                           watchlist, ext))
    return 0


if __name__ == "__main__":
    sys.exit(main())
