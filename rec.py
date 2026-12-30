#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""直播录制台 —— 跑在 Termux 上的抖音 / 快手直播录制 + 网页管理

    bash start.sh          # 起服务
    http://127.0.0.1:8788  # 手机上打开；局域网用 http://<手机IP>:8788

只吃标准库 + ffmpeg。分片录制：每段结束重新解析流地址（两家的地址都带签名会过期），
所以断流、换 CDN、录几小时都不会挂；暂停/断电最多丢最后一段。
成品写满 part_mb（默认 1GB）会自动合成一个 mp4，并新建任务接着录下一段。
平台由链接自己认（sources.py），任务/收藏里存 src，之后一路都按那个源解析。
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

import douyin
import ks
import sources
from douyin import LiveError
from sources import MODS as SRC

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
SEGDIR = os.path.join(DATA, "segs")
STATE_F = os.path.join(DATA, "state.json")
LOG_F = os.path.join(DATA, "log.txt")
ERR_F = os.path.join(DATA, "ffmpeg.txt")
VERSION = "1.10"

MB = 1024 * 1024
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

CONF_DEFAULT = {
    "port": 8788,
    "seg_minutes": 10,
    "quality": "auto",
    "fav_minutes": 5,
    "min_free_mb": 1500,
    "part_mb": 1024,          # 单个成品到 1GB 就合成，然后新建任务接着录；0 = 不切
    "keep_segs": False,
    "notify": True,
    "out_dir": "",
}
STATE_CN = {"rec": "录制中", "paused": "已暂停", "ending": "合成中",
            "done": "已完成", "failed": "出错了", "starting": "准备中"}
# 连续失败后的退避（秒），最后停在 300 不再涨
BACKOFF = [5, 10, 20, 40, 80, 160, 300]

L = threading.RLock()
RUN = {}          # task_id -> {proc, seg_start, seg_path, errh, last_bytes, rate}
SPLITTING = set()  # 正在做「满 1GB 分段」的任务，防 worker 和网页按钮撞车
LOGQ = deque(maxlen=400)
DB = {"tasks": [], "favs": [], "hist": [], "conf": dict(CONF_DEFAULT)}


# ---------------------------------------------------------------- 基础设施
def conf():
    return DB["conf"]


def out_dir():
    d = conf().get("out_dir")
    if d:
        d = os.path.expanduser(d)
    else:
        d = guess_out()
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def guess_out():
    root = os.path.expanduser("~")
    for base in (os.path.join(root, "storage/shared"), "/sdcard",
                 os.path.join(root, "storage/downloads"), root):
        for sub in ("Download", "download", "Downloads", "DCIM"):
            p = os.path.join(base, sub)
            if os.path.isdir(p) and os.access(p, os.W_OK):
                return os.path.join(p, "直播录制")
    return os.path.join(root, "downloads/直播录制")


def log(msg, echo=True):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    LOGQ.append(line)
    if echo:
        print(line, flush=True)
    try:
        with open(LOG_F, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%m-%d %H:%M:%S] ") + msg + "\n")
    except Exception:
        pass


def notify(msg):
    if not conf().get("notify"):
        return
    if shutil.which("termux-notification"):
        try:
            subprocess.run(["termux-notification", "--title", "直播录制",
                            "--content", msg, "--id", "liverec"], timeout=8)
        except Exception:
            pass


def save():
    tmp = STATE_F + ".tmp"
    try:
        with L:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(DB, f, ensure_ascii=False, indent=1)
            os.replace(tmp, STATE_F)
    except Exception as e:
        log("存状态失败: %s" % e, echo=False)


def load():
    for p in (DATA, SEGDIR):
        os.makedirs(p, exist_ok=True)
    if os.path.exists(STATE_F):
        try:
            with open(STATE_F, encoding="utf-8") as f:
                got = json.load(f)
            DB["tasks"] = got.get("tasks", [])
            DB["favs"] = got.get("favs", [])
            DB["hist"] = got.get("hist", [])
            DB["conf"].update(got.get("conf", {}))
        except Exception as e:
            log("state.json 读坏了: %s" % e)
    # 重启后不可能有进程在跑：把录制中改成暂停，等用户点继续
    for t in DB["tasks"]:
        if t["state"] in ("rec", "ending", "starting"):
            t["state"] = "paused"
            t["note"] = "服务重启过，已停在上次的位置"


def new_id(p):
    return "%s%d" % (p, int(time.time() * 1000) % 100000000)


def safe(name, limit=48):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", (name or "")).strip(" .")
    name = re.sub(r"\s+", " ", name)
    return (name or "未知主播")[:limit]


def free_mb():
    try:
        return shutil.disk_usage(out_dir()).free // MB
    except Exception:
        return shutil.disk_usage(os.path.expanduser("~")).free // MB


def fmt_dur(sec):
    sec = int(max(0, sec))
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def fmt_bytes(b):
    b = float(b or 0)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if b < 1024 or u == "TB":
            return "%.1f %s" % (b, u) if u != "B" else "%d B" % b
        b /= 1024


# ---------------------------------------------------------------- 录制核心
def src_of(obj):
    """这个任务/收藏归哪个平台管（老数据没 src 就按链接认，默认抖音）。"""
    key = obj.get("src") or sources.which(obj.get("url", "")) or "douyin"
    return SRC.get(key, douyin)


def find(tid):
    for t in DB["tasks"]:
        if t["id"] == tid:
            return t
    return None


def task_dur(t):
    if t.get("final_sec") is not None:
        return t["final_sec"]
    sec = sum(s.get("sec", 0) for s in t["segs"])
    r = RUN.get(t["id"])
    if r and r.get("seg_start"):
        sec += time.time() - r["seg_start"]
    return sec


def task_bytes(t):
    if t.get("final_bytes") is not None:
        return t["final_bytes"]
    n = sum(s.get("bytes", 0) for s in t["segs"])
    r = RUN.get(t["id"])
    if r and os.path.exists(r.get("seg_path", "")):
        try:
            n += os.path.getsize(r["seg_path"])
        except Exception:
            pass
    return n


def refresh_info(t, why="开录"):
    """解析一次，把主播名/房间号/实际档位更新回来，并把链接固化成主播的固定地址。"""
    m = src_of(t)
    info = m.resolve(t["url"])
    if not info["live"]:
        raise LiveError(info["reason"] or "没在播", ended=bool(info.get("ended")))
    if info["nick"] and info["nick"] != "未知主播":
        t["nick"] = info["nick"]
    t["title"] = info.get("title") or t.get("title") or ""
    if info.get("room_id"):
        t["room_id"] = info["room_id"]
    if info.get("web_rid"):
        t["web_rid"] = info["web_rid"]
    fix = m.room_of(info)
    if fix:
        t["url"] = fix
    want = t["quality"]
    # 连着几次拉不到流就换一档：抖音是降清晰度，快手是换线路
    if want == "auto" and t.get("fail", 0) >= 2:
        cur = t.get("q_used", "")
        if cur in m.ORDER:
            i = m.ORDER.index(cur)
            if i + 1 < len(m.ORDER):
                want = m.ORDER[i + 1]
                log("… %s 连续 %d 次取不到流，换成 %s 试试" %
                    (t["nick"], t["fail"], m.QNAME.get(want, want)))
    url, q = m.pick_url(info, want)
    t["q_used"] = q
    return url


def start_seg(t):
    now = time.time()
    m = src_of(t)
    if t.get("next", 0) > now:
        return
    fm = free_mb()
    if fm < conf()["min_free_mb"]:
        t["state"] = "paused"
        t["note"] = "磁盘只剩 %s，先腾地方" % fmt_bytes(fm * MB)
        log("⚠ %s %s" % (t["nick"], t["note"]))
        notify(t["note"])
        return
    try:
        url = refresh_info(t)
    except LiveError as e:
        if getattr(e, "ended", False):
            log("▼ %s 下播了，自动收尾合成" % t["nick"])
            notify("%s 下播了，正在合成" % t["nick"])
            t["state"] = "ending"
            t["note"] = "主播已下播，自动结束"
            save()
            return
        t["fail"] = t.get("fail", 0) + 1
        t["note"] = str(e)
        t["next"] = now + BACKOFF[min(t["fail"] - 1, len(BACKOFF) - 1)]
        log("✗ %s 解析失败(%d): %s" % (t["nick"], t["fail"], e))
        if t["fail"] >= 8:
            t["state"] = "failed"
            t["note"] = "连续解析失败：%s；可以点合成保住已录部分" % e
        return
    t["fail"] = 0
    t["note"] = ""
    d = os.path.join(SEGDIR, t["id"])
    os.makedirs(d, exist_ok=True)
    n = len(t["segs"]) + 1
    path = os.path.join(d, "seg%04d.flv" % n)
    seg_sec = max(60, int(conf()["seg_minutes"]) * 60)
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error",
           "-user_agent", m.UA, "-headers", "Referer: " + m.REFERER + "\r\n",
           "-rw_timeout", "30000000", "-reconnect", "1",
           "-reconnect_streamed", "1", "-reconnect_delay_max", "12",
           "-i", url, "-t", str(seg_sec), "-c", "copy", "-f", "flv", "-y", path]
    try:
        errh = open(ERR_F, "ab")
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=errh,
                                start_new_session=True)
    except Exception as e:
        t["note"] = "ffmpeg 起不来: %s" % e
        t["state"] = "failed"
        log("✗ %s %s" % (t["nick"], t["note"]))
        return
    RUN[t["id"]] = {"proc": proc, "errh": errh, "seg_path": path, "seg_n": n,
                    "seg_start": time.time(), "seg_sec": seg_sec,
                    "last_bytes": 0, "rate": 0, "at": now}
    log("● %s 第%d段 开始（%s，%.0f分钟/段）" %
        (t["nick"], n, m.QNAME.get(t["q_used"], t["q_used"]), seg_sec / 60.0))


def probe_dur(path):
    """读成品真实时长（ffprobe 只读头，很轻）。"""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                              "format=duration", "-of", "csv=p=0", path],
                             capture_output=True, timeout=30).stdout
        return int(float(out.decode("utf-8", "ignore").strip() or 0))
    except Exception:
        return None


def close_seg(t, rc):
    r = RUN.pop(t["id"], None)
    if not r:
        return
    try:
        r["errh"].close()
    except Exception:
        pass
    path = r["seg_path"]
    size = os.path.getsize(path) if os.path.exists(path) else 0
    spent = time.time() - r["seg_start"]
    # 名义时长不准（ffmpeg 起进程、探流那几秒没画面），直接读文件里的实际时长
    sec = probe_dur(path) if size >= 4096 else 0
    if not sec:
        sec = int(min(spent, r["seg_sec"]))
    if size < 4096:
        try:
            os.remove(path)
        except Exception:
            pass
        if isinstance(rc, str):
            log("· %s 第%d段没收到数据（%s）" % (t["nick"], r["seg_n"], rc))
            return
        t["fail"] = t.get("fail", 0) + 1
        t["note"] = "这一段没收到数据（退出码 %s）" % rc
        t["next"] = time.time() + BACKOFF[min(t["fail"] - 1, len(BACKOFF) - 1)]
        log("✗ %s 第%d段空，%d 秒后重试" % (t["nick"], r["seg_n"],
                                          t["next"] - time.time()))
        return
    t["segs"].append({"n": r["seg_n"], "file": os.path.basename(path),
                      "bytes": size, "sec": sec, "t": int(r["seg_start"])})
    t["bytes"] = sum(s["bytes"] for s in t["segs"])
    log("✓ %s 第%d段 完成（%s，%s）" %
        (t["nick"], r["seg_n"], fmt_bytes(size), fmt_dur(sec)))


def kill_seg(tid, wait=8):
    r = RUN.get(tid)
    if not r:
        return
    p = r.get("proc")
    if p and p.poll() is None:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGINT)
        except Exception:
            try:
                p.terminate()
            except Exception:
                pass
        end = time.time() + wait
        while p.poll() is None and time.time() < end:
            time.sleep(0.3)
        if p.poll() is None:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass


def merge(t):
    """分片 → 一个 mp4。concat 失败就逐片单独存，别全丢。"""
    segs = sorted([s for s in t["segs"]
                   if os.path.exists(os.path.join(SEGDIR, t["id"], s["file"]))],
                  key=lambda s: s["n"])
    if not segs:
        t["state"] = "done"
        t["note"] = "没录到任何内容"
        return
    out = out_dir()
    stamp = time.strftime("%Y-%m-%d_%H-%M", time.localtime(t["started"]))
    part = int(t.get("part", 1) or 1)
    base = "%s_%s" % (safe(t["nick"]), stamp) + ("" if part < 2 else "_%d" % part)
    name = base + ".mp4"
    k = 2
    while os.path.exists(os.path.join(out, name)):
        name = "%s(%d).mp4" % (base, k)
        k += 1
    dest = os.path.join(out, name)
    d = os.path.join(SEGDIR, t["id"])
    listf = os.path.join(d, "concat.txt")
    with open(listf, "w") as f:
        for s in segs:
            f.write("file '%s'\n" % os.path.join(d, s["file"]))
    cmd = [FFMPEG, "-hide_banner", "-loglevel", "error", "-f", "concat",
           "-safe", "0", "-i", listf, "-c", "copy",
           "-movflags", "+faststart", "-y", dest]
    r = subprocess.run(cmd, capture_output=True, timeout=1800)
    sec = sum(s["sec"] for s in segs)
    if r.returncode == 0 and os.path.exists(dest) and os.path.getsize(dest) > 1024:
        real = probe_dur(dest) or sum(s["sec"] for s in segs)
        t["state"] = "done"
        t["out"] = dest
        t["note"] = ""
        t["final_sec"] = real
        t["final_bytes"] = os.path.getsize(dest)
        t["stopped"] = time.time()
        with L:
            DB["hist"].insert(0, {"name": name, "path": dest,
                                  "bytes": os.path.getsize(dest),
                                  "sec": real, "nick": t["nick"], "part": part,
                                  "q": t.get("q_used", ""), "t": int(t["started"])})
            DB["hist"] = DB["hist"][:200]
        log("★ %s 合成完成 %s (%s)" % (t["nick"], name,
                                     fmt_bytes(os.path.getsize(dest))))
        notify("%s 录好了：%s" % (t["nick"], name))
        if not conf().get("keep_segs"):
            shutil.rmtree(d, ignore_errors=True)
            t["segs"] = []
    else:
        err = r.stderr.decode("utf-8", "ignore")[-200:]
        log("✗ %s 合成失败：%s，改成分片单独存" % (t["nick"], err))
        ok = 0
        for i, s in enumerate(segs, 1):
            one = os.path.join(out, "%s_p%02d.mp4" % (base, i))
            r2 = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error",
                                 "-i", os.path.join(d, s["file"]),
                                 "-c", "copy", "-movflags", "+faststart",
                                 "-y", one], capture_output=True, timeout=900)
            if r2.returncode == 0 and os.path.exists(one):
                ok += 1
                DB["hist"].insert(0, {"name": os.path.basename(one), "path": one,
                                      "bytes": os.path.getsize(one), "part": part,
                                      "sec": s["sec"], "nick": t["nick"],
                                      "q": t.get("q_used", ""), "t": s["t"]})
        t["state"] = "done"
        t["note"] = "整片合成失败，已存 %d 个分片 mp4" % ok
    save()


def worker():
    last_save = 0.0
    while True:
        now = time.time()
        with L:
            todo = [t for t in DB["tasks"] if t["state"] in ("rec", "ending")]
        for t in todo:
            try:
                step(t, now)
            except Exception as e:
                log("内部错误 %s: %s" % (t.get("nick"), e), echo=False)
                t["note"] = "内部错误：%s" % e
        if todo and now - last_save > 30:
            last_save = now
            save()
        time.sleep(2)


def step(t, now):
    if t["state"] == "ending":
        kill_seg(t["id"])
        if t["id"] in RUN:
            close_seg(t, "手动结束")
        merge(t)
        t["stopped"] = time.time()
        return
    # 正在做分段收尾的任务，worker 先别插一脚（否则会给它重新起一段）
    if t["id"] in SPLITTING:
        return
    # 成品写满（默认 1GB）：合成这一段，另起一个新任务接着录
    cap = part_cap()
    if cap and task_bytes(t) >= cap and (t["id"] in RUN or t.get("segs")):
        split_part(t)
        return
    r = RUN.get(t["id"])
    if r:
        p = r["proc"]
        rc = p.poll()
        if rc is None:
            path = r["seg_path"]
            try:
                size = os.path.getsize(path)
            except Exception:
                size = 0
            dt = now - r.get("at", now)
            if dt > 0:
                r["rate"] = max(0, (size - r["last_bytes"])) * 8 / dt
            r["last_bytes"], r["at"] = size, now
            # 段中间也盯一眼，别等录满一整段才发现主播已经下播
            if now - r.get("checked", r["seg_start"]) > 60:
                r["checked"] = now
                try:
                    info = src_of(t).resolve(t["url"])
                    if not info["live"] and not info.get("sure", True):
                        # 只是这一回没查到（限流/壳页），别把还在播的掐掉
                        log("… %s 段中检测没查到（%s），先继续录" %
                            (t["nick"], info.get("reason") or "无原因"), echo=False)
                    elif not info["live"]:
                        log("▼ %s 下播了（段中检测到），收尾合成" % t["nick"])
                        notify("%s 下播了，正在合成" % t["nick"])
                        kill_seg(t["id"])
                        close_seg(t, "下播")
                        t["state"] = "ending"
                        save()
                        return
                    if info.get("title"):
                        t["title"] = info["title"]
                except LiveError:
                    pass
            if now - r["seg_start"] > r["seg_sec"] + 45:
                log("… %s 第%d段超时未退出，强制收尾" % (t["nick"], r["seg_n"]))
                kill_seg(t["id"])
            return
        close_seg(t, rc)
        if rc != 0:
            t["fail"] = t.get("fail", 0) + 1
            if t["fail"] >= 12:
                t["state"] = "failed"
                t["note"] = "连续取不到流，已停；点合成可保住已录部分"
                notify("%s 录制中断了" % t["nick"])
                save()
                return
        return
    if t["state"] == "rec":
        start_seg(t)


# ------------------------------------------------- 成品写满自动分段（她 12-07 要）
def part_cap():
    """单个成品的体积上限（字节）；0 = 不切。"""
    try:
        v = int(float(str(conf().get("part_mb", 1024) or 0)))
    except (TypeError, ValueError):
        v = 0
    return v * MB if v > 0 else 0


def split_part(t, why=""):
    """把已录的分片合成一个成品，再建一个新任务接着录同一个房间。

    调用方保证 t 是 rec（或手动点的 roll）；这里自己负责 kill/close/merge。
    """
    tid = t["id"]
    with L:
        if tid in SPLITTING:          # worker 和网页按钮同时点进来
            return None
        SPLITTING.add(tid)
    try:
        return _split_part(t, why)
    finally:
        with L:
            SPLITTING.discard(tid)


def _split_part(t, why=""):
    tid = t["id"]
    got = task_bytes(t)
    cap = part_cap()
    log("◆ %s 已录 %s%s，先合成这一段，再新建任务接着录" %
        (t["nick"], fmt_bytes(got),
         ("（%s）" % why) if why else
         (("（到 %s 上限）" % fmt_bytes(cap)) if cap else "")))
    notify("%s 录满 %s，正在合成，合成完自动接着录" % (t["nick"], fmt_bytes(got)))
    kill_seg(tid)
    if tid in RUN:
        close_seg(t, "分段收尾")
    if not t.get("segs"):          # 一段数据都没落盘，别切出个空成品
        log("· %s 这一段还没收到数据，先不切" % t["nick"])
        save()
        return None
    t["stopped"] = time.time()
    merge(t)                      # 里面写 hist、把状态设成 done
    done_ok = t["state"] == "done" and t.get("out") and os.path.exists(t["out"])
    if done_ok:
        # 成品已经落到文件列表里了，这张 done 卡片就别留在任务堆里碍事
        with L:
            DB["tasks"] = [x for x in DB["tasks"] if x["id"] != tid]
    # 还挂着别的手动任务时可能正在抢解析配额，失败一次就当还在播，让新任务自己退避重试
    try:
        info = src_of(t).resolve(t["url"])
        live = bool(info.get("live"))
        if not live and not info.get("sure", True):
            live, reason = True, ""      # 只是这次没查到，照样新建任务接着录
        else:
            reason = "" if live else (info.get("reason") or "主播已下播")
    except LiveError as e:
        live, reason = True, ""
        log("… %s 分段后确认状态失败（%s），先接着录，失败了会自动退避" % (t["nick"], e),
            echo=False)
    if not live:
        log("▼ %s %s，不新建任务了" % (t["nick"], reason))
        t["note"] = "已合成，%s" % reason
        save()
        return None
    nt = {"id": new_id("t"), "url": t.get("url", ""),
          "src": t.get("src", "douyin"),
          "room_id": t.get("room_id", ""), "nick": t["nick"],
          "web_rid": t.get("web_rid", ""),
          "title": t.get("title", ""), "quality": t.get("quality", "auto"),
          "q_used": t.get("q_used", ""), "state": "rec",
          "created": time.time(), "started": time.time(),
          "segs": [], "bytes": 0, "fail": 0, "next": 0,
          "note": "接上一个成品，自动续录", "prev": tid,
          "part": int(t.get("part", 1) or 1) + 1,
          "root": t.get("root") or tid}
    with L:
        DB["tasks"].insert(0, nt)
    log("＋ 新建：%s 第%d个成品 接着录%s" % (
        nt["nick"], nt["part"],
        ("（上一段 %s）" % os.path.basename(t["out"])) if done_ok else ""))
    save()
    return nt


# ---------------------------------------------------------------- 收藏主播
def fav_worker():
    while True:
        try:
            with L:
                fs = list(DB["favs"])
            for f in fs:
                if time.time() - f.get("checked", 0) < max(60, conf()["fav_minutes"] * 60):
                    continue
                check_fav(f)
                time.sleep(1.5)
        except Exception as e:
            log("收藏轮询出错: %s" % e, echo=False)
        time.sleep(10)


def check_fav(f, force=False):
    """查一次收藏主播。有固定房间号就走主播主页，她换第几场都能追到。"""
    f["checked"] = time.time()
    m = src_of(f)
    try:
        info = m.fav_state(f["url"])
    except LiveError as e:
        # 网络/限流这类失败不能写成"下播了"，状态原样留着，下一轮再查
        f["note"] = str(e)
        return
    if not info.get("sure", True):
        f["note"] = info.get("reason") or "这次没查到，状态先不动"
        save()
        return
    f["note"] = ""
    if info["nick"] and info["nick"] != "未知主播":
        f["nick"] = info["nick"]
    f["title"] = info.get("title") or ""
    if info.get("cover"):
        f["cover"] = info["cover"]
    if info.get("sec_uid"):
        f["sec_uid"] = info["sec_uid"]
    prev_room = f.get("room_id", "")
    wr = info.get("web_rid") or f.get("web_rid", "")
    if wr:
        f["web_rid"] = wr
        # 存死这一场的地址就是那次 bug 的根，换成主播的固定地址
        f["url"] = m.home_of(info) or f["url"]
    if info.get("room_id"):
        f["room_id"] = info["room_id"]
    elif not wr:
        f["url"] = m.room_of(info) if prev_room else f["url"]
    was = f.get("live")
    f["live"] = bool(info["live"])
    if f["live"] and not was:
        best = info.get("best") or ""
        log("▲ %s 开播了%s" % (f["nick"],
            "（%s）" % m.QNAME.get(best, best) if best else "（房间 %s）" % str(f.get("room_id", ""))[-8:]))
        notify("%s 开播了，去录制台点一下才开录" % f["nick"])
    elif f["live"] and was and prev_room and f.get("room_id") and prev_room != f["room_id"]:
        log("↻ %s 换了新场次（房间 %s）" % (f["nick"], str(f["room_id"])[-8:]))
    elif not f["live"] and was:
        log("▼ %s 下播了" % f["nick"])
    save()


# ---------------------------------------------------------------- 预览直播
def preview(fid, quality="auto"):
    """取收藏主播这一场的播放地址，给网页上的「预览」用。

    只解析、不开录、也不经过本机转发：抖音那两套 CDN（pull-hls-* / pull-flv-*）
    实测都回 `Access-Control-Allow-Origin: *`，浏览器可以直接跨域拉，
    所以页面拿 m3u8 交给 hls.js 播就行。地址带 expire，过期了点「换链接重连」重取。
    """
    f = next((x for x in DB["favs"] if x["id"] == fid), None)
    if not f:
        raise LiveError("收藏里没有这个")
    m = src_of(f)
    info = m.resolve(f["url"])
    if not info["live"]:
        raise LiveError(info["reason"] or "%s 现在没在播" % f["nick"])
    have = [q for q in m.ORDER if q in info["flv"] or q in info["hls"]]
    # 预览要的档位没有时先往低找（省流量），低档也没有才往高走；录制那边仍旧用 pick_url
    if quality in m.ORDER:
        i = m.ORDER.index(quality)
        order = m.ORDER[i:] + m.ORDER[:i]
    else:
        order = m.ORDER
    pick = next((q for q in order if q in info["hls"]), None)
    if not pick:                      # 这场只给了 flv，也照样报出去（页面会提示换个档）
        pick = next((q for q in order if q in info["flv"]), None)
    if not pick:
        raise LiveError("这一场没吐出能播的地址")
    if info.get("web_rid"):
        f["web_rid"] = info["web_rid"]
        f["url"] = m.home_of(info) or f["url"]
    if info.get("room_id"):
        f["room_id"] = info["room_id"]
    if info.get("cover"):
        f["cover"] = info["cover"]
    f["title"] = info.get("title") or f.get("title", "")
    f["live"] = True
    save()
    return {"nick": info["nick"] or f["nick"], "title": info.get("title", ""),
            "q": pick, "q_cn": m.QNAME.get(pick, pick),
            "hls": info["hls"].get(pick, ""), "flv": info["flv"].get(pick, ""),
            "qualities": [[q, m.QNAME.get(q, q), "hls" if q in info["hls"] else "flv"]
                          for q in have],
            "room_id": info.get("room_id", ""), "page": info.get("page", "")}


# ---------------------------------------------------------------- 操作入口
def add_task(text, quality="auto"):
    url = douyin.extract_url(text) or text.strip()
    if not url:
        raise LiveError("没找到链接，把直播分享的那段话整段粘进来就行")
    key = sources.which(text) or sources.which(url) or "douyin"
    m = SRC[key]
    info = m.resolve(url)
    if not info["live"]:
        raise LiveError(info["reason"] or "这个直播间现在没在播")
    _, q = m.pick_url(info, quality)
    t = {"id": new_id("t"), "src": key,
         "url": m.room_of(info) or url,
         "room_id": info.get("room_id", ""), "nick": info["nick"],
         "web_rid": info.get("web_rid", ""),
         "title": info.get("title", ""), "quality": quality, "q_used": q,
         "state": "rec", "created": time.time(), "started": time.time(),
         "segs": [], "bytes": 0, "fail": 0, "note": "", "next": 0, "part": 1}
    with L:
        DB["tasks"].insert(0, t)
    log("＋ 新建：%s（%s · %s）" % (t["nick"], sources.name(key), m.QNAME.get(q, q)))
    save()
    return t


def add_fav(text):
    key = sources.which(text) or "douyin"
    url = douyin.extract_url(text) or text.strip()
    if not url:
        raise LiveError("没找到链接")
    m = SRC[key]
    info = m.resolve(url)
    wr = info.get("web_rid") or ""
    for f in DB["favs"]:
        same_wr = wr and f.get("web_rid") == wr and f.get("src", "douyin") == key
        same_room = info.get("room_id") and f.get("room_id") == info["room_id"]
        if same_wr or same_room:
            raise LiveError("已经收藏过 %s 了" % f["nick"])
    f = {"id": new_id("f"), "src": key, "nick": info["nick"],
         "title": info.get("title", ""),
         "url": m.home_of(info) or (m.room_of(info) or url),
         "room_id": info.get("room_id", ""), "web_rid": wr,
         "cover": info.get("cover", ""),
         "sec_uid": info.get("sec_uid", ""), "live": bool(info["live"]),
         "added": time.time(), "checked": time.time(), "note": ""}
    with L:
        DB["favs"].insert(0, f)
    log("☆ 收藏：%s（%s · %s）" % (f["nick"], sources.name(key),
                                  "在播" if f["live"] else "没在播"))
    save()
    return f


def act(tid, what):
    t = find(tid)
    if not t:
        raise LiveError("任务不在了")
    if what == "pause":
        kill_seg(tid)
        if tid in RUN:
            close_seg(t, "暂停")
        t["state"] = "paused"
        t["note"] = "手动暂停"
        log("‖ %s 已暂停" % t["nick"])
    elif what == "resume":
        t["state"] = "rec"
        t["fail"] = 0
        t["next"] = 0
        t["note"] = ""
        if not t["started"]:
            t["started"] = time.time()
        log("▶ %s 继续录" % t["nick"])
    elif what == "stop":
        t["state"] = "ending"
        log("■ %s 结束并合成" % t["nick"])
    elif what == "del":
        kill_seg(tid)
        if tid in RUN:
            close_seg(t, "删除")
        shutil.rmtree(os.path.join(SEGDIR, tid), ignore_errors=True)
        DB["tasks"] = [x for x in DB["tasks"] if x["id"] != tid]
        RUN.pop(tid, None)
        log("－ 删除任务 %s" % t["nick"])
    elif what == "roll":
        if t["state"] != "rec":
            raise LiveError("只有正在录的任务能切段存档")
        split_part(t, "手动切段")
    elif what == "retry":
        t["state"] = "rec"
        t["fail"] = 0
        t["next"] = 0
        t["note"] = ""
    save()
    return t


def file_list():
    out = out_dir()
    got = {}
    try:
        for n in os.listdir(out):
            if n.lower().endswith((".mp4", ".mkv", ".flv")):
                p = os.path.join(out, n)
                got[n] = {"name": n, "path": p, "bytes": os.path.getsize(p),
                          "mtime": int(os.path.getmtime(p)), "sec": None}
    except Exception:
        pass
    for h in DB["hist"]:
        if h["name"] in got:
            got[h["name"]]["sec"] = h.get("sec")
            got[h["name"]]["nick"] = h.get("nick")
    items = sorted(got.values(), key=lambda x: -x["mtime"])
    return items[:200], out


# ---------------------------------------------------------------- 网页
def view():
    tasks = []
    for t in DB["tasks"]:
        r = RUN.get(t["id"])
        m = src_of(t)
        key = t.get("src", "douyin")
        tasks.append({
            "id": t["id"], "nick": t["nick"], "title": t.get("title", ""),
            "src": key, "src_cn": sources.name(key),
            "state": t["state"], "state_cn": STATE_CN.get(t["state"], t["state"]),
            "quality": t["quality"],
            "q_used": m.QNAME.get(t.get("q_used", ""), t.get("q_used", "")),
            "dur": int(task_dur(t)), "dur_s": fmt_dur(task_dur(t)),
            "bytes": task_bytes(t), "bytes_s": fmt_bytes(task_bytes(t)),
            "segs": len(t["segs"]), "note": t.get("note", ""),
            "part": int(t.get("part", 1) or 1), "cap": part_cap(),
            "cap_s": fmt_bytes(part_cap()) if part_cap() else "",
            "started": t.get("started", 0), "live": bool(r and r["proc"].poll() is None),
            "rate": int(r.get("rate", 0)) if r else 0,
            "rate_s": (("%d Mbps" % (r["rate"] / 1e6)) if r and r["rate"] > 1e6
                       else ("%d Kbps" % (r["rate"] / 1000) if r and r["rate"] > 2e5 else "")),
            "out": t.get("out", ""), "url": t["url"],
        })
    favs = [{"id": f["id"], "nick": f["nick"], "title": f.get("title", ""),
             "src": f.get("src", "douyin"), "src_cn": sources.name(f.get("src", "douyin")),
             "cover": f.get("cover", ""),
             "room_id": f.get("room_id", ""), "web_rid": f.get("web_rid", ""),
             "live": f.get("live", False),
             "checked": f.get("checked", 0), "note": f.get("note", ""), "url": f["url"],
             "ago": int(time.time() - f.get("checked", time.time()))}
            for f in DB["favs"]]
    files, out = file_list()
    return {"version": VERSION, "tasks": tasks, "favs": favs, "files": files,
            "log": list(LOGQ)[-60:], "conf": conf(), "sources": sources.table(),
            "disk": {"free_mb": free_mb(), "out_dir": out},
            "now": time.time()}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def log_message(self, *a):
        pass

    def handle(self):
        # 浏览器轮询 + 视频拖动经常半路断连，别把 traceback 刷进日志
        try:
            super().handle()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                TimeoutError, OSError):
            self.close_connection = True

    def _static(self, rel, ctype):
        try:
            with open(os.path.join(BASE, rel), "rb") as f:
                self._send(200, f.read(), ctype)
        except Exception as e:
            self._send(500, "读不到 %s: %s" % (rel, e), "text/plain; charset=utf-8")

    def _video(self, path):
        """给成品用，支持 Range，手机浏览器能直接播、能拖。"""
        try:
            size = os.path.getsize(path)
        except Exception:
            self._send(404, "文件不存在", "text/plain; charset=utf-8")
            return
        start, end, code = 0, size - 1, 200
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                a, b = m.group(1), m.group(2)
                if a == "" and b:
                    start = max(0, size - int(b))
                else:
                    start = int(a or 0)
                    if b:
                        end = min(int(b), size - 1)
                start = min(start, max(0, size - 1))
                end = min(end, size - 1)
                if end >= start:
                    code = 206
        length = max(0, end - start + 1)
        self.send_response(code)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Length", str(length))
        self.send_header("Accept-Ranges", "bytes")
        if code == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.send_header("Content-Disposition",
                         "inline; filename*=UTF-8''%s" % quote(os.path.basename(path)))
        self.end_headers()
        try:
            with open(path, "rb") as f:
                f.seek(start)
                left = length
                while left > 0:
                    chunk = f.read(min(65536, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        p = u.path
        if p in ("/", "/index.html"):
            self._static("index.html", "text/html; charset=utf-8")
        elif p == "/app.js":
            self._static("app.js", "application/javascript; charset=utf-8")
        elif p == "/vendor/hls.min.js":
            self._static("vendor/hls.min.js", "application/javascript; charset=utf-8")
        elif p == "/api/state":
            self._json(view())
        elif p == "/api/log":
            self._json({"log": list(LOGQ)})
        elif p == "/api/get":
            name = os.path.basename(parse_qs(u.query).get("name", [""])[0])
            fp = os.path.join(out_dir(), name) if name else ""
            if fp and os.path.isfile(fp):
                self._video(fp)
            else:
                self._send(404, "文件不存在", "text/plain; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain; charset=utf-8")

    def do_POST(self):
        p = self.path.split("?")[0]
        b = self._body()
        try:
            if p == "/api/add":
                t = add_task(b.get("url", ""), b.get("quality", "auto"))
                self._json({"ok": True, "id": t["id"]})
            elif p == "/api/act":
                act(b.get("id"), b.get("act"))
                self._json({"ok": True})
            elif p == "/api/fav/add":
                f = add_fav(b.get("url", ""))
                self._json({"ok": True, "id": f["id"]})
            elif p == "/api/fav/del":
                DB["favs"] = [x for x in DB["favs"] if x["id"] != b.get("id")]
                save()
                self._json({"ok": True})
            elif p == "/api/fav/check":
                for f in DB["favs"]:
                    if f["id"] == b.get("id"):
                        check_fav(f, True)
                save()
                self._json({"ok": True})
            elif p == "/api/fav/record":
                for f in DB["favs"]:
                    if f["id"] == b.get("id"):
                        t = add_task(f["url"], b.get("quality", "auto"))
                        self._json({"ok": True, "id": t["id"]})
                        return
                raise LiveError("收藏里没有这个")
            elif p == "/api/fav/preview":
                self._json({"ok": True, **preview(b.get("id"), b.get("quality", "auto"))})
            elif p == "/api/conf":
                with L:
                    for k in CONF_DEFAULT:
                        if k in b:
                            v = b[k]
                            if k == "part_mb":
                                v = max(0, int(float(str(v).strip() or 0)))
                            elif k in ("port", "seg_minutes", "fav_minutes",
                                       "min_free_mb"):
                                v = int(v)
                            DB["conf"][k] = v
                    if "out_dir" in b:
                        DB["conf"]["out_dir"] = (b["out_dir"] or "").strip()
                save()
                self._json({"ok": True, "conf": conf()})
            elif p == "/api/file/del":
                name = os.path.basename(b.get("name", ""))
                fp = os.path.join(out_dir(), name)
                if name and os.path.isfile(fp):
                    os.remove(fp)
                    DB["hist"] = [h for h in DB["hist"] if h.get("name") != name]
                    save()
                    self._json({"ok": True})
                else:
                    raise LiveError("文件不存在")
            else:
                self._send(404, "not found", "text/plain; charset=utf-8")
        except LiveError as e:
            self._json({"ok": False, "err": str(e)}, 400)
        except Exception as e:
            self._json({"ok": False, "err": "%s: %s" % (type(e).__name__, e)}, 500)


def lan_ip():
    """ip -4 -o addr 的字段是： 2: wlan0  inet 192.168.1.40/24 ..."""
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True,
                             timeout=5).stdout.decode("utf-8", "ignore")
        for line in out.splitlines():
            f = line.split()
            if len(f) > 3 and f[2] == "inet" and not f[3].startswith("127."):
                return f[3].split("/")[0]
    except Exception:
        pass
    try:
        for i in socket.gethostbyname_ex(socket.gethostname())[2]:
            if not i.startswith("127."):
                return i
    except Exception:
        pass
    return "127.0.0.1"


def _bye(signum=None, frame=None):
    """停服务前把正在写的分片收好，不然那一段白录。"""
    log("收到停止信号，先把在录的段落好…")
    for t in list(DB["tasks"]):
        if t["id"] in RUN:
            kill_seg(t["id"])
            close_seg(t, "服务停止")
        if t["state"] in ("rec", "ending", "starting"):
            t["state"] = "paused"
            t["note"] = "服务停了，起服务后点继续就接着录"
    save()
    os._exit(0)


def main():
    load()
    signal.signal(signal.SIGTERM, _bye)
    signal.signal(signal.SIGINT, _bye)
    log("直播录制台 %s 起来了，输出目录：%s" % (VERSION, out_dir()))
    if not shutil.which("ffmpeg"):
        log("⚠ 没找到 ffmpeg，先 pkg install ffmpeg")
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=fav_worker, daemon=True).start()
    port = int(conf()["port"])
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log("网页：http://127.0.0.1:%d  （局域网 http://%s:%d）" % (port, lan_ip(), port))
    save()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    save()


if __name__ == "__main__":
    sys.exit(main())
