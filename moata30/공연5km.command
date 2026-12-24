#!/bin/bash
# 더블클릭하면 이미 만든 5km 공연 종료 기록을 브라우저에서 재생한다. 새로 주행하지 않는다.
cd "$(dirname "$0")/.." || exit 1

for python in "moata30/.venv/bin/python" ".venv/bin/python"; do
  if [ -x "$python" ]; then
    exec "$python" -B -m moata30.concert_serve "$@"
  fi
done
if command -v python3 >/dev/null 2>&1; then
  exec python3 -B -m moata30.concert_serve "$@"
fi
echo "Python 3가 필요합니다. 저장소 루트에서 bash moata30/start.command --setup-only 를 먼저 실행하세요."
exit 1
