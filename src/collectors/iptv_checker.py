#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
iptv_checker.py —— IPTV 直播源聚合 + 异步并发测活 + 过滤输出
================================================================================
参考 upleung/IPTV-M3U-Claw 的做法，用 asyncio + aiohttp 并发检测，
但增加了「首包读取验证」：只返回 HTTP 200 但没有任何数据的假活源会被剔除。

流程：
  1. 并发拉取 SOURCE_URLS 里的日更 m3u 源
  2. 解析 #EXTINF / URL，按 URL 去重
  3. aiohttp 并发测活（并发数、超时可配），记录响应延迟
  4. 按频道名保留最快的有效源，输出过滤后的 m3u 到 OUTPUT_M3U
  5. 写结论文件 LOG_JSON（result / ok / count / sources 明细）

设计约定（与项目现有链路一致）：
  - 绿色勾选只代表脚本跑完；真实成败看 log/iptv.log 的 ok 字段
  - 输出路径全部来自环境变量（workflow 顶层 env 集中定义），不硬编码
  - 任一源失败不影响其他源；全部源失败时 ok=false 且不覆盖已有 m3u

依赖：aiohttp（workflow 里 pip install）
用法：python3 src/collectors/iptv_checker.py
"""

import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

from iptv_category import categorize

try:
    import aiohttp
except ImportError:
    print("缺少依赖：请先 pip install aiohttp", file=sys.stderr)
    sys.exit(2)


# ============================ 配置区（全部可由环境变量覆盖）============================

# 仓库根目录（脚本在 src/collectors/ 下，向上退两级到仓库根）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 输出文件路径（相对仓库根；由 workflow env 传入，与 config.php 约定一致）
OUTPUT_M3U = os.environ.get("IPTV_M3U", "data/iptv.m3u")
OUTPUT_JSON = os.environ.get("IPTV_JSON", "data/iptv.json")
LOG_JSON = os.environ.get("IPTV_LOG_JSON", "log/iptv.log")

# 订阅的日更源：优先选 30 天内仍在提交的仓库（提交停更的源不收）
# 每个源带名字，写进结论文件方便看哪个源挂了
DEFAULT_SOURCES = [
    ("YueChan-ipv4", "https://raw.githubusercontent.com/YueChan/Live/main/GNTV.m3u"),
    ("suxuang-ipv4", "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u"),
    ("suxuang-ipv6", "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv6.m3u"),
    ("fanmingming-ipv6", "https://live.fanmingming.com/tv/m3u/ipv6.m3u"),
    ("fanmingming-ipv4", "https://live.fanmingming.com/tv/m3u/itv.m3u"),
    ("vbskycn-ipv4", "https://live.zhoujie218.top/tv/iptv4.m3u"),
    ("vbskycn-ipv6", "https://live.zhoujie218.top/tv/iptv6.m3u"),
    ("YanG-1989", "https://raw.githubusercontent.com/YanG-1989/m3u/main/Gather.m3u"),
]

# 环境变量可覆盖源列表：每行一个 "名称=URL"
source_override = os.environ.get("IPTV_SOURCES", "").strip()
if source_override:
    SOURCE_URLS = []
    for line in source_override.splitlines():
        if "=" in line:
            name, url = line.split("=", 1)
            SOURCE_URLS.append((name.strip(), url.strip()))
else:
    SOURCE_URLS = DEFAULT_SOURCES

CONCURRENCY = int(os.environ.get("IPTV_CONCURRENCY", "200"))  # 并发测活数
TIMEOUT = float(os.environ.get("IPTV_TIMEOUT", "6"))          # 单个流超时（秒）
FETCH_TIMEOUT = 20                                            # 拉取源列表超时（秒）
PROBE_BYTES = 2048                                            # 首包读取字节数（需覆盖多个 TS 包做校验）
MAX_STREAMS = int(os.environ.get("IPTV_MAX_STREAMS", "3000")) # 最多检测多少条流，防止失控
EPG_URL = os.environ.get("IPTV_EPG_URL", "https://dl.51zmt.top/dl/e.xml")

# 内容特征校验：PHP 中转地址可能返回 302 / 直吐 TS / HLS 列表 / HTML 错误页，
# 单看 status==200 + 有字节无法区分，必须看首包到底是什么。
DEEP_PROBE_HLS = os.environ.get("IPTV_DEEP_PROBE_HLS", "1") == "1"  # HLS 是否二次探测分片
TS_PACKET_SIZE = 188                                          # MPEG-TS 固定包长

# 北京时间（Actions runner 是 UTC，结论里写清时区）
TZ = timezone(timedelta(hours=8))


# ============================ 工具函数 ============================

def log(msg):
    print("[%s] %s" % (datetime.now(TZ).strftime("%H:%M:%S"), msg), flush=True)


def abs_path(rel):
    """把仓库相对路径转成绝对路径；已经是绝对路径则原样返回。"""
    return rel if os.path.isabs(rel) else os.path.join(BASE_DIR, rel)


def ensure_dir(path):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def attr(line, key):
    """从 #EXTINF 行里取 tvg-name / group-title / tvg-logo 等属性值。"""
    m = re.search(key + r'="([^"]*)"', line)
    return m.group(1) if m else ""


def parse_m3u(text, source_name):
    """解析 M3U 文本，返回频道列表；每项保留原始 EXTINF 行以便原样输出。"""
    channels = []
    extinf = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            extinf = line
        elif line.startswith("http://") or line.startswith("https://"):
            if extinf:
                display = extinf.split(",", 1)[-1].strip()
                channels.append({
                    "name": display or attr(extinf, "tvg-name"),
                    "tvg_name": attr(extinf, "tvg-name"),
                    "tvg_id": attr(extinf, "tvg-id"),
                    "tvg_logo": attr(extinf, "tvg-logo"),
                    "group": attr(extinf, "group-title"),
                    "extinf": extinf,
                    "url": line,
                    "source": source_name,
                    "delay": None,
                    "valid": False,
                })
                extinf = None
    return channels


async def fetch_source(session, name, url):
    """并发拉取一个源；返回 (name, url, text, err)。失败返回空文本+错误说明。"""
    try:
        timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
        async with session.get(url, timeout=timeout) as resp:
            if resp.status == 200:
                text = await resp.text(errors="ignore")
                log("源 %s 拉取成功：%d 字节" % (name, len(text)))
                return name, url, text, ""
            return name, url, "", "HTTP %d" % resp.status
    except Exception as e:
        return name, url, "", "%s: %s" % (type(e).__name__, str(e)[:120])


# HTML / 错误页的文本特征（出现在首包里就判为假活）
HTML_MARKERS = (
    b"<!doctype", b"<html", b"<head", b"<body", b"<title", b"<script",
    b"cloudflare", b"just a moment", b"403 forbidden", b"404 not found",
    b"access denied", b"service unavailable", b"\xe6\x9c\x8d\xe5\x8a\xa1",  # "服务"
)


def classify_chunk(chunk, content_type):
    """
    根据首包字节 + Content-Type 判断响应到底是不是可播的视频流。
    返回 (is_media, kind, note)。
      - is_media: 是否可以作为有效播放源
      - kind: ts / hls / video / html / text / empty / unknown
    关键：不看入口是不是 .php，只看最终吐出来的字节是什么。
    """
    if not chunk:
        return False, "empty", "无字节"

    ctype = (content_type or "").lower()
    head = chunk[:512].lower()

    # 1. HTML / 错误页：无论 HTTP 状态是不是 200，一律剔除
    if b"<!doctype" in head or b"<html" in head or any(m in head for m in HTML_MARKERS):
        return False, "html", "HTML/拦截页"

    # 2. HLS 播放列表（m3u8）：本身是文本，但里面是真实分片地址，属于可播源
    stripped = chunk.lstrip()
    if stripped.startswith(b"#extm3u") or "mpegurl" in ctype:
        return True, "hls", "HLS列表"

    # 3. MPEG-TS：首字节必须是 0x47 同步字节，且每隔 188 字节仍为 0x47。
    #    PHP 反代出来的 TS 也满足这个特征；单字节 0x47 可能是巧合，故校验多个包。
    if chunk[0] == 0x47:
        syncs = sum(
            1 for off in range(0, len(chunk) - TS_PACKET_SIZE + 1, TS_PACKET_SIZE)
            if chunk[off] == 0x47
        )
        total = len(range(0, len(chunk) - TS_PACKET_SIZE + 1, TS_PACKET_SIZE))
        if total == 0 or syncs / max(total, 1) >= 0.5:
            return True, "ts", "TS流(%d/%d同步)" % (syncs, max(total, 1))

    # 4. 其他视频封装（flv / mp4 等）：按 Content-Type 放行
    if ctype.startswith("video/") or "octet-stream" in ctype:
        # 排除披着 video 头的 HTML
        if b"<" not in chunk[:16]:
            return True, "video", "视频流(%s)" % ctype.split(";")[0]

    # 5. 纯文本但不含 m3u8 头（如 "ok"、"null"、报错文字）——不可播
    try:
        chunk[:256].decode("utf-8")
        is_text = all(b < 0x80 or b in (9, 10, 13) for b in chunk[:64])
        if is_text:
            return False, "text", "纯文本非播放列表"
    except UnicodeDecodeError:
        pass

    return False, "unknown", "未知二进制(%s)" % (ctype.split(";")[0] or "无类型")


async def read_head(resp, nbytes, timeout):
    """读取首包，兼容 Content-Length 很小的情况。"""
    return await asyncio.wait_for(resp.content.read(nbytes), timeout=timeout)


async def probe(session, ch, sem):
    """
    并发测活：GET 入口地址（aiohttp 默认跟随 302 到终点），读首包做内容特征校验。
    - 不假设 PHP 一定是转发：可能是 302 → TS、直吐 TS、HLS 列表，也可能是 HTML 错误页
    - 关键判定依据是「跟随跳转后最终返回的字节」，而不是入口 URL 的形态或 HTTP 状态
    - 输出时仍写回原始入口 URL（resp.url 可能是带签名的临时地址，不能写进 m3u）
    """
    async with sem:
        start = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=TIMEOUT)
            async with session.get(ch["url"], timeout=timeout) as resp:
                if resp.status != 200:
                    ch["kind"] = "http_%d" % resp.status
                    return ch
                chunk = await read_head(resp, PROBE_BYTES, TIMEOUT)
                is_media, kind, note = classify_chunk(
                    chunk, resp.headers.get("Content-Type", ""))
                ch["kind"] = kind
                ch["note"] = note
                ch["ctype"] = resp.headers.get("Content-Type", "").split(";")[0]
                ch["bytes"] = len(chunk)
                if not is_media:
                    return ch

                # HLS 二次探测：确认列表里的分片是真流，防止"假 m3u8"骗过检测
                if kind == "hls" and DEEP_PROBE_HLS:
                    text = chunk.decode("utf-8", "ignore")
                    seg = next(
                        (ln.strip() for ln in text.splitlines()
                         if ln.strip() and not ln.strip().startswith("#")),
                        None,
                    )
                    if not seg:
                        ch["kind"] = "hls_empty"
                        return ch
                    seg_url = urljoin(str(resp.url), seg)
                    seg_ok = await probe_segment(session, seg_url)
                    if not seg_ok:
                        ch["kind"] = "hls_dead"
                        ch["note"] = "HLS分片不可播"
                        return ch

                ch["valid"] = True
                ch["delay"] = round(time.monotonic() - start, 3)
        except Exception as e:
            ch["kind"] = "err_" + type(e).__name__
        return ch


async def probe_segment(session, url):
    """探测 HLS 列表中的首个分片是否为可播的 TS/视频流。"""
    try:
        timeout = aiohttp.ClientTimeout(total=TIMEOUT)
        async with session.get(url, timeout=timeout) as resp:
            if resp.status != 200:
                return False
            chunk = await read_head(resp, PROBE_BYTES, TIMEOUT)
            is_media, _, _ = classify_chunk(chunk, resp.headers.get("Content-Type", ""))
            return is_media
    except Exception:
        return False


def standardize_group(ch):
    """按频道名智能分组（参考 Claw 的做法），原 group 合理时保留。"""
    name = (ch["name"] or ch["tvg_name"]).upper()
    if "CCTV" in name or "央视" in name:
        return "央视频道"
    if "卫视" in name:
        return "卫视频道"
    if any(k in name for k in ("体育", "SPORT", "ESPN")):
        return "体育频道"
    if any(k in name for k in ("电影", "影院", "CINEMA", "剧场")):
        return "影视频道"
    if any(k in name for k in ("新闻", "NEWS", "资讯")):
        return "新闻频道"
    if any(k in name for k in ("少儿", "卡通", "儿童", "动画")):
        return "少儿频道"
    return ch["group"] or "其他频道"


def build_m3u(channels):
    """生成标准 M3U 文本，带 EPG 头。输出按 group + name 排序，保证每日 diff 稳定。"""
    lines = ['#EXTM3U x-tvg-url="%s"' % EPG_URL]
    for ch in sorted(channels, key=lambda c: (standardize_group(c), c["name"])):
        name = ch["name"]
        tvg_name = ch["tvg_name"] or name
        tvg_id = ch["tvg_id"] or tvg_name
        logo = ch["tvg_logo"]
        group = standardize_group(ch)
        # 重建 EXTINF 行，统一分组；保留 tvg-logo（如有）
        extinf = '#EXTINF:-1 tvg-id="%s" tvg-name="%s" group-title="%s"' % (
            tvg_id, tvg_name, group)
        if logo:
            extinf += ' tvg-logo="%s"' % logo
        extinf += ",%s" % name
        lines.extend([extinf, ch["url"]])
    return "\n".join(lines) + "\n"


def build_json(channels, ok_sources, valid_count, elapsed, kind_stats=None):
    """
    生成分类 JSON（data/iptv.json）：
      - 地区优先，识别不出地区按类型兜底（见 iptv_category.categorize）
      - groups 按「地区组在前、类型组在后」排列，组内按频道名排序，保证每日 diff 稳定
      - 每个频道保留 url / 名称 / logo / tvg-id / 来源 / 响应类型 / 延迟，前端可直接用
    """
    grouped = {}
    for ch in channels:
        kind, name = categorize(ch["name"] or ch["tvg_name"], ch["group"])
        key = kind + "|" + name
        grouped.setdefault(key, {
            "category": kind,
            "name": name,
            "channels": [],
        })
        grouped[key]["channels"].append({
            "name": ch["name"],
            "tvg_id": ch["tvg_id"] or ch["tvg_name"] or ch["name"],
            "tvg_name": ch["tvg_name"] or ch["name"],
            "logo": ch["tvg_logo"],
            "group": standardize_group(ch),   # 保留上游原始分组，供参考
            "url": ch["url"],
            "source": ch["source"],
            "type": ch.get("kind", ""),        # ts / hls / video（内容特征判定结果）
            "delay": ch.get("delay"),
        })

    def sort_key(item):
        # 地区组在前，类型组在后；组内按分类名，保证稳定
        category, gname = item[1]["category"], item[1]["name"]
        return (0 if category == "地区" else 1, gname)

    groups = []
    for _, g in sorted(grouped.items(), key=sort_key):
        g["channels"].sort(key=lambda c: c["name"])
        g["count"] = len(g["channels"])
        groups.append(g)

    region_groups = sum(1 for g in groups if g["category"] == "地区")
    genre_groups = len(groups) - region_groups
    return {
        "result": "FETCHED",
        "ok": True,
        "at": datetime.now(TZ).isoformat(timespec="seconds"),
        "total": valid_count,
        "count": len(channels),
        "elapsed": round(elapsed, 1),
        "group_count": len(groups),
        "region_groups": region_groups,
        "genre_groups": genre_groups,
        "epg": EPG_URL,
        "sources_ok": ok_sources,
        "kind_stats": kind_stats or {},
        "groups": groups,
    }


def write_result(ok, result, message, sources, total, valid, kept, elapsed,
                 kind_stats=None, rejected=None):
    """写结论文件（绿色勾只代表脚本跑完，真实成败看这里的 ok）。"""
    data = {
        "result": result,
        "ok": ok,
        "at": datetime.now(TZ).isoformat(timespec="seconds"),
        "message": message,
        "total": total,          # 去重后待检测流数
        "valid": valid,          # 测活通过数
        "count": kept,           # 最终写入 m3u 的频道数
        "elapsed": round(elapsed, 1),
        "sources": sources,
        "kind_stats": kind_stats or {},   # 按响应类型统计（ts/hls/html/text/...）
        "rejected": rejected or [],       # 被剔除样本，含入口URL+原因，方便复核假活
    }
    path = abs_path(LOG_JSON)
    ensure_dir(path)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    log("结论已写入 %s：%s / ok=%s / 频道 %d" % (LOG_JSON, result, ok, kept))


# ============================ 主流程 ============================

async def main():
    t0 = time.monotonic()
    # trust_env=True 让 aiohttp 遵循 HTTP_PROXY 环境变量（本地调试有用；Actions 无代理不受影响）
    connector = aiohttp.TCPConnector(limit=CONCURRENCY, ssl=False)
    async with aiohttp.ClientSession(connector=connector, trust_env=True) as session:
        # 1. 并发拉取所有源
        log("开始拉取 %d 个订阅源..." % len(SOURCE_URLS))
        fetched = await asyncio.gather(
            *(fetch_source(session, n, u) for n, u in SOURCE_URLS)
        )

        source_details = []
        all_channels = []
        for name, url, text, err in fetched:
            if text:
                chs = parse_m3u(text, name)
                source_details.append({"name": name, "ok": True, "channels": len(chs)})
                all_channels.extend(chs)
            else:
                log("源 %s 失败：%s" % (name, err))
                source_details.append({"name": name, "ok": False, "error": err})

        ok_sources = sum(1 for s in source_details if s["ok"])
        if ok_sources == 0:
            msg = "所有订阅源拉取失败，保留原有 m3u 不覆盖"
            log(msg)
            write_result(False, "ERROR", msg, source_details, 0, 0, 0, time.monotonic() - t0)
            return 1

        # 2. 按 URL 去重（同一 URL 只测一次）
        seen = set()
        unique = []
        for ch in all_channels:
            if ch["url"] not in seen:
                seen.add(ch["url"])
                unique.append(ch)
        if len(unique) > MAX_STREAMS:
            log("流数量 %d 超过上限 %d，截断" % (len(unique), MAX_STREAMS))
            unique = unique[:MAX_STREAMS]
        log("去重后待检测流：%d 条，并发 %d，超时 %ss" % (len(unique), CONCURRENCY, TIMEOUT))

        # 3. 并发测活
        sem = asyncio.Semaphore(CONCURRENCY)
        checked = await asyncio.gather(*(probe(session, ch, sem) for ch in unique))
        valid = [ch for ch in checked if ch["valid"]]
        log("测活通过：%d / %d" % (len(valid), len(unique)))

        # 响应类型分布 + 被剔除样本（重点记录 html/text 这类假活）
        kind_stats = {}
        rejected = []
        for ch in checked:
            k = ch.get("kind", "unknown")
            kind_stats[k] = kind_stats.get(k, 0) + 1
            if not ch["valid"] and k in ("html", "text", "hls_dead", "hls_empty"):
                rejected.append({
                    "name": ch["name"],
                    "url": ch["url"],
                    "kind": k,
                    "note": ch.get("note", ""),
                })
        log("响应类型分布：%s" % json.dumps(kind_stats, ensure_ascii=False))
        log("剔除假活样本：%d 条（html/text/失效HLS）" % len(rejected))

        if not valid:
            msg = "测活全部失败（可能是网络/地区限制），保留原有 m3u 不覆盖"
            log(msg)
            write_result(False, "ERROR", msg, source_details, len(unique), 0, 0,
                         time.monotonic() - t0, kind_stats, rejected[:30])
            return 1

        # 4. 按频道名保留最快源
        best = {}
        for ch in valid:
            key = (ch["name"] or ch["tvg_name"]).strip().lower()
            if key not in best or (ch["delay"] or 99) < (best[key]["delay"] or 99):
                best[key] = ch
        kept = list(best.values())
        log("按频道名优选后：%d 个频道" % len(kept))

        # 5. 写分类 JSON（主交付）+ m3u（兼容现有 VLC 用法）+ 结论
        elapsed = time.monotonic() - t0
        out_json = abs_path(OUTPUT_JSON)
        ensure_dir(out_json)
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(build_json(kept, ok_sources, len(valid), elapsed, kind_stats),
                      f, ensure_ascii=False, indent=2)
            f.write("\n")
        log("已写入 %s（分类 JSON）" % OUTPUT_JSON)

        # m3u 继续生成：VLC 等播放器仍要用，JSON 给前端/程序用，两者互补
        out = abs_path(OUTPUT_M3U)
        ensure_dir(out)
        with open(out, "w", encoding="utf-8") as f:
            f.write(build_m3u(kept))
        log("已写入 %s（兼容 VLC）" % OUTPUT_M3U)

        msg = "成功：%d 个源可用，%d 条流通过测活，输出 %d 个频道" % (
            ok_sources, len(valid), len(kept))
        write_result(True, "FETCHED", msg, source_details,
                     len(unique), len(valid), len(kept), time.monotonic() - t0,
                     kind_stats, rejected[:30])
        return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        # 顶层兜底：脚本崩溃也写结论文件，避免只有绿色勾没有结论
        try:
            write_result(False, "ERROR", "脚本异常：%s: %s" % (type(e).__name__, str(e)[:200]),
                         [], 0, 0, 0, 0)
        except Exception:
            pass
        raise
