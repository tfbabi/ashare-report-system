#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
统一抓取层 fetch_gateway（运维1，2026-11-08 建）——全舰队共用的 HTTP 抓取入口。

为什么建：此前每个脚本各自限速、各自重试——五个脚本同时跑，每个都以为自己
并发/间隔合规，加起来源站看到的总量早就超标；同一份数据也被多趟任务重复拉。
本模块把三件事收拢到一个入口：TTL 磁盘缓存 + 跨进程全局限速 + 失败退避。

用法（其他脚本 import）：
    import sys; sys.path.insert(0, '~/workspace/quant-tools')
    from fetch_gateway import fetch, fetch_text, fetch_json, stats

    raw  = fetch('https://qt.gtimg.cn/q=sz000001', ttl=240)                 # bytes
    txt  = fetch_text(url, ttl=300, encoding='gbk')                          # str
    js   = fetch_json(url, ttl=3600, params={'a': '1'})                      # dict/list
    txt  = fetch(url, method='POST', data={'Day': '2026-11-06'}, ttl=60)     # POST 表单

参数：
    url        完整 URL（params 会拼到 query string）
    host       限速分组：不给则按 URL 域名自动归类（gtimg→tencent、eastmoney→
               eastmoney、sina→sina、其余→default）；也可直接给分组名强制指定
    ttl        缓存有效期（秒）；0＝不读缓存、每次真拉（仍受全局限速约束）
    method     'GET'（默认）/ 'POST'；data 为 dict 时自动表单编码
    params     dict，拼到 URL
    headers    追加/覆盖请求头（默认带浏览器 UA）
    timeout    单次请求超时（秒，默认 25）
    encoding   给了则把响应 bytes 按此编码解码返回 str（如腾讯/新浪行情用 'gbk'）
    retries    失败重试次数（默认 3，退避 2/5/10 秒）
    _return_meta=True 时返回 (data, meta)，meta 含 from_cache/slot_ts/start_ts/
               fetched_at/status，供调试与验收

机制：
1. TTL 磁盘缓存：目录 ~/workspace/market-data/cache_fetch/，键＝method+url+
   params+data 的 sha256；<key>.body 存原始字节、<key>.json 存元数据
   （来源 URL、抓取时间戳、HTTP 状态）。ttl 内同键只真拉一次；写入用
   临时文件＋rename 原子落盘。同一键并发未命中时有 per-key 文件锁，
   后到进程等锁后复查缓存——同请求跨进程也只真拉一次。
2. 全局限速：状态文件 _ratelimit.json ＋ flock 文件锁实现「最小间隔预约」：
   任一进程真拉前先在锁内预约下一个时间槽（间隔按 host 配置，见
   HOST_INTERVAL），出锁后睡到槽位再发请求。多进程并发时槽位依次排开，
   总量受控，不是每进程各算各的。缓存命中不占槽位。
   默认间隔：tencent 0.15s、eastmoney 0.35s（另加 0–0.2s 随机抖动）、
   sina 0.2s、default 0.3s；在 HOST_INTERVAL 里可改。
3. 失败退避：HTTP 429/5xx、断连、超时按 2/5/10 秒递增重试（retries 次），
   其余 4xx 立即抛错；用尽后抛 FetchError，并把错误记入 _stats.json 的
   last_errors（保留最近 10 条）。
4. 统计：_stats.json 累计 hits（缓存命中）/misses/real_fetches（成功真拉）/
   http_attempts（含重试）/errors；stats() 函数或命令行查看：
       python3 fetch_gateway.py stats
       python3 fetch_gateway.py clear-cache   # 清空缓存（不动统计）

代理：urllib 默认 opener 自动读取环境变量 http_proxy/https_proxy，与
market_data.py 等现有脚本同口径，无需额外配置。

注意：缓存键不含 headers（除非影响响应内容，个别接口如需按头分键，
把区分参数放进 params）。缓存目录可安全删除，删后自动重建、只是冷启动。
"""
import fcntl
import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

CACHE_DIR = os.path.expanduser('~/workspace/market-data/cache_fetch')
os.makedirs(CACHE_DIR, exist_ok=True)
_LOCK_FILE = os.path.join(CACHE_DIR, '_gateway.lock')
_RL_FILE = os.path.join(CACHE_DIR, '_ratelimit.json')
_STATS_FILE = os.path.join(CACHE_DIR, '_stats.json')

DEFAULT_UA = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36'

# host 分组：最小间隔秒 + 随机抖动上限秒（间隔 = base + uniform(0, jitter)）
HOST_INTERVAL = {
    'tencent':   (0.15, 0.03),
    'eastmoney': (0.35, 0.20),
    'sina':      (0.20, 0.05),
    'default':   (0.30, 0.05),
}
_DOMAIN_MAP = (('gtimg', 'tencent'), ('eastmoney', 'eastmoney'), ('sina', 'sina'))
BACKOFF = (2, 5, 10)  # 重试前等待秒数（第 i 次重试用第 i 个，超出用最后一个）


class FetchError(Exception):
    pass


def _host_key(url, host=None):
    if host:
        return host if host in HOST_INTERVAL else host  # 允许自定义分组名
    h = urllib.parse.urlparse(url).hostname or ''
    for frag, key in _DOMAIN_MAP:
        if frag in h:
            return key
    return 'default'


class _FileLock:
    """flock 独占锁（跨进程）。"""
    def __init__(self, path):
        self.path = path
        self.f = None

    def __enter__(self):
        self.f = open(self.path, 'a+')
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()
        return False


def _read_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _write_json_atomic(path, obj):
    tmp = '%s.tmp.%d' % (path, os.getpid())
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def _acquire_slot(host_key):
    """在全局锁内预约下一个请求时间槽，返回槽位时间戳；调用方睡到该时刻。"""
    base, jitter = HOST_INTERVAL.get(host_key, HOST_INTERVAL['default'])
    with _FileLock(_LOCK_FILE):
        st = _read_json(_RL_FILE, {})
        now = time.time()
        last = float(st.get(host_key, 0))
        slot = max(now, last)
        st[host_key] = slot + base + random.uniform(0, jitter)
        _write_json_atomic(_RL_FILE, st)
    return slot


def _bump_stats(**delta_and_event):
    err = delta_and_event.pop('last_error', None)
    with _FileLock(_LOCK_FILE):
        st = _read_json(_STATS_FILE, {})
        for k, v in delta_and_event.items():
            st[k] = int(st.get(k, 0)) + int(v)
        if err:
            lst = st.get('last_errors', [])
            lst.append(err)
            st['last_errors'] = lst[-10:]
        _write_json_atomic(_STATS_FILE, st)


def stats():
    """返回累计统计：hits/misses/real_fetches/http_attempts/errors/last_errors。"""
    return _read_json(_STATS_FILE, {'hits': 0, 'misses': 0, 'real_fetches': 0,
                                    'http_attempts': 0, 'errors': 0, 'last_errors': []})


def _cache_key(url, method, params, data_bytes):
    parts = [method.upper(), url]
    if params:
        parts.append(urllib.parse.urlencode(sorted(params.items())))
    if data_bytes:
        parts.append(hashlib.sha256(data_bytes).hexdigest())
    return hashlib.sha256('\n'.join(parts).encode('utf-8')).hexdigest()[:32]


def _cache_paths(key):
    return (os.path.join(CACHE_DIR, key + '.body'),
            os.path.join(CACHE_DIR, key + '.json'))


def _cache_read(key, ttl):
    """命中且未过期返回 (body_bytes, meta)，否则 None。"""
    body_p, meta_p = _cache_paths(key)
    meta = _read_json(meta_p, None)
    if not meta or not os.path.exists(body_p):
        return None
    if time.time() - float(meta.get('fetched_at', 0)) > ttl:
        return None
    try:
        with open(body_p, 'rb') as f:
            return f.read(), meta
    except Exception:
        return None


def _cache_write(key, url, method, status, body):
    body_p, meta_p = _cache_paths(key)
    tmp = '%s.tmp.%d' % (body_p, os.getpid())
    with open(tmp, 'wb') as f:
        f.write(body)
    os.replace(tmp, body_p)
    meta = {'url': url, 'method': method, 'status': status,
            'fetched_at': time.time(), 'bytes': len(body)}
    _write_json_atomic(meta_p, meta)
    return meta


def _real_fetch(url, method, data_bytes, headers, timeout, retries, host_key):
    """带全局限速预约＋退避重试的真拉。返回 (body, status, slot_ts, start_ts)。"""
    last_err = None
    for attempt in range(retries + 1):
        slot = _acquire_slot(host_key)
        wait = slot - time.time()
        if wait > 0:
            time.sleep(wait)
        start = time.time()
        _bump_stats(http_attempts=1)
        try:
            req = urllib.request.Request(url, data=data_bytes,
                                         method=method, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                return body, resp.status, slot, start
        except urllib.error.HTTPError as e:
            last_err = 'HTTP %d %s' % (e.code, url[:120])
            if not (e.code == 429 or e.code >= 500):
                _bump_stats(errors=1, last_error=last_err)
                raise FetchError(last_err)
        except Exception as e:  # 断连/超时/代理错误等一律退避重试
            last_err = '%s: %s (%s)' % (type(e).__name__, e, url[:120])
        if attempt < retries:
            time.sleep(BACKOFF[min(attempt, len(BACKOFF) - 1)])
    _bump_stats(errors=1, last_error=last_err)
    raise FetchError('重试 %d 次仍失败：%s' % (retries, last_err))


def fetch(url, host=None, ttl=0, method='GET', params=None, data=None,
          headers=None, timeout=25, encoding=None, retries=3, _return_meta=False):
    """统一抓取入口。见模块 docstring。默认返回 bytes；给了 encoding 返回 str。"""
    if params:
        url = url + ('&' if '?' in url else '?') + urllib.parse.urlencode(params)
    data_bytes = None
    if data is not None:
        data_bytes = (urllib.parse.urlencode(data).encode('utf-8')
                      if isinstance(data, dict) else data)
        if method == 'GET':
            method = 'POST'
    hdrs = {'User-Agent': DEFAULT_UA}
    if headers:
        hdrs.update(headers)
    host_key = _host_key(url, host)
    key = _cache_key(url, method, None, data_bytes)  # params 已拼入 url

    meta = None
    body = None
    if ttl and ttl > 0:
        hit = _cache_read(key, ttl)
        if hit:
            body, m = hit
            _bump_stats(hits=1)
            meta = {'from_cache': True, 'fetched_at': m.get('fetched_at'),
                    'status': m.get('status')}
    if body is None:
        if ttl and ttl > 0:
            # per-key 锁：同键并发未命中只真拉一次，后到者复查缓存
            with _FileLock(os.path.join(CACHE_DIR, key + '.lock')):
                hit = _cache_read(key, ttl)
                if hit:
                    body, m = hit
                    _bump_stats(hits=1)
                    meta = {'from_cache': True, 'fetched_at': m.get('fetched_at'),
                            'status': m.get('status')}
                else:
                    _bump_stats(misses=1)
                    body, status, slot, start = _real_fetch(
                        url, method, data_bytes, hdrs, timeout, retries, host_key)
                    _bump_stats(real_fetches=1)
                    m = _cache_write(key, url, method, status, body)
                    meta = {'from_cache': False, 'slot_ts': slot, 'start_ts': start,
                            'fetched_at': m['fetched_at'], 'status': status}
        else:
            _bump_stats(misses=1)
            body, status, slot, start = _real_fetch(
                url, method, data_bytes, hdrs, timeout, retries, host_key)
            _bump_stats(real_fetches=1)
            meta = {'from_cache': False, 'slot_ts': slot, 'start_ts': start,
                    'fetched_at': time.time(), 'status': status}

    out = body.decode(encoding, errors='replace') if encoding else body
    return (out, meta) if _return_meta else out


def fetch_text(url, **kw):
    kw.setdefault('encoding', 'utf-8')
    return fetch(url, **kw)


def fetch_json(url, **kw):
    meta_mode = kw.pop('_return_meta', False)
    kw.setdefault('encoding', 'utf-8')
    if meta_mode:
        txt, meta = fetch(url, _return_meta=True, **kw)
        return json.loads(txt), meta
    return json.loads(fetch(url, **kw))


def clear_cache():
    n = 0
    for name in os.listdir(CACHE_DIR):
        if name.endswith(('.body', '.json', '.lock')) and not name.startswith('_'):
            os.remove(os.path.join(CACHE_DIR, name))
            n += 1
    return n


if __name__ == '__main__':
    import sys
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'stats'
    if cmd == 'stats':
        print(json.dumps(stats(), ensure_ascii=False, indent=2))
    elif cmd == 'clear-cache':
        print('已清缓存文件 %d 个' % clear_cache())
    else:
        print('用法: fetch_gateway.py [stats|clear-cache]')
        sys.exit(1)
