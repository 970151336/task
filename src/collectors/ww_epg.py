#!/usr/bin/env python3
"""同步万维节目单（epg.wwwsta.com）到同源静态文件 data/ww_epg.json。

万维不开放 CORS，浏览器无法直连；这里每日低频拉取一次全量 XMLTV，
只保留北京时间「今天 + 明天」的节目，转成紧凑 JSON 供播放器优先读取。
节目单仅供个人查阅，来源为 https://epg.wwwsta.com，不提供任何播放服务。

输出格式：
{
  "updated": "2026-12-31 06:40 +0800",
  "source": "https://epg.wwwsta.com",
  "days": ["20261231", "20270101"],
  "n2i": { "<归一化频道名>": "<正式频道 ID>" },
  "id2name": { "<正式频道 ID>": "<显示名>" },
  "progs": { "<正式频道 ID>": [[start_ms, end_ms, title], ...] }
}
"""
import gzip
import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

WW_XMLTV = os.environ.get("WW_XMLTV", "https://epg.wwwsta.com/download/e.xml.gz")
OUTPUT = os.environ.get("WW_EPG_OUT", "data/ww_epg.json")
TZ = timezone(timedelta(hours=8))
NORM_RE = re.compile(r"[\s\-_·・:：,，.。()（）\[\]【】]")
SUFFIX_RE = re.compile(r"(?:高清|hd|超清|频道|台)$")
TIME_RE = re.compile(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\s*([+\-])(\d{2})(\d{2})$")
UA = "Mozilla/5.0 (compatible; EPG-Reader/1.0; personal use)"


def norm_name(s):
    """与播放器 normName 的轻量归一化保持一致（繁转简由前端 OpenCC 处理）。"""
    s = NORM_RE.sub("", (s or "").lower())
    return SUFFIX_RE.sub("", s)


def xmltv_ts(s):
    m = TIME_RE.match(s or "")
    if not m:
        return 0
    y, mo, d, h, mi, sec, sign, oh, om = m.groups()
    off = (int(oh) * 60 + int(om)) * (1 if sign == "+" else -1)
    dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec), tzinfo=timezone.utc)
    return int((dt - timedelta(minutes=off)).timestamp() * 1000)


def fetch_bytes(url, retries=3):
    if os.path.isfile(url):
        with open(url, "rb") as f:
            return f.read()
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "gzip"})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:
            last = e
            print(f"下载失败（第 {i + 1}/{retries} 次）：{e}", file=sys.stderr)
            time.sleep(2 * (i + 1))
    raise last


def main():
    now = datetime.now(TZ)
    day0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    day1 = day0 + timedelta(days=1)
    day2 = day0 + timedelta(days=2)
    start_min = int(day0.timestamp() * 1000)
    end_max = int(day2.timestamp() * 1000)
    days = [day0.strftime("%Y%m%d"), day1.strftime("%Y%m%d")]

    raw = fetch_bytes(WW_XMLTV)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    print(f"XMLTV 已下载并解压：{len(raw) / 1048576:.1f} MB")

    channels = {}   # cid -> {"names": [...], "icon": bool}
    progs = {}      # cid -> [[s, e, title], ...]
    fp_map = {}     # 指纹 -> 正式 cid（用于把别名频道归并到正式频道）

    # 源 XML 中存在未转义的裸 &（如 "Blippi & Friends"），标准 XML 解析器会报错，
    # 因此用容错正则分块解析，只抽取 channel / title，忽略 desc 等大字段。
    text = raw.decode("utf-8", errors="ignore")
    chan_re = re.compile(r'<channel\s+id="([^"]+)"[^>]*>([\s\S]*?)</channel>')
    prog_re = re.compile(r'<programme\s+([^>]*)>([\s\S]*?)</programme>')
    name_re = re.compile(r'<display-name[^>]*>([\s\S]*?)</display-name>')
    title_re = re.compile(r'<title[^>]*>([\s\S]*?)</title>')
    attr_cache = {}

    def get_attr(attrs, key):
        m = re.search(r'\b' + key + r'="([^"]*)"', attrs)
        return html.unescape(m.group(1)) if m else ""

    step = 8 * 1024 * 1024
    tail = ""
    for pos in range(0, len(text), step):
        buf = tail + text[pos:pos + step]
        cut = max(buf.rfind("</channel>"), buf.rfind("</programme>"))
        if cut >= 0:
            cut += len("</programme>") if buf.rfind("</programme>") > buf.rfind("</channel>") else len("</channel>")
            chunk, tail = buf[:cut], buf[cut:]
        else:
            chunk, tail = buf, ""
        for m in chan_re.finditer(chunk):
            cid = html.unescape(m.group(1))
            body = m.group(2)
            names = [html.unescape(n).strip() for n in name_re.findall(body)]
            channels[cid] = {"names": names, "icon": "<icon " in body}
        for m in prog_re.finditer(chunk):
            attrs = m.group(1)
            cid = attr_cache.get(attrs)
            if cid is None:
                cid = get_attr(attrs, "channel")
                if len(attr_cache) < 200000:
                    attr_cache[attrs] = cid
            if not cid or cid not in channels:
                continue
            s = xmltv_ts(get_attr(attrs, "start"))
            e = xmltv_ts(get_attr(attrs, "stop"))
            tm = title_re.search(m.group(2))
            title = html.unescape(tm.group(1)).strip() if tm else ""
            if s and e and title and start_min <= s < end_max:
                if cid not in progs:
                    progs[cid] = []
                progs[cid].append([s, e, title])

    # 用前 3 条节目做指纹，把别名频道（无 icon）归并到正式频道（有 icon）
    for cid, pl in progs.items():
        pl.sort(key=lambda x: x[0])
        if channels[cid]["icon"]:
            fp = tuple((x[0], x[2]) for x in pl[:3])
            if fp:
                fp_map.setdefault(fp, cid)

    aliases = {}    # 正式 cid -> set(别名)
    merged = set()
    for cid, info in channels.items():
        if info["icon"] or cid not in progs:
            continue
        fp = tuple((x[0], x[2]) for x in progs[cid][:3])
        main_cid = fp_map.get(fp)
        if not main_cid or main_cid == cid:
            continue
        aliases.setdefault(main_cid, set()).add(norm_name(cid))
        for n in info["names"]:
            aliases[main_cid].add(norm_name(n))
        merged.add(cid)

    # 每个正式频道的所有展示名与别名都作为归一化索引 key
    n2i = {}
    id2name = {}
    for cid, info in channels.items():
        if cid in merged or cid not in progs or not progs[cid]:
            continue
        name = info["names"][0] if info["names"] else cid
        id2name[cid] = name
        keys = {norm_name(cid), norm_name(name)}
        for n in info["names"]:
            keys.add(norm_name(n))
        for k in aliases.get(cid, ()):
            keys.add(k)
        for k in keys:
            if k:
                n2i.setdefault(k, cid)

    out = {
        "updated": now.strftime("%Y-%m-%d %H:%M:%S +0800"),
        "source": WW_XMLTV,
        "days": days,
        "n2i": n2i,
        "id2name": id2name,
        "progs": {cid: progs[cid] for cid in id2name},
    }
    total = sum(len(v) for v in out["progs"].values())
    os.makedirs(os.path.dirname(OUTPUT) or ".", exist_ok=True)
    tmp = OUTPUT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, OUTPUT)
    size = os.path.getsize(OUTPUT)
    print(f"已生成 {OUTPUT}：{len(id2name)} 频道 / {len(n2i)} 别名 / {total} 条节目 / {size / 1048576:.2f} MB（{days[0]}~{days[1]}）")


if __name__ == "__main__":
    main()
