#!/usr/bin/env bash
# OCI 서버 systemd 타이머가 부르는 실행 래퍼 (GitHub Actions 워크플로 4개의 명령·기록 커밋 순서를 그대로 옮김).
# 사용법: run-job.sh buy | catchup | balance | check
#   buy·catchup  → --record CSV를 records/purchases.csv에 합치고 stats 갱신 후 커밋
#   check        → --save가 쓴 records/를 커밋
#   balance      → 알림만 보내고 기록하지 않음
# 비밀값은 저장소 루트의 .env(권한 600, .gitignore 대상)에서 읽는다: LOTTO_USERNAME, LOTTO_PASSWORD, DISCORD_WEBHOOK_URL
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
PY="$REPO/.venv/bin/python"
JOB=${1:-}
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
cd "$REPO"

# 이전 실행이 끝나기 전에 다음 타이머가 겹쳐 돌지 않게 한다(중복 구매 방지)
exec 9>/tmp/lotto-monitor.lock
if ! flock -n 9; then
  echo "이전 실행이 아직 진행 중입니다. 이번 실행은 건너뜁니다."
  exit 0
fi

if [ ! -r "$REPO/.env" ]; then
  echo ".env 파일이 없습니다: $REPO/.env (LOTTO_USERNAME·LOTTO_PASSWORD·DISCORD_WEBHOOK_URL)" >&2
  exit 1
fi
set -a
. "$REPO/.env"
set +a

# catchup은 records/로 이번 회차 게임 수를 세므로, 기록 pull이 실패하면 5게임 한도를 넘길 수 있다 → catchup만 중단
pull_ok=1
git pull --rebase --autostash --quiet origin main || pull_ok=0
if [ "$pull_ok" -eq 0 ]; then
  echo "기록 pull 실패: 로컬 records/가 최신이 아닙니다." >&2
  [ "$JOB" = "catchup" ] && exit 1
fi

status=0
case "$JOB" in
  buy)     "$PY" -m monitor buy --games 1 --diagnostic --notify --record "$TMP/rows.csv" || status=$? ;;
  catchup) "$PY" -m monitor catchup --records records --diagnostic --notify --record "$TMP/rows.csv" || status=$? ;;
  check)   "$PY" -m monitor check --records records --diagnostic --notify --save || status=$? ;;
  balance) "$PY" -m monitor live --diagnostic --notify || status=$?; exit "$status" ;;
  *) echo "사용법: $0 buy|catchup|check|balance" >&2; exit 2 ;;
esac

# 구매 요청을 보낸 경우에만 CSV가 생긴다(점검·요청 전 실패는 기록 없음)
if [ -s "$TMP/rows.csv" ]; then
  "$PY" -m monitor record-merge "$TMP/rows.csv" --records records || status=$?
  "$PY" -m monitor stats --records records >/dev/null || status=$?
fi

"$REPO/bin/sync-records.sh" "$JOB" || status=$?
exit "$status"
