# OCI 서버에서 실행하기 (GitHub Actions 예약 대체)

GitHub Actions 예약 실행이 몇 시간씩(최대 12시간 이상) 밀려서, 같은 명령을 OCI 서버 systemd 타이머로 돌린다.
기록(`records/`)은 지금처럼 이 저장소에 커밋한다. 자세한 절차는 노션 「로또 OCI 서버 이전 가이드」.

| 타이머 | 시각 (KST) | 명령 |
| --- | --- | --- |
| `lotto-buy.timer` | 월~금 08:55 | `bin/run-job.sh buy` |
| `lotto-balance.timer` | 토 09:00 | `bin/run-job.sh balance` |
| `lotto-catchup.timer` | 토 10:15 | `bin/run-job.sh catchup` |
| `lotto-check-sat.timer` | 토 21:30 | `bin/run-job.sh check` |
| `lotto-check-sun.timer` | 일 09:00 | `bin/run-job.sh check` |

- 비밀값: 저장소 루트 `.env`(권한 600, `.gitignore` 대상) — `LOTTO_USERNAME`, `LOTTO_PASSWORD`, `DISCORD_WEBHOOK_URL`.
- 유닛: `deploy/lotto@.service`, `deploy/lotto-*.timer` → `/etc/systemd/system/`. `Persistent=` 없음(서버가 꺼져 놓친 구매를 나중에 몰아 사지 않음).
- 전환 순서: 서버 점검 → GitHub 워크플로 4개 비활성 → 서버 타이머 켜기. 반대로 하면 같은 시각에 두 곳에서 산다.
- 롤백: `sudo systemctl disable --now lotto-buy.timer lotto-balance.timer lotto-catchup.timer lotto-check-sat.timer lotto-check-sun.timer` 후 GitHub 워크플로 다시 켜기.
