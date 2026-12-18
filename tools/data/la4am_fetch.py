#!/usr/bin/env python3
"""凌晨4点洛杉矶（韭研公社）当日凌晨消息汇总抓取，零token脚本。
用法: python3 la4am_fetch.py [YYYY-MM-DD]
落盘 ~/workspace/market-data/la4am-<日期>.txt，stdout 只打状态行。"""
import datetime, html, os, re, sys, urllib.request

AUTHOR = "https://www.jiuyangongshe.com/u/a58b0dc1803f43a4b95a0ce7c460b5b6"
OUTDIR = os.path.expanduser("~/workspace/market-data")

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", "replace")

def main():
    date = sys.argv[1] if len(sys.argv) > 1 else datetime.date.today().isoformat()
    page = fetch(AUTHOR)
    # 作者页 SSR: title/content/create_time/article_id 顺序出现
    items = re.findall(r'title:"([^"]*凌晨消息汇总[^"]*)".*?article_id:"([a-z0-9]+)".*?create_time:"(\d{4}-\d{2}-\d{2}) [^"]*"', page, re.S)
    # 上面顺序可能 create_time 在后；兜底按 article_id+日期邻近匹配
    target = None
    for title, aid, cdate in items:
        if cdate == date:
            target = (title, aid); break
    if not target:
        # 退路: 首个文章链接 + 其 create_time
        m = re.search(r'title:"([^"]+)",content:.*?article_id:"([a-z0-9]+)".*?create_time:"(\d{4}-\d{2}-\d{2})', page, re.S)
        if m and m.group(3) == date:
            target = (m.group(1), m.group(2))
    if not target:
        print(f"NOT_FOUND {date} 当日文章未出或结构变化")
        return 1
    title, aid = target
    art = fetch(f"https://www.jiuyangongshe.com/a/{aid}")
    m = re.findall(r'content:"(.*?)"\s*[,}]', art, re.S)
    if not m:
        print(f"NO_CONTENT {aid}")
        return 1
    raw = max(m, key=len)
    import json as _json
    try:
        raw = _json.loads('"' + raw + '"')
    except Exception:
        pass
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw, flags=re.S)
    text = re.sub(r"</(p|section|div|li|h\d|tr)>", "\n", text)
    text = re.sub(r"<br[^>]*>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    body = "\n".join(lines)[:24000]
    os.makedirs(OUTDIR, exist_ok=True)
    out = os.path.join(OUTDIR, f"la4am-{date}.txt")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(f"{title}\n来源: https://www.jiuyangongshe.com/a/{aid}\n\n{body}\n")
    print(f"OK {title} chars={len(body)} file={out}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
