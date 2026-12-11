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
  - 绿色勾选只代表脚本跑完；真实成败看 file/iptv-log.json 的 ok 字段
  - 输出路径全部来自环境变量（workflow 顶层 env 集中定义），不硬编码
  - 任一源失败不影响其他源；全部源失败时 ok=false 且不覆盖已有 m3u

依赖：aiohttp（workflow 里 pip install）
用法：python3 src/iptv_checker.py
"""

import asyncio
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

try:
    import aiohttp
except ImportError:
    print("缺少依赖：请先 pip install aiohttp", file=sys.stderr)
    sys.exit(2)


# ============================ 配置区（全部可由环境变量覆盖）============================

# 仓库根目录（脚本在 src/ 下，取上一级）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 输出文件路径（相对仓库根；由 workflow env 传入，与 config.php 约定一致）
OUTPUT_M3U = os.environ.get("IPTV_M3U", "file/iptv.m3u")
LOG_JSON = os.environ.get("IPTV_LOG_JSON", "file/iptv-log.json")

# 订阅的日更源：优先选 30 天内仍在提交的仓库（提交停更的源不收）
# 每个源带名字，写进结论文件方便看哪个源挂了
DEFAULT_SOURCES = [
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
PROBE_BYTES = 1024                                            # 首包读取字节数
MAX_STREAMS = int(os.environ.get("IPTV_MAX_STREAMS", "3000")) # 最多检测多少条流，防止失控
EPG_URL = os.environ.get("IPTV_EPG_URL", "https://epg.112114.xyz/pp.xml")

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


async def probe(session, ch, sem):
    """
    并发测活：GET 流地址并读取首包。
    - 只判断 status==200 不够（可能是空响应），必须读到实际字节才算有效
    - 用信号量控制并发，避免一次开几千连接
    """
    async with sem:
        start = time.monotonic()
        try:
            timeout = aiohttp.ClientTimeout(total=TIMEOUT)
            async with session.get(ch["url"], timeout=timeout) as resp:
                if resp.status == 200:
                    chunk = await asyncio.wait_for(
                        resp.content.read(PROBE_BYTES),
                        timeout=TIMEOUT,
                    )
                    if chunk:
                        ch["valid"] = True
                        ch["delay"] = round(time.monotonic() - start, 3)
                        ch["bytes"] = len(chunk)
        except Exception:
            pass
        return ch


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


def write_result(ok, result, message, sources, total, valid, kept, elapsed):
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

        if not valid:
            msg = "测活全部失败（可能是网络/地区限制），保留原有 m3u 不覆盖"
            log(msg)
            write_result(False, "ERROR", msg, source_details, len(unique), 0, 0,
                         time.monotonic() - t0)
            return 1

        # 4. 按频道名保留最快源
        best = {}
        for ch in valid:
            key = (ch["name"] or ch["tvg_name"]).strip().lower()
            if key not in best or (ch["delay"] or 99) < (best[key]["delay"] or 99):
                best[key] = ch
        kept = list(best.values())
        log("按频道名优选后：%d 个频道" % len(kept))

        # 5. 写 m3u 与结论
        out = abs_path(OUTPUT_M3U)
        ensure_dir(out)
        with open(out, "w", encoding="utf-8") as f:
            f.write(build_m3u(kept))
        log("已写入 %s" % OUTPUT_M3U)

        msg = "成功：%d 个源可用，%d 条流通过测活，输出 %d 个频道" % (
            ok_sources, len(valid), len(kept))
        write_result(True, "FETCHED", msg, source_details,
                     len(unique), len(valid), len(kept), time.monotonic() - t0)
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
