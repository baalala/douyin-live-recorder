#!/usr/bin/env bash
# 停 / 看状态。停之前 rec.py 会把正在录的分片收好，不丢内容。
cd "$(dirname "$0")" || exit 1
PID=""
[ -f data/pid ] && PID=$(cat data/pid)
# 只认真正的 python 进程，别把别的匹配进来
if [ -z "$PID" ] || ! grep -q "rec.py" /proc/$PID/cmdline 2>/dev/null; then
  PID=$(pgrep -f "^python rec\.py" | head -1)
  [ -z "$PID" ] && PID=$(pgrep -f "^python3 rec\.py" | head -1)
fi
case "$1" in
  status)
    if [ -n "$PID" ]; then echo "运行中 pid $PID"; else echo "没在跑"; fi
    echo "ffmpeg: $(pgrep -c -x ffmpeg 2>/dev/null || echo 0) 个"
    tail -n 12 data/log.txt 2>/dev/null
    ;;
  log) tail -n "${2:-40}" data/log.txt ;;
  restart) bash stop.sh; sleep 2; bash start.sh ;;
  *)
    if [ -n "$PID" ]; then
      kill -TERM "$PID" 2>/dev/null
      for i in 1 2 3 4 5 6 7 8 9 10; do
        kill -0 "$PID" 2>/dev/null || break
        sleep 1
      done
      kill -0 "$PID" 2>/dev/null && { kill -9 "$PID"; echo "硬停了（分片可能少最后一段）"; } || echo "已停止"
      rm -f data/pid
    else
      echo "本来就没在跑"
    fi
    ;;
esac
