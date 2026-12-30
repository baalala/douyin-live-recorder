#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""快手直播解析：分享链接 → 流地址 + 主播信息

原理（不登录、不签名，2026-12-27 实测）：
    https://v.kuaishou.com/XXXXXX  302 →
    https://v.m.chenzhongtech.com/fw/live/<主播快手号>?shareToken=X-...&...
    这个 SSR 页里的 window.INIT_STATE 直接躺着 liveStream：
      playUrls[] → https://tx-origin.pull.yximgs.com/gifshow/<streamId>.flv?txSecret=..&txTime=..
                   https://ws-origin.pull.yximgs.com/...（同一路，换 CDN）
      hlsPlayUrl → https://ali-origin.hlspull.yximgs.com/....m3u8?auth_key=..
    签名有效期实测 24 小时（txTime - 现在 = 86400），比抖音宽；
    仍旧每段重解析，别赌它不过期。

和抖音的两点不一样：
    1) 快手 H5 只给**一档**清晰度（这场 608x1280 / 1.5Mbps），没有原画/超清那排档位，
       所以这里的"档位"其实是**线路**：flv 直连 / hls 备用；
    2) 分享链接里每场都变的 shareObjectId **不是必需的**，页面认的是路径里的快手号，
       所以收藏能存成主播的固定地址，她换第几场都追得到；
    3) 快手按 cookie 里的 **did（设备号）** 决定给不给数据：同一个 did 请求太猛会被标记，
       之后只回一个没有直播数据的壳页（200 / 95KB，看着像正常页）。所以 did 自己造，
       认出壳页就换新号重试，别死等"过一分钟再试"。

对外接口和 douyin.py 对齐：resolve() / pick_url() / fav_state() / home_of() / room_of()
"""
import json
import os
import re
import subprocess
import threading
import time

from douyin import LiveError, extract_url  # LiveError 全项目只用一个类型，好接 except

UA = ("Mozilla/5.0 (Linux; Android 16; 23117RK66C Build/BP2A.250605.031.A3) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.7559.109 Mobile Safari/537.36")
REFERER = "https://v.m.chenzhongtech.com/"
HOST = "v.m.chenzhongtech.com"

# 快手只有一档，所以这里排的是线路：先 FLV 直连，顶不住换 HLS
QUALITY = [("flv", "FLV直连"), ("hls", "HLS备用")]
QNAME = dict(QUALITY)
ORDER = [q for q, _ in QUALITY]

CKJAR = os.path.expanduser("~/.cache/ks_did.txt")
# 主播的固定房间地址：/fw/live/<快手号>，带上分享 token 才会 SSR 出流地址
LIVE_PATH = "https://%s/fw/live/" % HOST

# 快手认设备号（cookie 里的 did）。12-30 那次"取不到流"就是这个 did 被风控标记了：
# 带着它请求，页面照样 200、照样 95KB，只是 INIT_STATE 里只剩 startup 和 share 两个键，
# 没有 /rest/k/live/ 那段直播数据 —— 换一个新 did 立刻就有货（kuaishou.com 那个没被标记）。
# 所以这里自己造 did，认出壳页就换号重试。
ROTATE_GAP = 20          # 秒：全局换号的最小间隔，几路同时挂了也别互相抢着换
_RLOCK = threading.Lock()
_last_rot = [0.0]
_rot_n = [0]


def _new_did():
    return "web_" + os.urandom(16).hex()


def _seed_jar(force=False):
    """jar 里没有 did 就自己写一个；force 就换两个全新的"""
    if not force and os.path.exists(CKJAR):
        try:
            if "\tdid\t" in open(CKJAR, encoding="utf-8", errors="ignore").read():
                return
        except Exception:
            pass
    now = int(time.time())
    exp = now + 3600 * 24 * 365
    rows = ["# Netscape HTTP Cookie File\n"]
    for dom in ("." + HOST, ".kuaishou.com"):
        rows.append("%s\tTRUE\t/\tFALSE\t%d\tdidv\t%d000\n" % (dom, exp, now))
        rows.append("%s\tTRUE\t/\tFALSE\t%d\tdid\t%s\n" % (dom, exp, _new_did()))
    d = os.path.dirname(CKJAR)
    try:
        if d and not os.path.isdir(d):
            os.makedirs(d, exist_ok=True)
        tmp = "%s.tmp%d" % (CKJAR, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("".join(rows))
        os.replace(tmp, CKJAR)
    except Exception:
        pass


def _rotate():
    """换设备号。刚刚才换过就返回 False（让调用方等一下再试，别白烧号）"""
    with _RLOCK:
        now = time.time()
        if now - _last_rot[0] < ROTATE_GAP:
            return False
        _last_rot[0] = now
        _rot_n[0] += 1
        _seed_jar(force=True)
        return True


def _has_data(body):
    """页面里到底有没有直播间那段数据。在播/已下播都算有（已下播带 liveEndStyle），
    只有壳页才是三样都没有。"""
    return ("liveStreamId" in body or "liveEndStyle" in body
            or "webSocketAddresses" in body)


def _curl(url, timeout=25):
    """返回 (最终地址, 页面文本)。走 curl 是为了 -L/--compressed/cookie 都省心。"""
    if not os.path.isdir(os.path.dirname(CKJAR)):
        try:
            os.makedirs(os.path.dirname(CKJAR), exist_ok=True)
        except Exception:
            pass
    mark = "\n@@FINAL@@"
    cmd = ["curl", "-sS", "-L", "--compressed", "--max-time", str(timeout),
           "--retry", "1", "-A", UA, "-H", "Referer: " + REFERER,
           "-c", CKJAR, "-b", CKJAR,
           "-w", mark + "%{url_effective}", url]
    try:
        raw = subprocess.run(cmd, capture_output=True, timeout=timeout + 15).stdout
    except subprocess.TimeoutExpired:
        raise LiveError("请求超时，手机网络可能断了")
    if not raw:
        raise LiveError("拿不到页面（链接过期或网络不通）")
    text = raw.decode("utf-8", "ignore")
    final = ""
    if mark in text:
        text, final = text.rsplit(mark, 1)
        final = final.strip()
    return final, text


def _fetch_page(url, timeout=25, tries=3):
    """抓页面。回的是壳页（设备号被标记了）就换个 did 再来一次。

    注意别再拿"有 INIT_STATE 且够长"当有货：壳页也带 INIT_STATE、也有 95KB。"""
    _seed_jar()
    final, body = "", ""
    for i in range(tries):
        final, body = _curl(url, timeout)
        if _has_data(body):
            return final, body
        if i < tries - 1:
            if not _rotate():
                time.sleep(1.5)
    return final, body


# ------------------------------------------------------------- 页面里的 JSON
def _init_state(page):
    """抠 window.INIT_STATE = {...}。键名被快手整体位移了一位（tusjoh=string），
    但值是正常的 JSON，所以只管按值找，不用还原键名。"""
    i = page.find("window.INIT_STATE")
    if i < 0:
        return {}
    s = page.find("{", i)
    e = page.find("</script>", s)
    if s < 0 or e < 0:
        return {}
    try:
        got = json.loads(page[s:e])
    except Exception:
        return {}
    return got if isinstance(got, dict) else {}


def _live_blob(state):
    """INIT_STATE 里那个装着直播间的返回值（在播时带 liveStream，下播后没这个键）。"""
    for v in state.values():
        if isinstance(v, dict) and ("liveStream" in v or "liveEndStyle" in v
                                    or "webSocketAddresses" in v):
            return v
    return {}


def _pick_flv(ls):
    """playUrls 里挑线路：码率高的优先，同码率按快手给的顺序（腾讯线在前）。"""
    got = []
    for it in ls.get("playUrls") or []:
        u = (it or {}).get("url") or ""
        if ".flv" in u:
            try:
                br = int(it.get("bitrate") or 0)
            except (TypeError, ValueError):
                br = 0
            got.append((br, u))
    if not got:
        return ""
    got.sort(key=lambda x: -x[0])
    return got[0][1]


def _pick_hls(ls):
    u = ls.get("hlsPlayUrl") or ""
    if ".m3u8" in u:
        return u
    for it in ls.get("multiResolutionHlsPlayUrls") or []:
        for x in (it or {}).get("urls") or []:
            if ".m3u8" in ((x or {}).get("url") or ""):
                return x["url"]
    return ""


def _token(url):
    m = re.search(r"[?&]shareToken=([^&\s\"']+)", url or "")
    return m.group(1) if m else ""


def _kwai(url):
    """主播的快手号，藏在 /fw/live/<快手号> 这一段里，下播再开播也不变。"""
    m = re.search(r'/fw/live/([A-Za-z0-9_\-]{4,30})', url or "")
    return m.group(1) if m else ""


def home_of(info):
    """主播的固定地址（收藏存这个）。拿不到快手号或 token 就将就用这次解析的页面。"""
    kw = info.get("web_rid") or ""
    tk = info.get("share_token") or ""
    if kw and tk:
        return "%s%s?shareToken=%s&kpn=KUAISHOU&subBiz=LIVE_STREAM" % (LIVE_PATH, kw, tk)
    return info.get("page") or ""


def room_of(info):
    """任务存的地址。快手这边和主播地址是同一个（每场都从页面现取流地址）。"""
    return home_of(info) or info.get("page") or ""


def stream_alive(url, timeout=10):
    """HEAD 一眼这条流，跟完跳转还是 200 才算在播。探测本身失败不算下播。"""
    try:
        out = subprocess.run(
            ["curl", "-sSI", "-L", "-m", str(timeout), "-A", UA,
             "-H", "Referer: " + REFERER, url],
            capture_output=True, timeout=timeout + 8)
        codes = re.findall(r"HTTP/[\d.]+ (\d{3})", out.stdout.decode("utf-8", "ignore"))
        return bool(codes) and codes[-1] == "200"
    except Exception:
        return True


# ---------------------------------------------------------------- 主入口
def resolve(url, timeout=25):
    """解析一次。返回 dict，字段和 douyin.resolve 对齐：
        live nick title room_id web_rid sec_uid flv{} hls{} best cover page sure
    room_id 是这一场的 liveStreamId（每场都变），web_rid 是主播快手号（不变）。
    """
    # 她粘的通常是整段分享文案，链接可能在开头也可能在中间，一律先抠出来
    url = extract_url(url) or (url or "").strip()
    if not url:
        raise LiveError("没找到链接，把快手分享的那段话整段粘进来就行")

    rot0 = _rot_n[0]
    final, page = _fetch_page(url, timeout)
    tried = "（已经换过设备号了）" if _rot_n[0] > rot0 else ""
    kw = _kwai(final) or _kwai(url)
    tk = _token(final) or _token(url)
    who = {"web_rid": kw, "share_token": tk, "sec_uid": ""}
    blank = {"flv": {}, "hls": {}, "best": "", "cover": "", "title": "",
             "room_id": "", "page": final, "nick": ""}

    if "/fw/live/" not in final:
        # 作品页 / 主页跳过来的，不是直播间
        if "/fw/photo/" in final or "photoId=" in final:
            raise LiveError("这是快手的作品链接，不是直播；把主播正在直播时分享的那条发我")
        raise LiveError("这个快手链接里没有直播间（跳到了 %s）" % (final[:60] or "空页"))

    state = _init_state(page)
    blob = _live_blob(state)
    ls = blob.get("liveStream") if isinstance(blob, dict) else None

    # 昵称有三路：liveStream.user.user_name / 分享文案 / <title>
    nick = ""
    usr = (ls or {}).get("user") or {}
    if not isinstance(usr, dict):
        usr = {}
    nick = (usr.get("user_name") or "").strip()
    if not nick:
        sh = (blob.get("shareInfo") or {}).get("shareTitle") or ""
        m = re.search(r"看\s*(.{1,30}?)\s*的直播", sh)
        nick = m.group(1) if m else ""
    if not nick:
        m = re.search(r"<title>([^<]{1,40}?)的直播", page)
        nick = m.group(1) if m else ""
    kw = kw or (usr.get("kwaiId") or "")
    who["web_rid"] = kw
    if usr.get("user_id"):
        who["sec_uid"] = str(usr["user_id"])

    if not blob:
        # 整页没直播数据：多半是被风控回了壳页，不能当成"主播下播了"
        return dict(blank, live=False, nick=nick or "未知主播",
                    ended=False, sure=False,
                    reason="快手没给页面内容%s，多半是被限流了，过一分钟再试" % tried, **who)

    if not isinstance(ls, dict) or not ls:
        return dict(blank, live=False, nick=nick or "未知主播", ended=True, sure=True,
                    reason="主播没在播", **who)

    living = ls.get("living")
    rid = str(ls.get("liveStreamId") or "")
    title = (ls.get("caption") or "").strip()
    cover = (ls.get("coverUrl") or ls.get("coverSafeUrl") or "").replace("\\u0026", "&")
    flv, hls = {}, {}
    a, b = _pick_flv(ls), _pick_hls(ls)
    if a:
        flv["flv"] = a
    if b:
        hls["hls"] = b
    have = [q for q in ORDER if q in flv] or [q for q in ORDER if q in hls]

    if living is False:
        return dict(blank, live=False, nick=nick or "未知主播", title=title,
                    room_id=rid, flv=flv, hls=hls, best=have[0] if have else "",
                    cover=cover, ended=True, sure=True, reason="主播没在播", **who)
    if not have:
        return dict(blank, live=False, nick=nick or "未知主播", title=title,
                    room_id=rid, cover=cover, ended=False, sure=False,
                    reason="页面说在播但没吐流地址（可能要密码，或只给 App 看）", **who)
    # living 明确 true 就信它；没给这个字段才实探一条流兜底
    if living is None and not stream_alive((flv or hls)[have[0]]):
        return dict(blank, live=False, nick=nick or "未知主播", title=title,
                    room_id=rid, flv=flv, hls=hls, best=have[0], cover=cover,
                    ended=False, sure=False,
                    reason="流地址探不通（可能刚下播，也可能只是探抖了一下）", **who)
    return dict(live=True, nick=nick or "未知主播", title=title, room_id=rid,
                web_rid=kw, sec_uid=who["sec_uid"], share_token=tk,
                flv=flv, hls=hls, best=have[0], cover=cover, page=final,
                start_time=ls.get("startTime") or 0, ended=False, sure=True, reason="")


def fav_state(url, timeout=25):
    """收藏轮询：快手一次请求就拿到全部状态，不用像抖音那样分两跳。"""
    return resolve(url, timeout)


def pick_url(info, want="auto"):
    """按线路取一条地址，取不到就换另一条。返回 (url, 线路)。

    注意这里的 key 本身就是线路（flv / hls），不像抖音那样"同一个档名两种容器"，
    所以点了 hls 就不能再被 flv 抢回去，只看这条线在不在。"""
    order = ORDER if want in ("", "auto") else ([want] + [q for q in ORDER if q != want])
    for q in order:
        bag = info["flv"] if q == "flv" else info["hls"]
        if q in bag:
            return bag[q], q
    raise LiveError("这一场没有可用的流地址")


def probe(url, seconds=6):
    """自测用：真去拉几秒流，验证地址能落地。"""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, "probe_ks_%d.flv" % int(time.time()))  # Termux 的 /tmp 是只读的
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
           "-user_agent", UA, "-headers", "Referer: " + REFERER + "\r\n",
           "-rw_timeout", "15000000", "-i", url,
           "-t", str(seconds), "-c", "copy", "-y", tmp]
    r = subprocess.run(cmd, capture_output=True, timeout=seconds + 40)
    size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    return r.returncode, size, r.stderr.decode("utf-8", "ignore")[-300:]


if __name__ == "__main__":
    import sys
    u = " ".join(sys.argv[1:])
    info = resolve(u)
    print("在播:", info["live"], "| 主播:", info["nick"], "| 快手号:", info["web_rid"],
          "| 本场:", info["room_id"])
    print("标题:", info["title"], "| 原因:", info["reason"], "| 确定:", info["sure"])
    print("主播地址:", home_of(info)[:130])
    if info["live"]:
        url, q = pick_url(info, "auto")
        print("选中:", q, "->", url[:110], "...")
        if "-t" in sys.argv:
            print("试录:", probe(url))
