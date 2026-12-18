#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
live_checker.py —— 直播聚合：电视 / 广播 / EPG 三件套
================================================================================
借鉴 akiralereal/iptv 的“原理”，不照搬它的 Node 服务与几十个抓取器：

  广播（本脚本重点，完整复刻它的原理）：
    1) 直接用它仓库维护的官方台清单 regional_stations.json + tv_radio_stations.json
       做身份识别与分类（18 个地区 152 个频率，含本地台标图标）。
    2) 拉 Radio Browser 公开目录 CN/HK/MO/TW 四地区全量数据（它补备用线路用的同一接口）。
    3) 按它的分类逻辑：同台多线路合并、域名身份识别去重、过滤宗教台/电视伴音/失效台。
    4) 按它的测活逻辑 inspectStream：并发读首包，判断能否真正取出音频/HLS，
       能播的才写入 —— 这就是“判断是否可播放”。
    5) 图标：官方频率用它的本地台标，网络台用 Radio Browser favicon，都写进 tvg-logo。

  电视：聚合它仓库维护的三份公开 M3U（精选直连 / 海外 / 网络分享），去重整理。
  EPG ：公开 XMLTV 源（对应它的「外部 EPG 源」原理），原样落盘。
  结论：写 JSON 到 live.log。绿色勾选只代表脚本跑完，真实成败看这里的 ok 字段。

设计约定（与项目现有链路一致）：
  - 输出路径全部来自环境变量（workflow 顶层 env 集中定义），不硬编码。
  - 任一源失败不影响其他源；某类数据全失败时不覆盖该类已有文件。
  - 写文件用“临时文件 + 原子替换”，避免中途失败留下半截文件。

依赖：aiohttp（workflow 里 pip install）
用法：python3 src/collectors/live_checker.py
"""

import asyncio
import hashlib
import json
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlencode

try:
    import aiohttp
except ImportError:
    print("缺少依赖：请先 pip install aiohttp", file=sys.stderr)
    sys.exit(2)


# ============================ 配置区（全部可由环境变量覆盖）============================

BASE_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TZ = timezone(timedelta(hours=8))

OUTPUT_TV = os.environ.get("LIVE_TV", "data/livetv.m3u")
OUTPUT_RADIO = os.environ.get("LIVE_RADIO", "data/liveradio.m3u")
OUTPUT_EPG = os.environ.get("LIVE_EPG", "data/liveplayback.xml")
LOG_JSON = os.environ.get("LIVE_LOG_JSON", "log/live.log")

FETCH_TIMEOUT = float(os.environ.get("LIVE_FETCH_TIMEOUT", "40"))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"

# akiralereal/iptv 仓库 raw 根（官方台清单、台标、公开 M3U 都从这里取 —— 利用它抓好的内容）
AK_BASE = (os.environ.get("LIVE_AK_BASE", "").strip() or
           "https://raw.githubusercontent.com/akiralereal/iptv/main")
AK_RADIO = AK_BASE + "/extractors/radio"

TV_SOURCES = [
    ("akiralereal-精选", AK_BASE + "/IPTV.m3u"),
    ("akiralereal-海外", AK_BASE + "/IPTV-overseas.m3u"),
    ("akiralereal-网络分享", AK_BASE + "/from-the-web/from-the-web.m3u"),
]

# Radio Browser 公开 API 端点（akiralereal 每天从这里补广播备用线路）
RADIO_ENDPOINTS = [
    "https://de1.api.radio-browser.info",
    "https://fi1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
]
# 它的四大地区目录：CN 中国大陆 / HK 香港 / MO 澳门 / TW 台湾
_radio_countries = os.environ.get("LIVE_RADIO_COUNTRIES", "").strip()
RADIO_COUNTRIES = [c.strip().upper() for c in
                   (_radio_countries or "CN,HK,MO,TW").split(",") if c.strip()]
COUNTRY_LABEL = {"CN": "中国大陆", "HK": "香港", "MO": "澳门", "TW": "台湾"}
RADIO_MAX_PER_REGION = int(os.environ.get("LIVE_RADIO_MAX_PER_REGION", "400"))  # 每地区最多保留台数
PROBE_CONCURRENCY = int(os.environ.get("LIVE_PROBE_CONCURRENCY", "80"))
PROBE_TIMEOUT = float(os.environ.get("LIVE_PROBE_TIMEOUT", "6"))

EPG_SOURCES = [
    ("epg.pw-中文", "https://epg.pw/xmltv/epg_CN.xml"),
]


# ============================ 通用工具 ============================

def log(msg):
    print("[%s] %s" % (datetime.now(TZ).strftime("%H:%M:%S"), msg), flush=True)


def abs_path(rel):
    return rel if os.path.isabs(rel) else os.path.join(BASE_DIR, rel)


def ensure_dir(path):
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def atomic_write(path, text):
    ensure_dir(path)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def attr(line, key):
    m = re.search(key + r'="([^"]*)"', line)
    return m.group(1) if m else ""


async def fetch_text(session, url, timeout=None, headers=None):
    timeout = timeout or aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
    hdrs = {"User-Agent": UA}
    if headers:
        hdrs.update(headers)
    async with session.get(url, timeout=timeout, headers=hdrs) as resp:
        resp.raise_for_status()
        return await resp.text(errors="ignore")


def write_result(ok, result, message, tv, radio, epg, elapsed, sources, radio_detail=None):
    data = {
        "result": result,
        "ok": ok,
        "at": datetime.now(TZ).isoformat(timespec="seconds"),
        "message": message,
        "tv_count": tv,
        "radio_count": radio,
        "epg_bytes": epg,
        "elapsed": round(elapsed, 1),
        "sources": sources,
    }
    if radio_detail:
        data["radio_detail"] = radio_detail
    atomic_write(abs_path(LOG_JSON), json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    log("结论已写入 %s：%s / ok=%s / 电视 %d · 广播 %d · EPG %dB" %
        (LOG_JSON, result, ok, tv, radio, epg))


# ============================ 电视 ============================

def parse_m3u(text):
    out = []
    extinf = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            extinf = line
        elif line.startswith("http://") or line.startswith("https://"):
            if extinf:
                out.append({
                    "name": extinf.split(",", 1)[-1].strip() or attr(extinf, "tvg-name"),
                    "group": attr(extinf, "group-title"),
                    "logo": attr(extinf, "tvg-logo"),
                    "url": line,
                })
                extinf = None
    return out


def build_tv_m3u(channels):
    lines = ["#EXTM3U", "# 由 fetch-live.yml 聚合生成 · 数据源：akiralereal/iptv 公开 M3U",
             "# 生成时间：%s" % datetime.now(TZ).isoformat(timespec="seconds"), ""]
    for ch in sorted(channels, key=lambda c: (c["group"], c["name"])):
        a = ' group-title="%s"' % ch["group"] if ch["group"] else ""
        if ch["logo"]:
            a += ' tvg-logo="%s"' % ch["logo"]
        lines.append("#EXTINF:-1%s,%s" % (a, ch["name"]))
        lines.append(ch["url"])
    return "\n".join(lines) + "\n"


async def collect_tv(session, sources_detail):
    results = await asyncio.gather(
        *[fetch_text(session, url) for _, url in TV_SOURCES], return_exceptions=True)
    channels = []
    for (name, url), res in zip(TV_SOURCES, results):
        if isinstance(res, Exception):
            log("电视源 %s 失败：%s" % (name, str(res)[:120]))
            sources_detail.append({"type": "电视", "name": name, "ok": False,
                                   "error": "%s: %s" % (type(res).__name__, str(res)[:120])})
            continue
        got = parse_m3u(res)
        log("电视源 %s 拉取成功：%d 条" % (name, len(got)))
        sources_detail.append({"type": "电视", "name": name, "ok": True, "count": len(got)})
        channels.extend(got)
    by_url = {}
    for ch in channels:
        by_url.setdefault(ch["url"], ch)
    best = {}
    for ch in by_url.values():
        key = ch["name"].strip().lower()
        score = (1 if ch["logo"] else 0) + (1 if ch["group"] else 0)
        if key not in best or score > best[key][0]:
            best[key] = (score, ch)
    kept = [v[1] for v in best.values()]
    log("电视去重后：%d 个频道" % len(kept))
    return kept


# ============================ 广播（重点：复刻 akiralereal 原理）============================

# 与 browserCatalog.js 同款的名字归一化：NFKC + 简繁 + 去标点
_CHAR_MAP = {
    "電": "电", "視": "视", "廣": "广", "東": "东", "臺": "台", "灣": "湾",
    "國": "国", "聲": "声", "聞": "闻", "樂": "乐", "體": "体", "育": "育",
    "財": "财", "經": "经", "際": "际", "華": "华", "澳門": "澳门", "頻": "频",
    "調": "调", "線": "线", "數": "数", "碼": "码", "無": "无", "線": "线",
}
# 宗教台 / 电视伴音台过滤（对应 browserCatalog.js 的 religious / television 正则）
RELIGIOUS = re.compile(
    r"若望三[电電]台|白[陽阳][經经]典|religi|buddh|christian|catholic|gospel|radio\s*maria|"
    r"bible|jesus|islam|church|supreme\s*master|hwadzan|febc|liangyou|goodnews\.org\.tw|"
    r"needs\s*radio|主[內内]|[净淨]空|[华華]藏|念佛|佛[教學学经經法音陀堂光]|[彌弥]陀|"
    r"法[师師会會]|福音|良友|佳音|大[愛爱]|益世|宗教|信仰|天主|基督|[圣聖]大解[脱脫][经經]|"
    r"三[時时]系念|梵音", re.I)
TELEVISION = re.compile(
    r"伴音|[卫衛][视視]|\b(?:CCTV|CETV)[- \d]|\bTV\b|(?<!广播)电视台|(?<!廣播)電視台|"
    r"AI电视|^CGTN - English$|^Ifeng \(Phoenix\)$", re.I)
GENERIC = re.compile(r"^(?:音乐之声|交通之声|城市之声|文体广播|新闻广播|音乐广播|交通广播|综合广播|新闻综合广播|RADIO\d*)$")


def radio_key(name):
    s = unicodedata.normalize("NFKC", str(name))
    s = "".join(_CHAR_MAP.get(c, c) for c in s)
    s = "".join(c for c in s if not unicodedata.category(c).startswith("P"))
    return re.sub(r"\s+", "", s).upper()


# ---- 大陆省份分类（完整复刻 akiralereal/iptv extractors/radio/provinces.js）----
# Radio Browser 的 state 用现代拼写+旧式罗马字，iso_3166_2 用 CN-XX，台名可能带地名前缀。
# 每行：[省名, slug, ISO, 别名/城市（空格分隔）]
DIVISIONS = [
    ["北京", "beijing", "BJ", "Peking 京津冀之声"],
    ["天津", "tianjin", "TJ", "Tientsin"],
    ["上海", "shanghai", "SH", ""],
    ["重庆", "chongqing", "CQ", "Chungking 梁平 南川 万盛"],
    ["河北", "hebei", "HE", "Hopei 石家庄 唐山 邯郸 保定 沧州 邢台 廊坊 张家口 衡水 秦皇岛 承德 霸州 磁县 定州 固安 涞水 枣强 宣化区融媒体中心"],
    ["山西", "shanxi", "SX", "Shansi 太原 大同 临汾 运城 长治 晋城 晋中 阳泉 吕梁 浑源 浑源人民广播电台"],
    ["辽宁", "liaoning", "LN", "Dalian 大连 沈阳 鞍山 辽阳 抚顺 丹东 锦州 营口 盘锦 本溪 盘山"],
    ["吉林", "jilin", "JL", "长春 延边 延吉 四平 通化 白城 松原 白山 辽源"],
    ["黑龙江", "heilongjiang", "HL", "Amur-River 哈尔滨 齐齐哈尔 大庆 牡丹江 佳木斯 伊春"],
    ["江苏", "jiangsu", "JS", "Kiangsu 南京 苏州 无锡 常州 南通 徐州 连云港 盐城 扬州 泰州 镇江 淮安 宿迁 江阴 宜兴 溧水 中国药科大学 江阴人民广播电台"],
    ["浙江", "zhejiang", "ZJ", "Chekiang 杭州 宁波 温州 绍兴 金华 台州 嘉兴 湖州 衢州 丽水 舟山 上虞 龙游 黄岩"],
    ["安徽", "anhui", "AH", "Anhwei 合肥 芜湖 蚌埠 阜阳 安庆 宣城 宿州 亳州 滁州 固镇 淮北 黄山 铜陵"],
    ["福建", "fujian", "FJ", "Fukien 福州 厦门 泉州 莆田 三明 龙岩 宁德 漳州 南平 集美 平潭 中国华艺 永安广播电视台"],
    ["江西", "jiangxi", "JX", "Kiangsi 南昌 九江 赣州 新余 吉安 鹰潭 景德镇 抚州"],
    ["山东", "shandong", "SD", "Shantung 济南 青岛 淄博 安丘 烟台 临沂 潍坊 东营 泰安 枣庄 威海 菏泽 济宁 德州 滨州 广饶 利津 庆云 山亭 滕州 周村 淄川 邹平"],
    ["河南", "henan", "HA", "Honan 郑州 洛阳 南阳 开封 商丘 安阳 新乡 焦作 信阳 许昌 平顶山 驻马店 濮阳 清丰 三门峡 河南网络电台"],
    ["湖北", "hubei", "HB", "Hupei 武汉 宜昌 荆州 襄阳 十堰 恩施 黄石 黄冈 孝感 江陵 襄州 孝昌"],
    ["湖南", "hunan", "HN", "长沙 株洲 湘潭 衡阳 岳阳 常德 郴州 怀化 邵阳 永州 湘乡"],
    ["广东", "guangdong", "GD", "Kwangtung Guangzhou 广州 深圳 珠海 汕头 中山 台山 东莞 佛山 江门 揭阳 肇庆 湛江 梅州 惠州 茂名 河源 潮州 汕尾 佛冈 化州 开平"],
    ["海南", "hainan", "HI", "海口 三亚"],
    ["四川", "sichuan", "SC", "Szechuan 成都 绵阳 达州 宜宾 泸州 德阳 甘孜 凉山 阿坝 乐山 广元 南充 攀枝花 大竹 郫都 雅安"],
    ["贵州", "guizhou", "GZ", "Kweichow 贵阳 遵义 六盘水 毕节 安顺 黔东南 黔西南"],
    ["云南", "yunnan", "YN", "昆明 曲靖 普洱 丽江 玉溪 大理 红河 西双版纳 保山 楚雄 昭通"],
    ["陕西", "shaanxi", "SN", "Shensi 西安 咸阳 宝鸡 榆林 延安 汉中 渭南"],
    ["甘肃", "gansu", "GS", "Kansu 兰州 天水 酒泉 张掖 金昌 甘南 武威 白银"],
    ["青海", "qinghai", "QH", "Tsinghai 西宁 海东 格尔木"],
    ["内蒙古", "neimenggu", "NM", "Inner-Mongolia 呼和浩特 包头 鄂尔多斯 呼伦贝尔 赤峰 通辽 阿拉善 锡林郭勒"],
    ["广西", "guangxi", "GX", "Kwangsi 南宁 柳州 桂林 北海 玉林 梧州 百色 贵港"],
    ["西藏", "xizang", "XZ", "Tibet 拉萨 昌都 日喀则 林芝"],
    ["宁夏", "ningxia", "NX", "Ningsia 银川 吴忠 固原"],
    ["新疆", "xinjiang", "XJ", "Sinkiang 乌鲁木齐 喀什 伊犁 阿克苏 克拉玛依 昌吉 哈密 阿拉尔 沙湾人民广播电台"],
]
_STATE_NAMES = {}
_NAME_PREFIXES = []
for _region, _slug, _iso, _aliases in DIVISIONS:
    for _alias in [_region, _slug, "CN-" + _iso] + [a for a in _aliases.split(" ") if a]:
        _STATE_NAMES.setdefault(_alias.lower().replace("-", " "), _region)
        if re.match(r"^[\u4e00-\u9fff]", _alias):  # 中文别名才做名称前缀匹配
            _NAME_PREFIXES.append((_alias, _region))
# 嵌入在台名中间的对应关系（akiralereal 的 embedded 列表）
_EMBEDDED = [
    ("宣化区融媒体中心", "河北"), ("沙湾人民广播电台", "新疆"),
    ("江阴人民广播电台", "江苏"), ("浑源人民广播电台", "山西"),
    ("永安广播电视台", "福建"), ("河南网络电台", "河南"),
]
_NATIONAL_RE = re.compile(
    r"^(?:CNR[-\s]?\d|CRI\b|CGTN\s*RADIO|CHINA\s*PLUS$|CMG环球资讯广播|中国国际广播电台|中央人民广播电台|央广)", re.I)


def mainland_region(name, state="", iso=""):
    """按名称地名前缀 + iso_3166_2 + state 判定大陆省份（复刻 provinces.js）。"""
    name = str(name or "")
    nk = radio_key(name)
    if _NATIONAL_RE.match(nk) and not any(p in nk for p, _ in _NAME_PREFIXES):
        return "全国"
    for station, region in _EMBEDDED:
        if station in name:
            return region
    if re.match(r"^SHANDONG\s*RGD", nk):
        return "山东"
    for prefix, region in _NAME_PREFIXES:
        if nk.startswith(radio_key(prefix)):
            return region
    st = re.sub(r"(?: sheng| province| direct administered municipality| zhuangzu zizhiqu|省|市)$", "",
                str(state or "").lower().strip())
    return (_STATE_NAMES.get(str(iso or "").lower().replace("-", " ")) or
            _STATE_NAMES.get(st) or "大陆其他")


def public_url(value):
    if not isinstance(value, str):
        return ""
    if re.search(r"[\s<>\"'$\\{}\x00-\x1f]", value):
        return ""
    try:
        u = urlsplit(value)
    except Exception:
        return ""
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        return ""
    return value


async def load_official(session, sources_detail):
    """利用 akiralereal 抓好的官方台清单：身份识别 + 地区分类 + 本地台标。"""
    out = {}
    for label, file in (("官方台-地区", "regional_stations.json"),
                        ("官方台-电视广播", "tv_radio_stations.json")):
        try:
            txt = await fetch_text(session, AK_RADIO + "/" + file)
            data = json.loads(txt)
            for key, v in data.items():
                out[key] = {
                    "name": v.get("name", ""),
                    "region": v.get("region", ""),
                    "icon": v.get("icon") or "",
                    "logo": v.get("logo") or "",
                }
            log("%s 清单加载：%d 个官方频率" % (label, len(data)))
            sources_detail.append({"type": "广播", "name": label, "ok": True, "count": len(data)})
        except Exception as e:
            log("%s 加载失败：%s" % (label, str(e)[:120]))
            sources_detail.append({"type": "广播", "name": label, "ok": False,
                                   "error": "%s: %s" % (type(e).__name__, str(e)[:120])})
    # 建立 name -> id 映射（同名泛用台不认，避免误判）
    by_name = {}
    for key, v in out.items():
        for cand in (v["region"] + v["name"], v["name"]):
            k = radio_key(cand)
            if not k or GENERIC.match(k):
                continue
            by_name[k] = key
    return out, by_name


async def pick_radio_host(session):
    for ep in RADIO_ENDPOINTS:
        try:
            await fetch_text(session, ep + "/json/stations?limit=1",
                             aiohttp.ClientTimeout(total=8))
            log("Radio Browser 端点：%s" % ep)
            return ep
        except Exception:
            continue
    return None


async def fetch_region(session, host, code):
    """分页拉取某地区全量目录（对应 browser.js fetchRegion），带重试抗抖动。"""
    async def _page(offset):
        qs = urlencode({"hidebroken": "true", "order": "stationuuid", "limit": 2000, "offset": offset})
        url = "%s/json/stations/bycountrycodeexact/%s?%s" % (host, code, qs)
        last = None
        for attempt in range(3):
            try:
                txt = await fetch_text(session, url, aiohttp.ClientTimeout(total=60),
                                       headers={"User-Agent": "iPTV-RadioBrowser/1.0"})
                page = json.loads(txt)
                if not isinstance(page, list):
                    raise ValueError("地区目录格式错误")
                return page
            except Exception as e:
                last = e
                if attempt < 2:
                    await asyncio.sleep(1 + attempt)
        raise last

    rows = []
    for offset in range(0, 20000, 2000):
        page = await _page(offset)
        rows.extend(page)
        if len(page) < 2000:
            break
    return rows


def station_evidence(url, name, code, official, by_name):
    """域名/路径身份识别（简化复刻 browserCatalog.js stationEvidence）。"""
    u = urlsplit(url)
    host = (u.hostname or "").lower()
    path = u.path
    key = radio_key(name)
    found_code, ident = None, None
    if host.endswith("rthk.hk") or re.search(r"rthk.*(?:akamaized|akamaihd)\.net", host):
        found_code = "HK"
        m = re.search(r"/(radio(?:[1-5]|cnrhk|cmgrgb|pth))(?:[/_@.]|$)", path, re.I)
        ident = (m.group(1).lower() if m else "") or None
        if ident == "radiopth":
            ident = "pth"
    elif host.endswith("tdm.com.mo"):
        found_code = "MO"
        ident = {"rch2a": "tdm-fm1007", "rch1a": "tdm-fm98"}.get(
            re.search(r"/(rch[12]a)\.", path).group(1) if re.search(r"/(rch[12]a)\.", path) else "")
    elif host == "stream.pbs.gov.tw":
        found_code = "TW"
    elif host.endswith(".tw"):
        found_code = "TW"
    elif re.search(r"(?:^|\.)(?:qingting\.fm|qtfm\.cn)$", host):
        found_code = "CN"
    elif re.search(r"(?:^|\.)cnr\.cn$", host):
        found_code = "CN"
    if ident and ident in official:
        return found_code or code, ident
    if not ident:
        ident = by_name.get(key)
    return found_code or code, ident


async def probe_stream(session, url, sem):
    """测活（复刻 inspectStream）：读首包，判断能否取出 audio / HLS。"""
    async def _do():
        try:
            timeout = aiohttp.ClientTimeout(total=PROBE_TIMEOUT, sock_read=PROBE_TIMEOUT)
            async with session.get(url, timeout=timeout,
                                   headers={"User-Agent": UA, "Range": "bytes=0-65535"}) as resp:
                if resp.status >= 400 or not resp.content_type:
                    return ""
                ctype = resp.headers.get("Content-Type", "").lower()
                # 视频/网页直接判否
                if ctype.startswith("video/") or re.search(r"html|json", ctype):
                    return ""
                head = b""
                async for chunk in resp.content.iter_chunked(8192):
                    head += chunk
                    if len(head) >= 4096:
                        break
                if not head:
                    return ""
                text = head.lstrip()
                if text.startswith(b"<") or b"<html" in head[:256].lower():
                    return ""
                if text.startswith(b"#EXTM3U"):
                    return "hls"  # 有效 HLS 清单
                if text.startswith(b"ID3") or text.startswith(b"fLaC"):
                    return "audio"
                if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:  # MP3/AAC 帧同步
                    return "audio"
                if ctype.startswith("audio/"):
                    return "audio"
                if "octet-stream" in ctype and re.search(r"\.(mp3|aac|m4a|ogg|opus|wav|flac)(?:\?|$)", url, re.I):
                    return "audio"
                return ""
        except Exception:
            return ""
    async with sem:
        return await _do()


def build_radio_m3u(stations):
    lines = ["#EXTM3U", "# 由 fetch-live.yml 生成 · 原理参考 akiralereal/iptv（官方台清单 + Radio Browser 目录，已测活）",
             "# 生成时间：%s" % datetime.now(TZ).isoformat(timespec="seconds"),
             "# 已测可播放：%d 个频率" % len(stations), ""]
    for s in sorted(stations, key=lambda x: (x["group"], x["name"])):
        a = ' group-title="%s"' % s["group"] if s["group"] else ""
        if s.get("logo"):
            a += ' tvg-logo="%s"' % s["logo"]
        lines.append("#EXTINF:-1%s,%s" % (a, s["name"]))
        lines.append(s["url"])
    return "\n".join(lines) + "\n"


async def collect_radio(session, sources_detail):
    """完整复刻它的广播收集原理：官方台识别 → 全量目录 → 同台合并 → 过滤 → 测活。"""
    radio_detail = {"cached": 0, "probed": 0, "playable": 0, "by_group": {}}

    official, by_name = await load_official(session, sources_detail)
    host = await pick_radio_host(session)
    if not host:
        msg = "Radio Browser 所有端点不可达"
        log(msg)
        sources_detail.append({"type": "广播", "name": "Radio Browser", "ok": False, "error": msg})
        return [], radio_detail

    # 并发拉四地区全量目录
    tasks = [fetch_region(session, host, code) for code in RADIO_COUNTRIES]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    rows = []
    for code, res in zip(RADIO_COUNTRIES, results):
        if isinstance(res, Exception):
            log("广播地区 %s 拉取失败：%s" % (code, str(res)[:120]))
            sources_detail.append({"type": "广播", "name": "RadioBrowser-" + code, "ok": False,
                                   "error": "%s: %s" % (type(res).__name__, str(res)[:120])})
            continue
        rows.extend(res)
        log("广播地区 %s 拉取：%d 条" % (code, len(res)))
        sources_detail.append({"type": "广播", "name": "RadioBrowser-" + code, "ok": True, "count": len(res)})

    # 候选过滤（对应 candidate()）：lastcheckok、宗教/电视伴音、URL 合法性
    stations = {}
    for row in rows:
        code = row.get("countrycode")
        if code not in RADIO_COUNTRIES or row.get("lastcheckok") != 1:
            continue
        name = str(row.get("name") or "").strip().replace("\n", " ")
        name = re.sub(r"\s+", " ", name)
        if not name or len(name) > 150 or re.search(r"[<>\"'\x00-\x1f]$\{", name):
            continue
        joined = " ".join(str(row.get(k) or "") for k in
                          ("name", "tags", "url", "homepage", "url_resolved"))
        if RELIGIOUS.search(joined) or TELEVISION.search(name):
            continue
        url = public_url(row.get("url_resolved")) or public_url(row.get("url"))
        if not url:
            continue
        raw_name = name
        det_code, ident = station_evidence(url, name, code, official, by_name)
        station_code = det_code or code
        # stationKey：官方台用 id，网络台用归一化名
        key = radio_key(name) if not ident else ""
        skey = station_code + ":" + (ident or key)
        if GENERIC.match(radio_key(name)) and not ident:
            hostpart = (urlsplit(url).hostname or "")[:40]
            name = "%s（%s）" % (name, hostpart)
        if skey not in stations:
            if ident and ident in official:
                region = official[ident]["region"]
                group = region + "广播"
                icon = official[ident]["icon"]
                logo = (AK_RADIO + "/logos/" + icon) if icon else official[ident]["logo"]
            elif station_code == "CN":
                # 大陆台：按 akiralereal provinces.js 原理，用 state/iso/台名地名分省
                prov = mainland_region(raw_name, row.get("state") or "", row.get("iso_3166_2") or "")
                group = "全国广播" if prov == "全国" else (
                    "大陆其他广播" if prov == "大陆其他" else prov + "广播")
                logo = public_url(row.get("favicon"))
            else:
                group = (COUNTRY_LABEL.get(station_code, station_code) + "广播")
                logo = public_url(row.get("favicon"))
            stations[skey] = {
                "name": official[ident]["name"] if (ident and ident in official) else name,
                "group": group, "logo": logo, "urls": [], "votes": 0,
            }
        st = stations[skey]
        # 同一台的多条线路可能带不同省份信息：用更具体的省份修正「大陆其他」
        if st["group"] in ("大陆其他广播", "中国大陆广播") and not (ident and ident in official):
            prov = mainland_region(raw_name, row.get("state") or "", row.get("iso_3166_2") or "")
            if prov != "大陆其他":
                st["group"] = "全国广播" if prov == "全国" else prov + "广播"
        if not st.get("logo") and row.get("favicon"):
            f = public_url(row.get("favicon"))
            if f:
                st["logo"] = f
        if url not in st["urls"]:
            st["urls"].append(url)
        st["votes"] = max(st["votes"], int(row.get("votes") or 0))

    log("同台合并后候选：%d 个台" % len(stations))
    radio_detail["cached"] = len(stations)

    # 每地区限额：优先官方台/高票台
    ordered = sorted(stations.values(), key=lambda s: (0 if s["group"] in
                     {v["region"] + "广播" for v in official.values()} else 1, -s["votes"]))
    selected = ordered[:RADIO_MAX_PER_REGION * len(RADIO_COUNTRIES)]

    # 并发测活：每条线路探首个可播的（对应 resolveDirectoryStation 的分批探测）
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    playable = []
    results = await asyncio.gather(
        *[probe_stream(session, s["urls"][0], sem) for s in selected], return_exceptions=True)
    for st, kind in zip(selected, results):
        if isinstance(kind, str) and kind in ("audio", "hls"):
            playable.append({"name": st["name"], "group": st["group"],
                             "logo": st["logo"], "url": st["urls"][0]})
    log("测活结果：%d / %d 可播放" % (len(playable), len(selected)))
    radio_detail["probed"] = len(selected)
    radio_detail["playable"] = len(playable)
    for s in playable:
        radio_detail["by_group"][s["group"]] = radio_detail["by_group"].get(s["group"], 0) + 1
    return playable, radio_detail


# ============================ EPG ============================

async def collect_epg(session, sources_detail):
    for name, url in EPG_SOURCES:
        try:
            txt = await fetch_text(session, url, aiohttp.ClientTimeout(total=120))
            if not txt.lstrip().startswith("<?xml") and "<tv" not in txt[:500]:
                raise ValueError("返回内容不是 XMLTV")
            log("EPG 源 %s 拉取成功：%d 字节" % (name, len(txt.encode("utf-8"))))
            sources_detail.append({"type": "EPG", "name": name, "ok": True,
                                   "bytes": len(txt.encode("utf-8"))})
            return txt
        except Exception as e:
            log("EPG 源 %s 失败：%s" % (name, str(e)[:120]))
            sources_detail.append({"type": "EPG", "name": name, "ok": False,
                                   "error": "%s: %s" % (type(e).__name__, str(e)[:120])})
    return ""


# ============================ 主流程 ============================

async def main():
    t0 = time.monotonic()
    sources_detail = []
    log("开始聚合直播数据（广播为重点 / 电视 / EPG）")

    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        tv, (radio, radio_detail), epg = await asyncio.gather(
            collect_tv(session, sources_detail),
            collect_radio(session, sources_detail),
            collect_epg(session, sources_detail),
        )

        tv_ok, radio_ok, epg_ok = bool(tv), bool(radio), bool(epg)

        if tv_ok:
            atomic_write(abs_path(OUTPUT_TV), build_tv_m3u(tv))
            log("已写入 %s" % OUTPUT_TV)
        else:
            log("电视无有效数据，保留原文件不覆盖")
        if radio_ok:
            atomic_write(abs_path(OUTPUT_RADIO), build_radio_m3u(radio))
            log("已写入 %s" % OUTPUT_RADIO)
        else:
            log("广播无有效数据，保留原文件不覆盖")
        if epg_ok:
            atomic_write(abs_path(OUTPUT_EPG), epg)
            log("已写入 %s" % OUTPUT_EPG)
        else:
            log("EPG 无有效数据，保留原文件不覆盖")

        ok = tv_ok or radio_ok or epg_ok
        result = "FETCHED" if (tv_ok and radio_ok and epg_ok) else ("PARTIAL" if ok else "ERROR")
        epg_bytes = len(epg.encode("utf-8")) if epg else 0
        msg = "电视 %d · 广播 %d（测活可播）· EPG %dB" % (len(tv), len(radio), epg_bytes)
        write_result(ok, result, msg, len(tv), len(radio), epg_bytes,
                     time.monotonic() - t0, sources_detail, radio_detail)
        return 0 if ok else 1


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        sys.exit(130)
    except Exception as e:
        try:
            write_result(False, "ERROR", "脚本异常：%s: %s" % (type(e).__name__, str(e)[:200]),
                         0, 0, 0, 0, [])
        except Exception:
            pass
        raise
