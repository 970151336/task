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

  额外源（roamdial globe）：
    - 实时目录 https://roamdial.com/api/globe 取中国广播（c=11）直播流；
    - 静态元数据写死在 src/collectors/roamdial_detail.py（name/state/favicon，随代码走）；
      detail 取不到用 API，API 也缺就留空；
    - 分组以 detail.state 为准（中央台→全国含 CCTV 伴音、网络→网络、省份名→省份）；
    - 与 Radio Browser 那一路按 URL 去重后并入 liveradio.m3u。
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

# roamdial globe 实时目录（中国广播 c=11）+ 内置静态元数据（roamdial_detail.py：名称/省份/图标）
ROAMDIAL_API = os.environ.get("LIVE_ROAMDIAL_API", "https://roamdial.com/api/globe").strip()
ROAMDIAL_CN_INDEX = 11  # globe 列式数据里 countries[11] = ['CN','中国','China']
ROAMDIAL_COUNTRY = "CN"
# 静态元数据写死在同目录的 roamdial_detail.py（随代码走，无需上传/读取单独数据文件）
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)
try:
    from roamdial_detail import ROAMDIAL_DETAIL as _EMBEDDED_DETAIL
except Exception as _e:  # 模块缺失也不影响其他采集源
    print("roamdial_detail 模块加载失败：%s" % str(_e)[:120], file=sys.stderr)
    _EMBEDDED_DETAIL = {}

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
PROBE_TIMEOUT = float(os.environ.get("LIVE_PROBE_TIMEOUT", "10"))
# 慢热流容错：首包超时/网络抖动时重试一次，第二次给更长超时（救回被误杀的可播台）
PROBE_RETRY = os.environ.get("LIVE_PROBE_RETRY", "1") != "0"
PROBE_RETRY_TIMEOUT = float(os.environ.get("LIVE_PROBE_RETRY_TIMEOUT", "15"))
PROBE_RETRY_DELAY = float(os.environ.get("LIVE_PROBE_RETRY_DELAY", "0.3"))
# 每个台最多测几条线路（取首个全链路 https 且可播者），控制总探测量
PROBE_URLS_PER_STATION = int(os.environ.get("LIVE_PROBE_URLS_PER_STATION", "3"))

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


def force_https(url):
    """源地址 http:// 统一升级为 https://（HTTPS 页面不能加载 http 资源，会被浏览器混合内容拦截）。"""
    if isinstance(url, str) and url.lower().startswith("http://"):
        return "https://" + url[7:]
    return url


def write_result(ok, result, message, tv, radio, epg, elapsed, sources, radio_detail=None, tv_detail=None):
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
    if tv_detail:
        data["tv_detail"] = tv_detail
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

    # http→https 改写 + 并发测活：只留「最终仍为 https 且能取出流」的频道（see probe_stream）
    tv_detail = {"dedup": len(kept), "upgraded": 0, "probed": len(kept),
                 "playable": 0, "drop_http": 0, "drop_dead": 0}
    # 先把 http 源统一升级为 https
    for ch in kept:
        u2 = force_https(ch["url"])
        if u2 != ch["url"]:
            tv_detail["upgraded"] += 1
            ch["url"] = u2
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    probes = await asyncio.gather(
        *[probe_stream(session, ch["url"], sem) for ch in kept], return_exceptions=True)
    playable = []
    for ch, kind in zip(kept, probes):
        if isinstance(kind, str) and kind in ("audio", "hls"):
            playable.append(ch)
        elif isinstance(kind, str) and kind == "http":
            tv_detail["drop_http"] += 1
        else:
            tv_detail["drop_dead"] += 1
    tv_detail["playable"] = len(playable)
    log("电视测活：升级 https %d 条；可播 %d / %d（http降级丢弃 %d，失效丢弃 %d）" %
        (tv_detail["upgraded"], len(playable), len(kept),
         tv_detail["drop_http"], tv_detail["drop_dead"]))
    return playable, tv_detail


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
# 县级市/县城地名补充（由 Radio Browser 带 state 的台名反推，过滤通用节目词）
COUNTY_EXTRA = {
    "上海": "东方购物 浦东 爱上海 第一财经 金山 闵行 阿基米德",
    "云南": "听梦想 巧家 开远 弥勒 德宏 怒江 镇雄",
    "内蒙古": "乌海 乌海蒙语 兴和 大兴安岭 巴彦淖尔 莫旗",
    "北京": "和谐铁路 怀柔 爵士乐 环球 蒙古",
    "吉林": "东丰 乾安 伊通 前郭 双辽 双阳 德惠 抚松 敦化 柳河 桦甸 梨树北方 江源 珲春 辉南 通榆 集安 龙井",
    "四川": "三台 中江 乐至 仁寿 内江 南部 双流 叙州 威远 富顺 崇州 崇州年代 巴中 广安 广汉 彭州 江油 渠县 眉山 自贡 苍溪 蓬安 西昌 资阳 遂宁 都江堰 金堂 阆中 黑水 邛崃 大邑 郫都 温江 新都",
    "天津": "津南",
    "宁夏": "永宁",
    "安徽": "义安 天长 广德 怀远 池州 泾县 濉溪 界首 宁国 明光 桐城 潜山 岳西 怀宁 无为",
    "山东": "临朐 临淄 即墨 城阳 定陶 寒亭 崂山 成武 日照 曹县 牡丹 聊城 蒙阴 金乡 黄岛 胶州 平度 莱西 诸城 寿光 青州 龙口 莱州 招远",
    "山西": "垣曲 太谷 高平",
    "广东": "云浮 兴宁 南方 博罗 增城 怀集 恩平 斗门 新兴 普宁 梅县客都 清远 湾区 澄海 花都 英德 西江 阳江 韶关 顺德 鹤山 南海 番禺 从化 台山 开平",
    "广西": "北部湾 来宾 清晨 贺州 钦州",
    "新疆": "五师 兵团 吉木萨尔 呼图壁县 塔城汉语 奎屯 察布查尔 巴音郭楞 托峰明珠 米东 轮台",
    "江苏": "东海 仪征 吴江 大丰 太仓 如东 宝应 宿豫 扬中 昆山 江宁 沛县 浦口 海门 淮阴区 灌南 盱眙 睢宁 赣榆 邳州 金湖 铜山 张家港 江阴 宜兴 常熟",
    "江西": "南康 宜春 德兴 玉山 章贡 红调频 萍乡 南昌县 新建 赣县 瑞金 乐平 贵溪 樟树 丰城 高安",
    "河北": "三河 丰宁 任丘 唐县 声音控 崇礼 平泉 怀来 成安 抗大 故城 昌黎 景县 曲阳 栾城 欢乐 武安 永年 河间 深州 清苑 清苑区 滦平 献县 肃宁 辛集 高阳 魏县 鹿泉区 藁城 鹿泉 沙河 南宫 泊头 涿州",
    "河南": "光山 兰考 卧龙区台 周口 天籁之音 宛城 巩义 新密 新野 林州 汝州 济源 漯河 登封 祥符 禹州 舞迷心窍 获嘉 辉县 邓州 郾城 项城 鹤壁 荥阳 新郑 长葛 舞钢",
    "浙江": "三门 东阳 临安 临海 义乌 乐清 云和 余姚 兰溪 北仑 嘉善 天台 宁海 嵊州 嵊泗 平湖 庆元 开化 文成 新昌 普陀 松阳 柯桥 桐乡 武义 永嘉 永康 洞头 浦江 海宁大潮 温岭 玉环 瑞安 缙云 苍南 萧山 萧山有线 衢江 诸暨 象山 遂昌 鄞州区 镇海 长兴 青田 慈溪",
    "海南": "万宁",
    "湖北": "仙桃 咸宁 天门 应城 武穴 汉川 江夏 监利 红安县 荆门 蕲春 鄂州 随州 黄梅 潜江 枣阳 宜城 老河口 石首 洪湖 松滋 麻城",
    "湖南": "吉首 娄底 宜章 望城 桃江 沅江 益阳 靖州 鼎城 龙山 浏阳 醴陵 湘乡 韶山 耒阳 常宁 津市 汨罗",
    "甘肃": "临夏 会宁 定西 平凉 庄浪 庆阳 敦煌 永昌 河美靖远 玉门 玛曲 秦安 通渭 陇南 陇西",
    "福建": "云霄 安溪 尤溪 晋江 漳浦 石狮 闽侯 南安 福清 长乐 龙岩 永安",
    "西藏": "那曲",
    "贵州": "习水 兴仁 威宁 织金",
    "辽宁": "凌源 夜愿 幻想乡 庄河 朝阳 桓仁 海城 海浪 绥中",
    "重庆": "北碚 大足 巴南 开州 永川 綦江",
    "陕西": "安康",
    "黑龙江": "北安 鸡西",
}

# 通用节目/词，不作为县级地名前缀匹配（防止"新闻/综合/人民"等误判）
_GENERIC_WORDS = set((
    "新闻 综合 人民 广播 交通 经济 文艺 生活 音乐 之声 融媒 电视 电台 经典 怀旧 "
    "之音 故事 戏曲 相声 小说 健康 养生 购物 少儿 女性 都市 音乐台 音乐之声 中国之声 "
    "国际 在线 高清 标清 网络 调频 之声 综合广播 新闻综合 文艺广播 交通广播"
).split())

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
# 香港电台：部分台的 state/iso 未被 provinces.js 覆盖，或台名是"有线新闻台"这类无地名字，按关键词认回香港
_HK_NAME_RE = re.compile(r"有线(?:新闻|直播|财经)|Hong\s*Kong\s*Radio|香港", re.I)
_HK_STATE_RE = re.compile(r"hong\s*kong|香港", re.I)


def mainland_region(name, state="", iso=""):
    """按名称地名前缀 + iso_3166_2 + state 判定大陆省份（复刻 provinces.js）。"""
    name = str(name or "")
    nk = radio_key(name)
    # 香港优先：iso=CN-HK / state=Hong Kong SAR / 台名含香港有线等关键词
    if _HK_NAME_RE.search(name) or _HK_STATE_RE.search(str(state or "")) or \
       re.search(r"\bHK\b", str(iso or ""), re.I) or str(iso or "").upper() == "CN-HK":
        return "香港"
    if _NATIONAL_RE.match(nk) and not any(p in nk for p, _ in _NAME_PREFIXES):
        return "全国"
    for station, region in _EMBEDDED:
        if station in name:
            return region
    if re.match(r"^SHANDONG\s*RGD", nk):
        return "山东"
    # 1) 中文地名前缀（省级/地级市，原 provinces.js 表）
    for prefix, region in _NAME_PREFIXES:
        if nk.startswith(radio_key(prefix)):
            return region
    # 2) 县级市/县城地名前缀（数据反推补充表，只认地名单列词，避免通用词误判）
    for region, words in COUNTY_EXTRA.items():
        for w in words.split(" "):
            if not w:
                continue
            wk = radio_key(w)
            if wk and nk.startswith(wk) and wk not in _GENERIC_WORDS:
                return region
    # 3) 拼音地名前缀（Fujian News / Ningbo Traffic / Xuzhou 这类台名）
    py = re.match(r"^([A-Za-z][A-Za-z\s]{1,15})", name)
    if py:
        phrase = re.sub(r"\s+", " ", py.group(1).strip().lower())
        # 从长到短试，优先匹配多音节地名（ningbo 优于 ning）
        for key in sorted(_STATE_NAMES, key=len, reverse=True):
            if re.match(r"^[a-z]", key) and len(key) >= 3 and phrase.startswith(key):
                return _STATE_NAMES[key]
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
    """测活（复刻 inspectStream）：跟随跳转后必须是 https 且能取出 audio / HLS 才算有效。

    返回：
      "audio" / "hls" —— 有效（全链路 https）
      "http"          —— 最终落到 http（会破坏 HTTPS 页面，须丢弃）
      ""              —— 失效 / 非流 / 超时
    慢热流容错：仅当「超时 / 网络抖动」时重试一次并放宽超时；确定失效（网页、
    404、落地 http 等）不重试，避免浪费并发额度。
    """
    async def _do(timeout_sec):
        timeout = aiohttp.ClientTimeout(total=timeout_sec, sock_read=timeout_sec)
        async with session.get(url, timeout=timeout, allow_redirects=True,
                               headers={"User-Agent": UA, "Range": "bytes=0-65535"}) as resp:
            # 全链路 https 判定：跟随 302 后若最终落地是 http，混合内容会被浏览器拦截
            final_url = str(resp.url)
            if final_url.lower().startswith("http://"):
                return "http"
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
            if "octet-stream" in ctype and re.search(r"\.(mp3|aac|m4a|ogg|opus|wav|flac)(?:\?|$)", final_url, re.I):
                return "audio"
            return ""

    async with sem:
        try:
            return await _do(PROBE_TIMEOUT)
        except Exception:
            # 超时 / 连接抖动：慢热流首包可能来得晚，短暂等待后放宽超时重试一次
            if not PROBE_RETRY:
                return ""
            await asyncio.sleep(PROBE_RETRY_DELAY)
            try:
                return await _do(PROBE_RETRY_TIMEOUT)
            except Exception:
                return ""


def display_group(group):
    """输出用组名：省级组去掉“广播”后缀（北京广播→北京），大陆其他→网络。"""
    g = str(group or "")
    if g == "大陆其他广播" or g == "大陆其他" or g == "中国大陆广播":
        return "网络"
    if g.endswith("广播"):
        g = g[:-2]
    return g


def build_radio_m3u(stations):
    lines = ["#EXTM3U", "# 由 fetch-live.yml 生成 · 原理参考 akiralereal/iptv（官方台清单 + Radio Browser 目录，已测活）",
             "# 生成时间：%s" % datetime.now(TZ).isoformat(timespec="seconds"),
             "# 已测可播放：%d 个频率" % len(stations), ""]
    for s in sorted(stations, key=lambda x: (x["group"], x["name"])):
        a = ' group-title="%s"' % display_group(s["group"]) if s["group"] else ""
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

    # http→https 升级 + 全局并发测活：每条线路先升级 https，取每个台首个「全链路 https 且可播」的线路
    # （对应 resolveDirectoryStation 的分批探测；http 降级 / 失效的线路一律不收录）
    radio_detail["upgraded"] = 0
    radio_detail["drop_http"] = 0
    radio_detail["drop_dead"] = 0
    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    # 展平成 (台索引, 升级后url) 一次性并发，避免逐台串行拖慢
    flat = []  # (station_index, url)
    for i, st in enumerate(selected):
        urls = [force_https(u) for u in st["urls"][:PROBE_URLS_PER_STATION]]
        radio_detail["upgraded"] += sum(1 for u in st["urls"][:PROBE_URLS_PER_STATION]
                                        if u.lower().startswith("http://"))
        for u in urls:
            flat.append((i, u))
    res = await asyncio.gather(
        *[probe_stream(session, u, sem) for _, u in flat], return_exceptions=True)
    # 按台聚合：首个可播线路为准；否则标记是 http 降级还是失效
    picked = {}
    http_flag = {}
    for (i, u), kind in zip(flat, res):
        if isinstance(kind, str) and kind in ("audio", "hls") and i not in picked:
            picked[i] = u
        elif kind == "http":
            http_flag[i] = True
    playable = []
    for i, st in enumerate(selected):
        if i in picked:
            playable.append({"name": st["name"], "group": st["group"],
                             "logo": st["logo"], "url": picked[i]})
        elif http_flag.get(i):
            radio_detail["drop_http"] += 1
        else:
            radio_detail["drop_dead"] += 1
    log("测活结果：%d / %d 可播放；线路升级 https %d 条；http降级丢弃 %d 台，失效丢弃 %d 台" %
        (len(playable), len(selected), radio_detail["upgraded"],
         radio_detail["drop_http"], radio_detail["drop_dead"]))
    radio_detail["probed"] = len(selected)
    radio_detail["playable"] = len(playable)
    for s in playable:
        g = display_group(s["group"])
        radio_detail["by_group"][g] = radio_detail["by_group"].get(g, 0) + 1
    return playable, radio_detail


# ============================ roamdial globe（中国广播实时流）============================

def group_from_detail_state(state):
    """把内置元数据的中文 state 映射为广播分组名。
    中央台→全国（含 CCTV 伴音，不过滤）；网络→网络；省份名→省份名；其余→网络。
    """
    st = str(state or "").strip()
    if not st:
        return "网络"
    if st in ("中央台", "全国", "央台"):
        return "全国"
    if st == "网络":
        return "网络"
    if st == "台湾":
        return "台湾"
    return st  # 各省中文名，如 浙江 / 山东


def group_from_api(name, api_state):
    """detail 没命中时，用 API 的 name + state 判定分组（复刻 mainland_region 省份逻辑）。

    API 的 state 是英文罗马字（如 Jiangsu Sheng / Beijing Shi），空 state 多为网络电台。
    返回：全国 / 香港 / 台湾 / 省份名 / 网络。
    """
    try:
        # 先把英文 state 里的 Sheng/Shi/Zizhiqu 等后缀规整，再交给 mainland_region
        prov = mainland_region(name, api_state, "")
        if prov == "全国":
            return "全国"
        if prov in ("香港", "台湾", "澳门"):
            return prov
        if prov and prov != "大陆其他":
            return prov
    except Exception:
        pass
    return "网络"  # 找不到地区的（含空 state 的网络电台）→ 网络


def load_roamdial_detail():
    """内置静态元数据：roamdial_detail.ROAMDIAL_DETAIL（id → (name, state, favicon)）。
    转成 dict 结构供采集逻辑按 det.get("name"/"state"/"favicon") 取用。
    """
    try:
        out = {}
        for sid, (name, state, favicon) in _EMBEDDED_DETAIL.items():
            out[str(sid)] = {"name": name, "state": state, "favicon": favicon}
        return out
    except Exception as e:
        log("roamdial 内置元数据展开失败：%s" % str(e)[:160])
        return {}


async def collect_roamdial(session, sources_detail):
    """从 globe API 实时取中国广播流（c=11），用内置元数据补图标/省份，测活后返回可播台。

    字段优先级：detail 优先，取不到/空 → 用 API 的，API 也缺 → 留空。
    分组以 detail.state 为准（已分好中央台/网络/省份）。CCTV 伴音按用户要求不过滤，归入全国。
    """
    detail = load_roamdial_detail()
    try:
        txt = await fetch_text(session, ROAMDIAL_API, aiohttp.ClientTimeout(total=90))
        data = json.loads(txt)
        n = int(data.get("n") or 0)
        # 列式结构：各字段都是长度 n 的数组
        cols = ("id", "name", "url", "state", "tags", "c")
        if not all(isinstance(data.get(k), list) and len(data[k]) == n for k in cols):
            raise ValueError("globe 列式结构异常")
        log("roamdial globe 拉取：%d 条（builtAt=%s）" % (n, data.get("builtAt", "")))
        sources_detail.append({"type": "广播", "name": "roamdial-globe", "ok": True, "count": n})
    except Exception as e:
        log("roamdial globe 拉取失败：%s" % str(e)[:160])
        sources_detail.append({"type": "广播", "name": "roamdial-globe", "ok": False,
                               "error": "%s: %s" % (type(e).__name__, str(e)[:160])})
        return [], {"cached": 0, "probed": 0, "playable": 0, "by_group": {}}

    # 定位中国列索引（优先按 countries 表找 CN，找不到回退常量）
    cn_idx = ROAMDIAL_CN_INDEX
    countries = data.get("countries") or []
    for i, row in enumerate(countries):
        if isinstance(row, (list, tuple)) and row and str(row[0]).upper() == ROAMDIAL_COUNTRY:
            cn_idx = i
            break

    ids, names, urls, states, tags, ccol = (data[k] for k in cols)
    candidates = []
    from_detail = 0
    from_api = 0
    bad_rows = 0
    for i, cval in enumerate(ccol):
        # 单条容错：API 某行畸形（字段类型异常/缺列）只跳过该行，绝不中断整批
        try:
            if cval != cn_idx:
                continue
            url = public_url(urls[i])
            if not url:
                continue
            sid = str(ids[i] or "").strip()
            det = detail.get(sid) if sid else None
            api_name = str(names[i] or "").strip()
            api_state = str(states[i] or "")
            if isinstance(det, dict) and det:
                from_detail += 1
                # 名称：detail → API → 留空（空名不收）
                name = str(det.get("name") or "").strip() or api_name
                # 图标：detail.favicon → 留空（globe 无图标字段）；http favicon 升级 https
                logo = force_https(public_url(det.get("favicon")))
                # 分组：detail.state 优先；detail 无 state 时用 API 的 name/state 判定
                st = str(det.get("state") or "").strip()
                if st:
                    group = group_from_detail_state(st)
                else:
                    group = group_from_api(name, api_state)
            else:
                # detail 未命中：全部从 API 取，仍按 API 的 name/state 正确分类
                from_api += 1
                name = api_name
                logo = ""  # globe 无图标字段，留空
                if not name:
                    continue
                group = group_from_api(name, api_state)
            if not name:
                continue
            candidates.append({"name": name, "group": group, "logo": logo, "url": url})
        except Exception:
            bad_rows += 1
            continue
    if bad_rows:
        log("roamdial 跳过 %d 条畸形数据" % bad_rows)

    rd = {"cached": len(candidates), "probed": 0, "playable": 0,
          "by_group": {}, "from_detail": from_detail, "from_api": from_api,
          "bad_rows": bad_rows}
    log("roamdial 中国台候选：%d 个（detail 命中 %d / API 兜底 %d / 畸形跳过 %d）" %
        (len(candidates), from_detail, from_api, bad_rows))

    sem = asyncio.Semaphore(PROBE_CONCURRENCY)
    res = await asyncio.gather(
        *[probe_stream(session, c["url"], sem) for c in candidates], return_exceptions=True)
    playable = [c for c, kind in zip(candidates, res)
                if isinstance(kind, str) and kind in ("audio", "hls")]
    rd["probed"] = len(candidates)
    rd["playable"] = len(playable)
    for s in playable:
        g = display_group(s["group"])
        rd["by_group"][g] = rd["by_group"].get(g, 0) + 1
    log("roamdial 测活：%d / %d 可播放" % (len(playable), len(candidates)))
    return playable, rd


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

    # 四路采集各自隔离：任一源抛异常都降级为该路的空结果，绝不连坐其他源。
    # 每路本身也有容错，这里是最后一道防线（含 CancelledError 之外的所有异常）。
    async def safe(coro, empty, label):
        try:
            return await coro
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log("%s 采集异常，已隔离降级：%s: %s" % (label, type(e).__name__, str(e)[:160]))
            sources_detail.append({"type": label, "name": label, "ok": False,
                                   "error": "%s: %s" % (type(e).__name__, str(e)[:160])})
            return empty

    connector = aiohttp.TCPConnector(ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        (tv, tv_detail), (radio, radio_detail), (roamdial, roamdial_detail), epg = \
            await asyncio.gather(
                safe(collect_tv(session, sources_detail), ([], {}), "电视"),
                safe(collect_radio(session, sources_detail), ([], {}), "广播"),
                safe(collect_roamdial(session, sources_detail), ([], {
                    "cached": 0, "probed": 0, "playable": 0, "by_group": {},
                    "from_detail": 0, "from_api": 0, "bad_rows": 0}), "roamdial-globe"),
                safe(collect_epg(session, sources_detail), "", "EPG"),
            )

        # roamdial 中国台并入 liveradio.m3u：与 Radio Browser 那一路按 URL 去重，
        # 同 URL 以先出现的（Radio Browser / 官方台识别）为准，roamdial 只补没有的。
        merge_radio_detail = {"cached": 0, "probed": 0, "playable": 0, "by_group": {},
                              "from_detail": 0}
        if roamdial:
            seen = set(s["url"] for s in radio)
            added = 0
            for s in roamdial:
                if s["url"] in seen:
                    continue
                seen.add(s["url"])
                radio.append(s)
                added += 1
            rd = roamdial_detail or {}
            merge_radio_detail["cached"] = rd.get("cached", 0)
            merge_radio_detail["probed"] = rd.get("probed", 0)
            merge_radio_detail["playable"] = rd.get("playable", 0)
            merge_radio_detail["from_detail"] = rd.get("from_detail", 0)
            merge_radio_detail["merged"] = added
            for g, n in rd.get("by_group", {}).items():
                merge_radio_detail["by_group"][g] = merge_radio_detail["by_group"].get(g, 0) + n
            log("roamdial 并入 liveradio：新增 %d 台（同 URL 去重 %d 台）" %
                (added, len(roamdial) - added))
        radio_detail["roamdial"] = merge_radio_detail
        # 合并后按实际产物重新统计总数与分组，供日志摘要展示
        radio_detail["playable"] = len(radio)
        regroup = {}
        for s in radio:
            g = display_group(s["group"])
            regroup[g] = regroup.get(g, 0) + 1
        radio_detail["by_group"] = dict(
            sorted(regroup.items(), key=lambda x: -x[1]))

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
                     time.monotonic() - t0, sources_detail, radio_detail, tv_detail)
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
