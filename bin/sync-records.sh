#!/usr/bin/env bash
# records/ 변경을 GitHub에 반영한다. 다른 곳이 먼저 푸시했으면 rebase 후 3회까지 재시도.
set -euo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
cd "$REPO"
LABEL=${1:-run}

git pull --rebase --autostash --quiet origin main
if [ -z "$(git status --porcelain -- records/)" ]; then
  echo "records/ 변경 없음"
  exit 0
fi
git add records/
git commit -q -m "Record lotto ${LABEL} $(TZ=Asia/Seoul date +%F) [skip ci]"
for attempt in 1 2 3; do
  if git push -q origin HEAD:main; then
    echo "records/ 푸시 완료 (시도 ${attempt})"
    exit 0
  fi
  git pull --rebase --autostash --quiet origin main
done
echo "records/ 푸시 실패: 3회 재시도 후에도 반영되지 않았습니다." >&2
exit 1
