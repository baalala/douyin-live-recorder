#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抖音直播解析：分享链接 → 各档清晰度流地址 + 主播信息

原理（不登录、不签名）：
    https://v.douyin.com/xxxx/  302 →
    https://webcast.amemv.com/douyin/webcast/reflow/<room_id>
    这个 H5 页的 HTML 里直接带着 pull-*.douyincdn.com/third/stream-<id>_or4.flv?expire=..&sign=..
    地址带签名会过期，所以每次开录一段之前都要重新解析一遍。

对外就三个函数：pick_url() / resolve() / extract_url()
"""
import glob
import html as _html
import json
import os
import re
import subprocess
import time

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36")
REFERER = "https://webcast.amemv.com/"

# 清晰度：从高到低。抖音一场直播不一定给全六档。
QUALITY = [("or4", "原画"), ("uhd", "超清"), ("hd", "高清"),
           ("sd", "标清"), ("ld", "流畅"), ("md", "极速")]
QNAME = dict(QUALITY)
ORDER = [q for q, _ in QUALITY]

CKJAR = os.path.expanduser("~/.cache/douyin_ttwid.txt")


class LiveError(Exception):
    """解析失败。message 直接给用户看，所以写得像人话。
    ended=True 表示确认是下播了（不是网络问题），调用方该收尾而不是重试。"""

    def __init__(self, msg, ended=False):
        super().__init__(msg)
        self.ended = ended


def extract_url(text):
    """从分享文案里抠出链接（她粘过来的通常带一堆杂字）。"""
    # 别要求结尾带 /，那样 live.douyin.com/123456 这种会把房间号整段吞掉
    m = re.search(r'https?://[^\s\u3000\uff0c\u3001\u3002"\'<>]{4,300}', text or "")
    if not m:
        return ""
    return m.group(0).rstrip(".,;:!?\u3001\u3002\uff0c\uff1b")


def _unesc(s):
    """页面里的 JSON 是双重转义的，还原成正好能正则的形状。"""
    for _ in range(6):
        s = s.replace("\\\\\\\\", "\\\\").replace('\\\\"', '"').replace("\\u0026", "&")
    return _html.unescape(s)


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


FLV_RE = re.compile(r'https?://pull-[^"\'\s\\]*?stream-\d+_([a-z0-9]+)\.flv\?[^"\'\s\\]*')
# HLS 有两种写法：.../<q>.m3u8 和 .../<q>/playlist.m3u8（12-30 菲菲公主那场全是后者，
# 老的只认 .m3u8 直接抠空，网页预览就变成"这一档只给了 flv"）
HLS_RE = re.compile(
    r'https?://pull-[^"\'\s\\]*?stream-\d+_([a-z0-9]+)(?:/[^"\'\s\\?]+)?\.m3u8\?[^"\'\s\\]*')
# 页面是 JSON 字符串，里面的 & 被转成 \u0026（有时套两层反斜杠），不还原就截在 keeptime 上，
# 拿到的地址少了 wsSecret 签名 → 403
ESCAPED_AMP = re.compile(r"\\+u0026")


def _grab_streams(page):
    flv, hls = {}, {}
    page = ESCAPED_AMP.sub("&", page)
    for rx, bag in ((FLV_RE, flv), (HLS_RE, hls)):
        for m in rx.finditer(page):
            q, u = m.group(1), m.group(0)
            # 同档留参数最全的那条
            if q not in bag or len(u) > len(bag[q]):
                bag[q] = u
    return flv, hls


# 页面里的 JSON 转义层数不固定（引号前面可能是 0~4 个反斜杠），所以每个引号位
# 都留出反斜杠的余量；但结构必须还是 "key":"value"，不然会误抓到页面脚本里的
# 同名变量（title 就中过招，抠出了一截 JS）。
_ESC = r'\\{0,4}'
_Q = _ESC + '"'


def _jstr(page, key, maxlen=80):
    pat = (_Q + key + _Q + _ESC + r':' + _ESC + _Q +
           r'([^"' + '\\\\' + r']{1,%d})' % maxlen + _ESC + _Q)
    m = re.search(pat, page)
    return m.group(1) if m else ""


def _jnum(page, key):
    m = re.search(_Q + key + _Q + _ESC + r':\s*(\d{1,4})', page)
    if m:
        return int(m.group(1))
    m = re.search(key + r'[^\w\d]{0,6}(\d{1,4})', page)
    return int(m.group(1)) if m else None


def _grab_text(page, room_id_from_url=""):
    """昵称 / 标题 / 房间号 / 封面。页面结构变了几次，所以每个字段都留好几路。"""
    nick = _jstr(page, "nickname", 40)
    if not nick:
        m = re.search(r'<title>[^<]*?([\w\u4e00-\u9fff][^<]{0,40}?)的直播</title>', page)
        if m:
            nick = m.group(1)
    if not nick:
        m = re.search(r'【(.{1,30}?)】正在直播', page)
        if m:
            nick = m.group(1)

    title = _jstr(page, "title", 80)

    rid = room_id_from_url
    if not rid:
        m = re.search(r'/reflow/(\d{6,20})', page) or \
            re.search(r'"room_id"\s*:\s*"?(\d{6,20})', page) or \
            re.search(r'"room_id_str"\s*:\s*"(\d{6,20})"', page)
        if m:
            rid = m.group(1)

    # 房间状态：2 是直播中，4 是已结束。下播之后页面照样吐流地址、文案还写"正在直播"，
    # 只有这个字段不骗人。
    status = _jnum(page, "status")

    cover = ""
    m = re.search(r'"url_list"\s*:\s*\["(https:[^"]+)"', page)
    if m:
        cover = m.group(1)

    return nick.strip(), title.strip(), rid, cover.replace("\\u0026", "&"), status


def stream_alive(url, timeout=8):
    """HEAD 一眼这条流：跟完跳转还是 200 才算在播。
    两个坑：① 页面里有流地址不等于在播，下播之后照样吐 5 档；
    ② 抖音 CDN 用 302 做就近调度，不跟跳转会把在播的误判成下播。
    用 HEAD 是为了不去收直播流的数据（一收就是几 MB，手机流量伤不起）。"""
    try:
        out = subprocess.run(
            ["curl", "-sSI", "-L", "-m", str(timeout), "-A", UA,
             "-H", "Referer: " + REFERER, url],
            capture_output=True, timeout=timeout + 8)
        codes = re.findall(r"HTTP/[\d.]+ (\d{3})", out.stdout.decode("utf-8", "ignore"))
        return bool(codes) and codes[-1] == "200"
    except Exception:
        return True   # 探测本身失败（断网等）不能当成下播，宁可不收尾


def probe_live(flvs, tries=2):
    """按清晰度顺序最多实探 tries 条，全空才判定没在播。"""
    urls = [flvs[q] for q in ORDER if q in flvs][:tries]
    if not urls:
        return True
    return any(stream_alive(u) for u in urls)


def _fetch_page(url, timeout=25, tries=3):
    """抖音有时会先回一个空壳页（没流、没状态、没昵称），带 cookie 再跳一次就有货。
    返回 (最终地址, 已还原转义的正文)。"""
    final, body = "", ""
    for i in range(tries):
        final, page = _curl(url, timeout)
        body = _unesc(page)
        if "stream-" in body or '"status"' in body or "status\\" in page or len(page) > 30000:
            return final, body
        if i < tries - 1:
            time.sleep(1.5)
    return final, body


def reflow_url(room_id):
    return "https://webcast.amemv.com/douyin/webcast/reflow/%s" % room_id


# -------------------------------------------------------- 主播主页（换场也能查）
# 上面那个 reflow 地址里的房间号是**一场一个**的（欣馨子 12-12 这场是
# 7718381372347403059，12-06 那场是另一个号），下播再开播就换新的，死盯着旧地址
# 只会一直读到 status=4。而 live.douyin.com/{固定房间号} 的 SSR 永远指向她
# **最新那一场**，不用登录也不用 a_bogus，所以判断"开播了没"得走这一页。
def home_url(web_rid):
    return "https://live.douyin.com/%s" % web_rid


def room_of(info):
    """任务该存的地址：这一场的 reflow 页。"""
    return reflow_url(info["room_id"]) if info.get("room_id") else (info.get("page") or "")


def home_of(info):
    """主播的固定地址（收藏存这个）：知道 web_rid 就存主播主页。"""
    wr = info.get("web_rid") or ""
    return home_url(wr) if wr else room_of(info)


def web_rid_of(url):
    """从 live.douyin.com/735643180422 这种地址里取主播的固定房间号。"""
    m = re.search(r'live\.douyin\.com/(\d{6,20})', url or "")
    if not m:
        m = re.search(r'[?&]web_rid=(\d{6,20})', url or "")
    return m.group(1) if m else ""


def anchor_ids(page):
    """reflow 页里主播的固定房间号和 sec_uid（这页是驼峰命名，主页是下划线）。"""
    return _jstr(page, "webRid", 20), _jstr(page, "secUid", 100)


def home_probe(url, timeout=25):
    """查主播最新一场的状态。拿不到房间数据返回 None（页面被换成空壳/风控）。

    注意 `roomInfo` 在这页里出现好几次（头一个是 store 的空壳 `roomInfo:{}`），
    所以要逐个窗口试，直到同时抠到房间号和状态才算数。
    """
    wr = web_rid_of(url) or ((url or "").strip() if (url or "").strip().isdigit() else "")
    if not wr:
        return None
    try:
        _final, body = _fetch_page(home_url(wr), timeout)
    except LiveError:
        return None
    for m in re.finditer("roomInfo", body):
        win = body[m.start():m.start() + 9000]
        rid = _jstr(win, "id_str", 20)
        st = _jnum(win, "status")
        if rid and st is not None:
            return {"live": st == 2, "status": st, "room_id": rid,
                    "web_rid": _jstr(win, "web_rid", 20) or wr,
                    "nick": _jstr(win, "nickname", 40),
                    "title": _jstr(win, "title", 80),
                    "sec_uid": _jstr(win, "sec_uid", 100),
                    "flv": {}, "hls": {}, "best": "", "cover": "",
                    "page": home_url(wr), "ended": st != 2, "sure": True,
                    "reason": "" if st == 2 else "主播没在播（状态 %s）" % st}
    return None


def fav_state(url, timeout=25):
    """收藏轮询用的省流量版：知道固定房间号就只取主页那一页（一次请求），
    不再多跑一遍 reflow 去抠流地址；主页被风控就退回完整解析。"""
    if web_rid_of(url):
        st = home_probe(url, timeout)
        if st:
            return st
    return resolve(url, timeout)


def resolve(url, timeout=25):
    """解析一次。返回 dict：
        live(bool) nick title room_id web_rid sec_uid flv{} hls{} best cover page sure
    没在播 / 下播了 → live=False（能拿到房间号就照样带回来）。
    sure=False 表示"这次没查到"（风控空壳页、探测本身失败），不能当成主播下播。
    地址可以是分享短链、reflow/<这一场的房间号>，也可以是 live.douyin.com/<固定房间号>。
    """
    # 同上：链接在文案开头时以前会整段当 URL 丢给 curl，这里一律先抠链接
    url = extract_url(url) or (url or "").strip()
    if not url:
        raise LiveError("没找到链接，请粘贴抖音的直播分享内容")

    # 给的是固定房间号（收藏里存的就是这种）：先查她最新那一场，别再拿旧场次说事
    wr0 = web_rid_of(url)
    if wr0:
        st = home_probe(url, timeout)
        if st and not st["live"]:
            return st
        if st:
            url = reflow_url(st["room_id"])

    rid = ""
    m = re.search(r'/reflow/(\d{6,20})', url)
    if m:
        rid = m.group(1)

    final, body = _fetch_page(url, timeout)
    m2 = re.search(r'/reflow/(\d{6,20})', final)
    if m2:
        rid = m2.group(1)
    flv, hls = _grab_streams(body)

    # 短链跳到的是 live.douyin.com 时页面里可能没流，再走一次 reflow
    if not flv and not hls:
        nick, title, rid2, cover, status = _grab_text(body, rid)
        rid = rid or rid2
        if rid:
            try:
                f2, body2 = _fetch_page(reflow_url(rid), timeout)
                flv, hls = _grab_streams(body2)
                if flv or hls or _jnum(body2, "status") is not None:
                    final, body = f2, body2
            except LiveError:
                pass

    nick, title, rid2, cover, status = _grab_text(body, rid)
    rid = rid or rid2
    wr, sec = anchor_ids(body)
    wr = wr or wr0
    # 每个返回都带上主播的固定身份，收藏那边好把链接换成主页地址
    who = {"web_rid": wr, "sec_uid": sec}

    ended = status not in (None, 2)
    if not flv and not hls:
        if not nick:
            nick = "未知主播"
        shell = len(body) < 3000
        return dict({"live": False, "nick": nick, "title": title, "room_id": rid,
                     "flv": {}, "hls": {}, "best": "", "cover": cover,
                     "page": final, "ended": ended and not shell,
                     # 空壳页不算"查到了没在播"，别让收藏把在播的主播误标成下播
                     "sure": not shell,
                     "reason": "直播已结束" if ended and not shell else (
                         "抖音没给页面内容，可能被限流了，过一分钟再试"
                         if shell else "这个直播间没在播")}, **who)

    have = [q for q in ORDER if q in flv] or [q for q in ORDER if q in hls]
    if ended:
        return dict({"live": False, "nick": nick or "未知主播", "title": title,
                     "room_id": rid, "flv": flv, "hls": hls, "best": have[0],
                     "cover": cover, "page": final, "ended": True, "sure": True,
                     "reason": "直播已结束（状态 %s）" % status}, **who)
    # status 明确说在播就信它，别拿探测结果去推翻（探测抖一下就把人录到一半停掉更糟）；
    # 只有页面没给 status 的时候才实探一条流兜底。
    if status is None and not probe_live(flv or hls):
        return dict({"live": False, "nick": nick or "未知主播", "title": title,
                     "room_id": rid, "flv": flv, "hls": hls, "best": have[0],
                     "cover": cover, "page": final, "ended": False, "sure": False,
                     "reason": "流地址探不通（可能刚下播，也可能只是探抖了一下）"}, **who)
    return dict({"live": True, "nick": nick or "未知主播", "title": title,
                 "room_id": rid, "flv": flv, "hls": hls, "best": have[0],
                 "cover": cover, "page": final, "ended": False, "sure": True,
                 "reason": ""}, **who)


def pick_url(info, want="auto"):
    """按用户选的档位取一条地址，取不到就降级。返回 (url, 档位)。"""
    order = ORDER if want in ("", "auto") else ([want] + ORDER)
    for q in order:
        if q in info["flv"]:
            return info["flv"][q], q
    for q in order:
        if q in info["hls"]:
            return info["hls"][q], q
    raise LiveError("这一场没有可用的流地址")


def probe(url, seconds=6):
    """自测用：真去拉几秒流，验证地址能落地。"""
    d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(d, exist_ok=True)
    tmp = os.path.join(d, "probe_%d.flv" % int(time.time()))  # Termux 的 /tmp 是只读的
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
           "-user_agent", UA, "-headers", "Referer: " + REFERER + "\r\n",
           "-rw_timeout", "15000000", "-i", url,
           "-t", str(seconds), "-c", "copy", "-y", tmp]
    r = subprocess.run(cmd, capture_output=True, timeout=seconds + 40)
    size = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    err = r.stderr.decode("utf-8", "ignore")[-300:]
    return r.returncode, size, err


if __name__ == "__main__":
    import sys
    u = " ".join(sys.argv[1:]) or "https://v.douyin.com/6DfDkBXmwD0/"
    info = resolve(extract_url(u) or u)
    print("在播:", info["live"], "| 主播:", info["nick"], "| 房间:", info["room_id"])
    print("标题:", info["title"], "| 原因:", info["reason"])
    if info["live"]:
        print("档位:", ", ".join("%s(%s)" % (q, QNAME.get(q, q)) for q in ORDER
                                if q in info["flv"] or q in info["hls"]))
        url, q = pick_url(info, "auto")
        print("选中:", q, "->", url[:110], "...")
        if "-t" in sys.argv:
            sys.argv.remove("-t")
            print("试录:", probe(url))
