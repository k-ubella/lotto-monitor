# ML 반자동 번호 고르기

설정일: 2026년 11월 29일, 한국시간.

구매(`buy`)와 토요일 보충 구매(`catchup`)는 이제 **게임마다 ML이 고른 번호 3개를 고정하고 나머지 3개는 동행복권이 자동으로 채우는 반자동**(`genType: "2"`)으로 동작한다. ML이 실패하면 그 실행은 예전처럼 전부 자동(`genType: "0"`)으로 구매하고, 구매 자체는 멈추지 않는다.

## 모델

`openhuman-apps` 저장소 `codex/lotto-lab` 브랜치의 `lotto-lab/dist/engine.js`(`method: 'ml'`)를 파이썬으로 그대로 옮겼다([`monitor/ml.py`](../monitor/ml.py)).

- 피처 5개 (번호마다·회차마다): 최근 20회 빈도, 최근 100회 빈도, 최근 300회 빈도, 미출현 간격(45 상한), 직전 회차 출현. 빈도는 공정 추첨 기준 6/45와의 차이를 `sqrt(p(1-p)/n)`으로 나눠 표준화하고, 간격은 6.5회·7.5 기준, 직전 출현은 0/1에서 6/45를 뺀 값을 같은 방식으로 표준화한다.
- 학습: `(회차, 번호)` 한 쌍이 한 행. 대상 회차의 직전까지 데이터만 보고 그 회차의 당첨 여부를 라벨로 쓴다(첫 대상 51회차, 50회차부터 학습 가능). 전체 배치 경사하강법 70 epoch, 학습률 0.12, L2 0.025, 절편 초기값 `log(p/(1-p))`. 시그모이드는 z를 ±35로 자른다.
- 점수: 다음 회차 각 번호의 `sigmoid(절편 + w·x)`.

옮긴 코드가 원본과 같은지 확인하려고 node 26에서 `engine.dist/engine.js`를 직접 실행해 가중치·절편·45개 점수 순위를 저장해 두고, 단위 테스트에서 소수점 12자리까지 비교한다(차이는 1e-17 수준의 부동소수 반올림뿐). 테스트에 박아 둔 기대값은 `generate(draws, {method:'ml', window:100})`의 출력이다.

**점수는 당첨확률이 아니다.** 실제로 학습된 가중치는 모두 0.002 안팎이라 점수는 45개 모두 6/45(0.1333)에서 ±1% 안쪽에 머문다. 그래서 가중 추출은 "거의 균등하지만 아주 살짝 기운" 추첨이고, 특정 번호를 강하게 밀지 않는다. 이 사실은 [`tests/test_ml.py`](../tests/test_ml.py)가 지킨다(점수 폭 < 0.01).

## 번호 고르기

- 점수를 가중치로 **비복원 가중 랜덤 추출**해 `semi_count`개(기본 3개)를 고른다. 가중치 하한은 1e-6이라 점수가 0이어도 번호가 빠지지 않는다. 결과는 오름차순으로 정렬한다.
- 게임마다 **독립적으로** 뽑는다. 한 번에 여러 게임을 사도 게임끼리 번호를 참조하지 않으므로, 월~금 하루 1게임씩 사면 매일 다른 조합이 나온다.
- 기본 3개는 `DEFAULT_SEMI_COUNT`이고 CLI로 조절한다: `--semi-count 1~5`, `--auto`(반자동 대신 전부 자동). 워크플로는 옵션 없이 `python -m monitor buy`를 부르므로 기본값 3개가 적용된다.

## 동행복권 요청 형식

```json
[{"genType": "2", "arrGameChoiceNum": "3,7,11", "alpabet": "A"}]
```

- `genType`: `0` 자동, `1` 수동, `2` 반자동.
- `arrGameChoiceNum`: **0을 채우지 않은** 쉼표 구분 정수. 6개면 수동, 1~5개면 반자동, `null`이면 자동.
- 응답의 슬롯 문자열 마지막 글자가 모드다: `1` 수동, `2` 반자동, `3` 자동. 예 `A|01|02|04|27|39|443` = 자동.

교차 확인한 곳:

| 출처 | 확인한 내용 |
| --- | --- |
| [`roeniss/dhlottery-api`](https://github.com/roeniss/dhlottery-api) (`src/dhapi/port/lottery_client.py`, PyPI `dhapi` 4.x) | 반자동을 실제로 보내는 구현. `SEMIAUTO → genType "2"`, `arrGameChoiceNum = ",".join(map(str, numbers))` — 0 패딩 없음 |
| [`icartsh/lottery-bot`](https://github.com/icartsh/lottery-bot) | 게임 페이지 스크립트 기준 `0=자동, 1=수동, 2=반자동` 주석, 수동은 `",".join(str(n))` |
| [`highalps/lotto-auto-bot`](https://github.com/highalps/lotto-auto-bot) | 수동 6개를 `join(",")`(패딩 없음)으로 전송, 응답 마지막 글자로 모드 구분 |
| [`k-ubella/vibe-lotto`](https://github.com/k-ubella/vibe-lotto), [`k-ubella/lotoManager`](https://github.com/k-ubella/lotoManager) | 자동(`genType "0"`, `null`)만 사용 — 반자동 규격은 없음 |
| [`umi-corp/autolotto`](https://github.com/umi-corp/autolotto) `docs/DESIGN-semi-auto.md` | "코드와 git 이력에 `0`·`1`만 있다"고 적고, 반자동은 나머지 번호를 앱이 채워 **수동(`1`)으로** 보내는 쪽을 택함 |

**아직 실제로 확인하지 않은 것**: 반자동 구매 응답의 `arrGameChoiceNum`이 자동으로 채워진 6개 번호를 모두 담아 오는지. 화면에 티켓을 그려야 하므로 6개가 온다고 보지만, 실제 구매 1회로만 확인된다. 만약 3개만 온다면 `parse_game`이 읽지 못해 `unreadable_tickets`(=`unconfirmed`)로 끝나고, 그 실행은 번호를 기록하지 않는다(`unconfirmed` 기록 1행). 그 경우 주간 한도(5게임) 때문에 중복 구매는 최대 5게임에서 멈춘다.

사이트가 반자동 요청 자체를 거절하면(`rejected`) 그 실행은 아무것도 사지 않은 상태로 끝나고, Discord 거절 메시지에 `buy --auto`(또는 `catchup --auto`)로 전환하는 안내가 한 줄 붙는다. 거절 뒤에 자동으로 다시 사지는 않는다 — 구매 요청이 나간 뒤의 결과는 재시도하지 않는다는 기존 원칙을 그대로 지킨다.

## 학습 데이터

- [`monitor/data/draws.json`](../monitor/data/draws.json): 1회(2002-12-07)~1252회(2026-11-28). 1246회까지는 `lotto-lab`의 `data.json`과 같고, 그 뒤 7회는 공개 API에서 받아 채웠다. 93KB.
- 실행 시 목표 회차(판매 중인 회차)의 **직전 회차까지**만 사용한다. 파일에 없는 회차는 동행복권 공개 API(`/lt645/selectPstLt645Info.do?srchLtEpsd=N`, 로그인 없음)로 채운다. 한 실행에서 최대 120회차·20초까지만 받고, 실패하면 그때까지 받은 연속 구간으로 학습한다.
- 파일은 주 1회씩 뒤처지므로 평소 실행은 0~1회만 조회한다. 오래 두면 백필 회차가 늘어나므로 가끔 갱신하는 편이 좋다.

## 실패하면

`monitor/selection.py`의 `choose()`는 히스토리 로드·검증·학습·추출 중 **어떤 예외가 나도** 자동으로 폴백한다. 구매·보충 구매는 그대로 진행하고, Discord에는 `🎲 자동 · 이번 게임은 전부 자동으로 구매` 한 줄이 붙는다. 폴백 사유는 진단 값으로만 남는다.

| 진단 키 | 내용 |
| --- | --- |
| `selection_mode` | `semi` 또는 `auto` |
| `selection_code` | `ml_ready`, `ml_fallback`, `auto_requested` |
| `ml_error` | 폴백 사유 코드 (`history_file`, `history_short`, `history_gap`, `history_order`, `history_numbers`, `history_date`, `history_target`, `selection_invalid`, `selection_unavailable`) |
| `semi_count` | 게임마다 고정한 번호 수 |
| `ml_rounds`, `ml_last_round`, `ml_expected_round` | 학습에 쓴 회차 수, 마지막 회차, 목표 직전 회차 |
| `ml_source`, `ml_backfill` | `bundled`, `bundled+api`, `bundled+api_partial`, `bundled_only` / API로 받은 회차 수 |
| `ml_training_start`, `ml_training_end`, `ml_training_rows`, `ml_epochs` | 학습 구간과 행 수 |

공개 Actions 로그에는 이 값들만 남는다. **번호·잔액·계정은 여전히 Discord에만** 보낸다. 테스트가 구매 요청의 번호 문자열이 진단 출력에 없는지 확인한다.

## 고른 번호가 남는 곳

ML이 고른 3개는 사이트가 돌려준 티켓 6개 안에 섞여 있어서 눈으로는 구분할 수 없다. 그래서 요청한 번호를 다음 세 곳에 남긴다.

- `records/purchases.csv`의 **`ml_numbers`** 열: 게임(행)마다 `07 14 21`. 자동 게임·ML 폴백 게임은 빈 값. 기존 6열 뒤에 붙였고 `stats.py`·`winning.py`는 이름으로 읽어 호환된다.
- **`--json-log`** 출력: `--diagnostic` JSON에 `ml_numbers`(슬롯별), `ml_numbers_summary`를 더한다. 번호가 들어가므로 공개 로그용 `--diagnostic`과 분리해 두었고, 예약 워크플로는 `--diagnostic`만 쓴다.
- **Discord** 구매 성공 메시지의 `🧠 ML이 고른 번호` 블록: 티켓 블록 아래 슬롯별로 표시한다.

슬롯이 없는 거절·미확인 행은 요청한 모든 게임의 번호를 한 행에 ` / `로 이어 담는다. 자세한 표는 [자동 구매 운영 · 구매 기록](purchase.md#구매-기록)에 있다.

## 검증

```bash
python3 -m unittest discover -s tests -v   # 전체
python3 -m monitor buy --dry-run --diagnostic   # 로그인 없이는 credentials_missing
```

- `tests/test_ml.py`: 원본 엔진과 가중치·절편·순위 대조, 피처 계산, 히스토리 검증, 가중 추출(재현성·범위·중복 없음·가중치 지배력), 번들 데이터 무결성.
- `tests/test_draws.py`: 공개 API 파싱, 백필 순서·한도·시간 예산·실패 시 보존, 이어지지 않는 회차 거부.
- `tests/test_selection.py`: 게임별 독립 추출, 폴백, 폴백 사유 비노출, `genType "2"`/`"0"` 파라미터 형태.
- `tests/test_purchase.py`, `tests/test_catchup.py`: 실제 구매 경로에서 `genType "2"` 전송, 게임별 다른 번호, 히스토리 실패 시 `genType "0"` 전환, `--auto`·`--semi-count`, Discord 줄, 기록의 `반자동` 표시.
- `tests/test_ml_record.py`: 게임별 ML 번호가 `ml_numbers` 열·`--json-log`·Discord 블록에 남고, 진단 출력에는 남지 않는지, 예전 6열 기록이 열 추가 뒤에도 읽히는지(`record-merge` 포함).

실제 반자동 구매 1회는 아직 실행하지 않았다(계정 Secrets는 Actions에만 있다). 첫 평일 실행(월 08:55 KST)에서 Discord 메시지의 모드와 공개 로그의 `selection_mode`로 확인한다.

## 가상 예측 실험 일지

점수 상위 10개·20개를 사지 않고 기록만 해서 무작위 기댓값(1.33개 / 2.67개)과 비교하는 실험은
[ML 실험 일지](ml-experiment.md)에 정리했다. `records/ml_experiment.json`에 회차별로 쌓이고,
`python3 -m monitor stats`·`check --save`가 부를 때 함께 갱신된다.
