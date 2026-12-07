#!/usr/bin/env bash
# 起直播录制台（Termux）
cd "$(dirname "$0")" || exit 1
mkdir -p data/segs
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock 2>/dev/null
PY=$(command -v python || command -v python3)
[ -z "$PY" ] && { echo "没装 python，先：pkg install python ffmpeg"; exit 1; }
command -v ffmpeg >/dev/null 2>&1 || echo "⚠ 没找到 ffmpeg，先：pkg install ffmpeg"
# 上次要是被硬杀的，可能留下没人管的 ffmpeg 还在写分片，先收掉
pkill -f "/segs/.*/seg0" 2>/dev/null && sleep 1
if pgrep -f "rec\.py" >/dev/null 2>&1; then
  echo "已经在跑了"
else
  nohup "$PY" rec.py >> data/stdout.txt 2>&1 &
  echo $! > data/pid
  sleep 2
  tail -n 8 data/stdout.txt
fi
PORT=$("$PY" -c 'import json;print(json.load(open("data/state.json")).get("conf",{}).get("port",8788))' 2>/dev/null || echo 8788)
IP=$(ip -4 -o addr 2>/dev/null | awk '$2!="lo"{print $4}' | cut -d/ -f1 | head -1)
[ -z "$IP" ] && IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo "手机本机：http://127.0.0.1:$PORT"
[ -n "$IP" ] && echo "局域网：  http://$IP:$PORT"
