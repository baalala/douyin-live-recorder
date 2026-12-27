#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""平台分发：一条链接该交给哪个解析模块。

每个源模块都实现同一套接口：
    resolve / pick_url / fav_state / room_of / home_of / ORDER / QNAME / UA / REFERER
加新平台就再写一个这样的模块，然后往 MODS / HOSTS 里添一行。
"""
import douyin
import ks

MODS = {"douyin": douyin, "ks": ks}
CN = {"douyin": "抖音", "ks": "快手"}

# 域名片段 → 平台（快手那堆是它家的马甲域名，别漏）
HOSTS = [
    ("ks", ("kuaishou.com", "chenzhongtech.com", "kwai", "yximgs.com",
            "gifshow.com", "ksapisrv.com", "kwimgs.com", "kspkg.com",
            "wskwai.com", "wsukwai.com", "viviv.com")),
    ("douyin", ("douyin.com", "amemv.com", "snssdk.com", "douyincdn.com",
                "iesdouyin.com")),
]


def which(text):
    """认平台，认不出返回 ""。"""
    t = (text or "").lower()
    for key, hosts in HOSTS:
        for h in hosts:
            if h in t:
                return key
    return ""


def pick(text):
    """认不出平台就退回抖音（老任务存的 reflow 地址也走这条）。"""
    return MODS[which(text) or "douyin"]


def name(key):
    return CN.get(key, "抖音")


def table():
    """给网页用：每个平台的中文名和它的档位表。"""
    return dict((k, {"cn": CN[k],
                     "qualities": [[q, n] for q, n in MODS[k].QUALITY]})
                for k in ("douyin", "ks"))
