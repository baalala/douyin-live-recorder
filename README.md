# 直播录制台（Termux 版）

填一条抖音 / 快手的直播分享链接，后台解析出流地址开录；录到主播下播自动收尾，也可以随时暂停 / 结束。
成品是 mp4，命名 `主播昵称_2026-12-06_19-30.mp4`，直接存到手机 Download/直播录制。

只依赖 **python + ffmpeg**，网页用标准库自己起，不装任何 pip 包。

## 一、装（一次性）

```sh
pkg install python ffmpeg -y
termux-setup-storage          # 给存储权限，不给就存不到 Download
```

## 二、跑

```sh
cd ~/直播录制
bash start.sh                 # 起服务（顺带 termux-wake-lock 防冻结）
bash stop.sh                  # 停（会先把正在写的分片收好）
bash stop.sh status           # 看状态 + 最近日志
bash stop.sh restart          # 重启
```

网页：手机上 `http://127.0.0.1:8788`，别的设备用 `http://<手机IP>:8788`（start.sh 会打印）。

想开机自启：`echo 'bash ~/直播录制/start.sh >/dev/null 2>&1' >> ~/.bashrc`（打开 Termux 就起）。

## 三、四个页面

| 页面 | 干什么 |
|---|---|
| 录制 | 粘链接（自动认抖音还是快手）→ 选清晰度 → 开始录制；任务卡片上暂停 / 存档续录（立刻切一个成品）/ 结束并合成 / 删除 |
| 收藏 | 存常看的主播，每隔几分钟查一次，**开播只标记不自动录**，点「预览」在网页里直接看直播画面，点「录这个」才开录。存的是主播的固定地址（抖音 `live.douyin.com/房号`、快手 `/fw/live/快手号`），她换第几场都能追到 |
| 成品 | 列出输出目录里的 mp4，点 ▶ 直接在浏览器里播（支持拖动），也能删 |
| 设置 | 每段时长、**单个成品满多少 MB 自动切**、收藏查询间隔、磁盘下限、默认清晰度、输出目录、要不要通知 |

## 四、为什么分片录

抖音的流地址带签名会过期（`?expire=...&sign=...`），一条地址硬录三小时必然断。
所以这里是**每 10 分钟一段，每段开始前重新解析一次地址**：

- 断流、换 CDN、地址过期 → 下一段自动拿到新地址
- 中途手机被杀 / 断电 → 最多丢最后那一段，前面的都在
- 结束时用 `ffmpeg -f concat -c copy` 拼成 mp4，**不重编码**，几百 MB 也就几秒

## 五、两个平台怎么分（1.8 加的快手）

链接自己说明自己是哪家：`sources.py` 按域名挑解析模块，任务/收藏里存 `src`，之后一路都按那个源走。

| | 抖音 `douyin.py` | 快手 `ks.py` |
|---|---|---|
| 入口 | `v.douyin.com/xxx/` → 302 → `webcast.amemv.com/douyin/webcast/reflow/<这一场的房间号>` | `v.kuaishou.com/xxx` → 302 → `v.m.chenzhongtech.com/fw/live/<主播快手号>` |
| 流地址在哪 | reflow 页 HTML 里的 `pull-*.douyincdn.com/..._{or4,uhd,hd,sd,ld,md}.flv` | SSR 页 `window.INIT_STATE` 里 `liveStream.playUrls[]`（flv）+ `hlsPlayUrl`（m3u8） |
| 清晰度 | 五档，原画实测 7~9 Mbps | **只有一档**（实测 608x1280 / 1.5Mbps），所以界面上那排 chips 换成**线路**：FLV直连 / HLS备用 |
| 签名有效期 | 一场一签，实测几小时，每段重解析 | `txTime` / `auth_key` 实测 **24 小时**，仍旧每段重解析 |
| 在播判定 | 页面 `status`（2 在播 / 4 已结束） | `liveStream.living`（true/false）；整页没直播数据算"没查到"，不算下播 |
| 主播固定地址 | `live.douyin.com/<web_rid>` | `v.m.chenzhongtech.com/fw/live/<快手号>?shareToken=...`（每场都变的 `shareObjectId` 可以不填，所以换场追得到） |
| 录制参数 | `-c copy -f flv`，UA + Referer `webcast.amemv.com` | 同一套，UA 换成安卓 Chrome、Referer `v.m.chenzhongtech.com`（实测连 Referer 都不吃，留着稳妥） |

要点：
- 快手那页 `window.INIT_STATE` 的**键名**被整体位移了一位（`tusjoh`=string），但**值**是正常 JSON，
  所以解析只管按值找 `liveStream`，不用还原键名。
- 作品链接（`/fw/photo/`）会被明确拒绝，不会当成直播间瞎猜。
- 加第三个平台：写一个和 `ks.py` 同接口（resolve / pick_url / fav_state / room_of / home_of /
  ORDER / QNAME / UA / REFERER）的模块，往 `sources.py` 的 MODS / HOSTS 里添一行就行。

## 六、录制中的各种情况

| 情况 | 行为 |
|---|---|
| 主播下播 | 解析发现没流了 → 自动结束并合成，通知你 |
| 断流 / 网络抖 | ffmpeg 自带 reconnect；段末重连失败就退避重试（5/10/20…秒） |
| 连续解析失败 8 次 | 标成「出错了」，已录分片保留，可以点「合成」捞出来 |
| 成品满 1GB | 自动合成 mp4 → 立刻新建任务接着录同一个房间，文件名带序号（昵称_日期_时间_2.mp4）；设置里 part_mb 可改，填 0 就不切 |
| 磁盘不够 | 低于设置里的下限（默认 1500MB）自动暂停并提示 |
| 服务重启 | 录制中的任务变成「已暂停」，去点继续 |

## 七、预览直播（收藏页）

点收藏卡片上的「预览」，弹层里直接播这一场的画面，不用开抖音。

- 后端 `POST /api/fav/preview {id,quality}` → 解析一次，把 **m3u8 地址**原样交给页面
- 快手同理：`tx-origin.pull.yximgs.com`（flv）和 `ali-origin.hlspull.yximgs.com`（m3u8）
  实测都回 `Access-Control-Allow-Origin: *`，浏览器直连就能播，预览走 HLS 那条
- **不经过本机转发**：抖音那两套 CDN（`pull-hls-*` / `pull-flv-*`）实测都回
  `Access-Control-Allow-Origin: *`，而且不吃 UA/Referer，浏览器可以直接跨域拉
- 播放器用 `vendor/hls.min.js`（hls.js 1.5.17，Apache-2.0），**首次点预览才按需加载**，
  不拖慢首页；这场只给 flv 不给 m3u8 时会明说播不了
- 默认走**标清**省流量（抖音原画一路 3~9 Mbps），点上面的档位切换，切完会记住；快手只有一条 HLS，没得挑
- 取流那一下要解析主页 + reflow 两页，实测 6~20 秒，期间显示「正在取流…」
- 流断了 / 地址过期 → 提示点「换链接重连」重新取一次；「录这个」直接按当前档位开录

## 八、Termux 的坑（重要）

1. **电池优化**：设置 → 电池 → Termux 不加限制 / 后台高耗电放行，否则一锁屏进程被冻，录制就停了。插着充电器最稳。
2. `start.sh` 已经调 `termux-wake-lock`，但它只防休眠，防不了系统杀进程。
3. 录原画竖屏一场两小时大概 6~8 GB，留意磁盘。

## 九、命令行备用（网页打不开时）

```sh
curl -s -X POST localhost:8788/api/add  -d '{"url":"https://v.douyin.com/xxxx/","quality":"auto"}'
curl -s -X POST localhost:8788/api/act  -d '{"id":"t123","act":"stop"}'     # pause / resume / del / retry
curl -s localhost:8788/api/state | python3 -m json.tool
curl -s -X POST localhost:8788/api/fav/preview -d '{"id":"f123","quality":"auto"}'   # 取预览地址
```

单独试解析（不用起服务）：

```sh
python3 douyin.py "https://v.douyin.com/xxxx/"
python3 ks.py     "https://v.kuaishou.com/xxxx"
```

## 十、文件

```
rec.py        主程序：网页 + 调度 + 录制 + 合成 + 预览取流
douyin.py     抖音直播解析（分享链接 → 各档 flv/m3u8 + 昵称 + 在播状态）
ks.py         快手直播解析（同一套接口，一档两线路）
sources.py    按链接挑平台；加源就在这里添一行
index.html    页面     app.js  前端逻辑（含预览播放器）
vendor/       hls.min.js 预览用的播放器（第三方，Apache-2.0，推包时要一起带上）
start.sh      起       stop.sh 停 / 状态
data/         state.json 任务表 · segs/ 分片 · log.txt 日志
```
