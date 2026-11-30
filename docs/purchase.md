# 자동 구매 운영

설정일: 2026년 10월 9일, 한국시간.

## 이전 배경

| 원본 | 구매 방식 | 확인한 상태 |
| --- | --- | --- |
| `lotoManager/.github/workflows/action.yml` | 월~금 08:55 KST, 1게임 | 옛 로그인 주소를 사용해 최근 실행마다 `로또 구매 실패: 알 수 없는 오류`. 스크립트가 예외를 삼켜 워크플로는 성공으로 표시됐다. |
| `vibe-lotto/.github/workflows/buy_lotto.yml` | 토 08:55 KST, `COUNT`게임 | RSA 로그인 후 `ol.dhlottery.co.kr` 구매 요청. 2026년 10월 3일 실행에서 구매 성공(이후 DB 저장만 실패). |

두 워크플로 모두 `disabled_manually` 상태로 유지한다. 중복 구매를 막기 위해 다시 활성화하지 않는다.

이 저장소는 `vibe-lotto`의 구매 요청 형식(준비 서버 → 회차·날짜 → `execBuy.do`)을 이미 실제 검증한 `monitor/live.py` 로그인 위에 다시 구성했다. 일정은 `lotoManager`의 월~금 1게임을 따른다. 온라인 로또는 주당 5,000원 한도가 있어 월~금 1게임씩이면 한도를 채운다.

## 워크플로

- 파일: `.github/workflows/buy-lotto.yml`, `Buy Lotto (weekdays)`.
- 예약: `cron: '55 23 * * 0-4'` (UTC) = 월~금 08:55 KST. GitHub 혼잡 시 몇 시간 지연될 수 있다.
- 수동 실행: Actions → `Buy Lotto (weekdays)` → `Run workflow`. 게임 수 1~5를 고를 수 있고, `dry_run`이 기본으로 켜져 있어 실제 구매 없이 로그인·회차 확인만 한다. 실제 수동 구매는 `dry_run`을 끈다.
- 동시 실행은 `concurrency`로 직렬화한다. 구매 요청은 시도당 1회이며, 구매 요청 전 단계의 일시적 실패만 60초 간격으로 최대 2회 더 시도한다.

## 필요한 Secrets

이 저장소의 Settings → Secrets and variables → Actions에 등록한다. 값은 저장소 파일이나 로그에 넣지 않는다.

| 이름 | 내용 |
| --- | --- |
| `LOTTO_USERNAME` | 동행복권 아이디 |
| `LOTTO_PASSWORD` | 동행복권 비밀번호 |
| `DISCORD_WEBHOOK_URL` | 결과를 받을 Discord 웹훅 |

Secrets가 없으면 네트워크 접속 없이 `credentials_missing`으로 실패하며 구매하지 않는다.

## 번호 고르기 (ML 반자동)

2026년 11월 29일부터 게임마다 **ML이 고른 번호 3개를 고정하고 나머지는 자동으로 채우는 반자동**(`genType "2"`)으로 구매한다. 점수는 `lotto-lab`의 로지스틱 회귀를 옮긴 모델이 내고, 그 점수를 가중치로 비복원 추출한다. 게임마다 독립적으로 뽑으므로 매일 조합이 달라진다.

- 옵션: `--semi-count 1~5` (기본 3), `--auto` (전부 자동). 워크플로는 옵션 없이 실행하므로 기본값이 적용된다.
- ML이 실패하면(히스토리 파일·공개 API·학습 오류) 그 실행은 자동으로 폴백해 구매를 계속한다. Discord에 `🎲 자동` 한 줄이 붙고, 진단에는 `selection_mode`·`ml_error`가 남는다.
- 모델, 요청 규격의 교차 확인, 폴백 사유, 아직 확인하지 못한 점은 [ML 반자동 번호 고르기](ml-semi-auto.md)에 정리했다.

## ML이 고른 번호가 남는 곳

반자동으로 산 게임은 티켓의 6개 번호만 보면 어느 3개를 ML이 골랐는지 알 수 없다. 그래서 ML이 고정해 요청한 번호를 세 곳에 남긴다.

| 곳 | 내용 |
| --- | --- |
| `records/purchases.csv`의 `ml_numbers` 열 | 게임(행)마다 ML이 고정한 번호. 자동 게임은 빈 값 |
| `--json-log` 출력 | 상태·진단 값에 `ml_numbers`(슬롯별)와 `ml_numbers_summary`(`07 14 21 / 03 19 44`)를 더한 JSON 한 줄 |
| Discord 구매 알림 | 티켓 코드 블록 아래 `🧠 ML이 고른 번호` 블록에 슬롯별로 표시(구매 성공일 때만) |

- `--diagnostic` 출력은 예약 워크플로가 공개 Actions 로그에 남기므로 지금처럼 번호가 없다. 번호까지 담은 로그가 필요할 때만 `--json-log`를 쓴다(로컬·비공개 용도).
- 거절(`rejected`)·미확인(`unconfirmed`) 행은 슬롯이 없어 한 행에 요청한 모든 게임의 번호를 ` / `로 이어 담는다. 미확인일 때 사이트에 실제로 요청한 번호를 남겨 두는 것이 목적이다.
- 점검 실행(`dry_run`)은 아무것도 사지 않으므로 기록하지 않는다. 고른 번호는 `--json-log`에만 남는다.

## 결과와 종료 코드

| 상태 | 의미 | 종료 코드 |
| --- | --- | --- |
| `ok` | 구매 성공, 번호와 잔액을 Discord로 전송 | 0 |
| `dry_run` | 구매 직전까지 확인, 구매 요청 없음 | 0 |
| `rejected` | 사이트가 구매를 거절(한도 초과, 잔액 부족 등). 사유를 Discord로 전송 | 1 |
| `unconfirmed` | 구매 요청 후 응답을 확인하지 못함. 이미 구매됐을 수 있음 | 1 |
| `unavailable`·`error` | 구매 요청 전에 중단 | 1 |

공개 저장소의 Actions 로그는 누구나 볼 수 있으므로 `--diagnostic` 출력(상태·단계·진단 코드·게임 수·회차/날짜 출처·번호 고르기 진단)만 남긴다. 번호·잔액·사이트 메시지는 Discord에만 보낸다. ML이 고른 번호까지 담은 JSON 로그가 필요하면 `--json-log`를 쓰는데, 이 출력에는 번호가 들어가므로 로컬에서만 쓴다.

`dates_source`가 `computed`이면 구매 페이지에서 추첨일·지급기한을 찾지 못해 다가오는 토요일과 그 366일 뒤로 계산했다는 뜻이다(기존 `vibe-lotto`와 같은 대체값).

## 재시도

같은 실행 안에서 최대 3회(최초 1회 + 재시도 2회) 시도한다. 워크플로의 구매 job은 `timeout-minutes: 5`이므로, 재시도에 쓸 수 있는 시간은 200초로 제한하고(`RETRY_BUDGET_SECONDS`) 남은 시간이 다음 시도에 모자라면 더 시도하지 않고 그 결과로 끝낸다. 정상적인 시도는 5~10초면 끝나므로 3회를 모두 써도 약 2분 30초 안에 정리된다 — 5분 안에 충분한 여유가 있다.

| 구분 | 재시도 |
| --- | --- |
| 구매 요청 전 실패 — `connect_timeout`·`read_timeout`·`connection_error`·`tls_error`·`http_error`·`rate_limited`·`access_denied`(잔액 단계)·`ready_ip_missing`·`round_missing`·응답 형식 오류 등 | 60초 후 다시 시도 |
| 구매 요청 전 실패라도 다시 해도 결과가 같은 것 — `wrong_credentials`·`account_locked`·`dormant_account`·`login_rejected`·`password_change_notice`·`authentication_unverified`·`credentials_missing`·`dependencies_missing`·`invalid_game_count` | 재시도하지 않음. 비밀번호를 반복 입력하면 계정이 잠길 수 있다 |
| `ok`·`dry_run` | 재시도할 필요 없음 |
| `unconfirmed`·`rejected` — 구매 요청이 실제로 나간 뒤 | **절대 재시도하지 않음**. 응답을 잃었어도 티켓이 이미 구매됐을 수 있다 |

시도마다 새 세션으로 처음부터 진행하고, 구매 기록과 Discord 알림은 **마지막 결과 하나**로만 남긴다. 중간 실패는 `--diagnostic` 로그에 `{"retry": 1, "status": ..., "stage": ..., "code": ..., "retry_in_seconds": 60}` 한 줄로만 남기고 알림은 보내지 않는다. 따라서 재시도 끝에 성공하면 구매 완료 알림 1건, 모두 실패하면 실패 알림 1건을 받는다.

## Discord 메시지

구매 성공 시 회차·게임 수·금액을 굵게 표시하고, 번호는 코드 블록에 슬롯별로 정렬한다. 거절·미확인·실패는 아이콘과 진단 코드로 구분한다. 구매 후 잔액이 5,000원(다음 주 평일 구매액) 미만이면 `⚠️ 예치금 부족 — 충전 필요`와 충전할 금액을 덧붙인다.

```text
🎟️ **로또6/45 1245회 · 1게임 구매 완료** (1,000원)
🧠 ML 반자동 · 게임마다 3개 번호 고정 (과거 1,244회 학습 · 1244회까지)
A  반자동  01  02  04  27  39  44      ← 코드 블록
🧠 ML이 고른 번호
A  07 14 21                            ← 코드 블록
💰 남은 잔액 **3,000원**
🕗 2026-10-09 (금) 18:05 KST · lotto-monitor
```

위 번호·잔액은 예시 값이다.

## 구매 기록

구매 요청을 보낸 실행(`ok`·`rejected`·`unconfirmed`)마다 [`records/purchases.csv`](../records/purchases.csv)에 행을 추가해 `main`에 커밋한다. 성공은 게임마다 한 행이며, 거절·미확인은 번호 없이 한 행을 남긴다. 점검 실행과 구매 요청 전 실패는 기록하지 않는다.

| 열 | 내용 |
| --- | --- |
| `purchased_at` | 실행 시각 (KST, ISO 8601) |
| `round` | 회차 |
| `status` | `ok`, `rejected`, `unconfirmed` |
| `slot`, `mode`, `numbers` | 슬롯(A~E), 자동/반자동/수동(사이트 응답 기준), 번호 6개 |
| `ml_numbers` | ML이 고정해 요청한 번호(공백으로 구분). `--auto`이거나 ML이 폴백한 게임은 빈 값. 슬롯이 없는 거절·미확인 행은 요청한 게임들의 번호를 ` / `로 이어 담는다 |

`ml_numbers`는 기존 6개 열 뒤에 붙였다. 2026-11-30에 기존 행까지 현재 열 순서로 한 번 다시 썼으므로 `records/purchases.csv`의 헤더와 모든 행이 맞는다
(예전 행의 `ml_numbers`는 빈 값). `stats`, `check`(당첨 대조)는 헤더 이름으로 열을 읽어 예전 6열 파일과 새 파일이 섞여도 그대로 동작한다. `record` job은 artifact CSV에서 헤더 한 줄을 빼고 덧붙이므로(`tail -n +2`) 열 순서가 같아 그대로 맞는다. 열을 또 바꿀 때는 `python3 -m monitor record-merge <artifact.csv> --records records`로 합치면 기존 행까지 현재 열 순서로 다시 쓴다.

공개 저장소이므로 잔액·계정·사이트 메시지는 기록하지 않는다. 구매 job은 계정 Secrets만 갖고 읽기 권한으로 실행하며, 결과 행을 artifact로 넘긴다. 커밋은 Secrets가 없는 별도 `record` job이 `contents: write` 권한으로 수행한다. 기록 커밋에는 `[skip ci]`를 붙인다.

## 검증 상태

모의 응답으로 구매 요청 형식, 요청 1회 보장, 점검 실행, 거절·응답 유실 처리, 로그·기록 비노출, 구매 전 실패 재시도(성공·최종 실패·중단 조건·시간 예산)를 테스트했다. 2026년 11월 29일부터는 반자동(`genType "2"`) 요청, 게임별 독립 번호, ML 실패 시 자동 전환, `--auto`·`--semi-count`, 모델과 원본 엔진의 대조까지 테스트한다([ML 반자동](ml-semi-auto.md)).

2026년 10월 9일 이 저장소의 Secrets로 실제 실행을 확인했다.

| 실행 | 결과 |
| --- | --- |
| [점검 실행](https://github.com/k-ubella/lotto-monitor/actions/runs/37907485355) | `dry_run` / `purchase_ready`. 로그인·구매 서버 준비·회차 확인 성공. 회차는 구매 페이지에 없어 회차 API(`round_source: api`), 날짜는 페이지(`dates_source: page`)에서 읽음. Discord `message_verified`. |
| [실제 1게임 구매](https://github.com/k-ubella/lotto-monitor/actions/runs/37907676008) | `ok` / `purchase_verified`, 요청 1게임·구매 1게임. Discord `message_verified`. |

실제 구매는 `records/purchases.csv` 도입 전이라 자동 기록되지 않았고, Discord 알림의 번호를 사용자가 확인해 첫 행으로 직접 추가했다. 새 메시지 형식, 기록 커밋, 월~금 예약 실행은 아직 실제로 확인하지 않았다. 첫 예약 실행은 2026년 10월 12일(월) 08:55 KST 예정이다.

## 실패 원인 안내

실패·거절·미확인 알림에는 `원인:` 줄로 진단 코드의 뜻과 다음 조치를 적는다(`monitor/reasons.py`). 사이트가 로그인 실패 안내 문구를 주면 `사이트 안내:`로 함께 보낸다. 공개 로그에는 진단 코드, 로그인 후 이동 경로, 사이트 오류 코드만 남긴다.

2026년 10월 24일부터 로그인 직후 잔액 조회가 `access_denied`로 실패했다. 사용자가 직접 로그인했을 때 동행복권의 '비밀번호 변경안내'(장기간 미변경) 화면이 떴고, 이를 넘긴 뒤 같은 날 점검 실행이 성공했다. 안내 화면에서 멈춘 세션이 로그인 완료로 인정되지 않은 것으로 판단한다. 사용자 요청으로, 로그인 응답에 이 화면 문구가 있으면 자동화가 '다음에 변경'을 누른다(`monitor/notice.py`). 화면이 다시 뜨기 전에는 실제 페이지를 볼 수 없어서, 버튼의 링크·폼 제출·AJAX 호출을 페이지에서 읽어 실행한 뒤 잔액 조회로 로그인 완료를 확인한다. 버튼이 없거나 여러 개이거나 동행복권 밖 주소이면 추측하지 않고 `password_change_notice`로 멈춘다. 눌렀는데도 로그인이 안 되면 `password_notice_defer_failed`로 알린다. 두 경우 모두 페이지 구조(폼 경로·입력 이름·버튼 문구·스크립트 경로, 값 제외)를 로그의 `notice`에 남겨 다음 수정에 쓴다. 실제 화면에서 자동 처리가 동작하는지는 화면이 다시 뜰 때 처음 확인된다.

## 중단

Actions에서 `Buy Lotto (weekdays)`를 Disable workflow로 비활성화한다. 토요일 보충 구매는 `Top Up Lotto (Saturday)`를
비활성화한다([토요일 보충 구매](catchup.md)).
