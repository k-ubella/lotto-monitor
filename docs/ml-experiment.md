# ML 실험 일지 (가상 Top 10·20 · 실제 반자동)

`records/ml_experiment.json`은 ML 점수 상위 10개·20개를 **사지 않고 기록만 하는 가상 예측**과
실제로 산 반자동 게임의 적중을 회차마다 남긴다. `lotto-lab` 웹페이지의 '🧪 실제 ML 반자동 실험 일지'
섹션이 이 파일을 그대로 읽는다.

```bash
python3 -m monitor ml-experiment --backfill 30     # 최근 30회차를 직전 자료만으로 백테스트
python3 -m monitor ml-experiment --json            # 바뀐 회차와 요약만 JSON으로
python3 -m monitor stats --records records         # 기록 커밋 job이 부르는 명령: 실험 일지도 같이 갱신
```

## 무엇을 남기나

회차 항목 하나에 다음이 들어간다.

| 키 | 뜻 |
| --- | --- |
| `round`, `draw_date` | 회차, 추첨일 |
| `status` | `predicted`(추첨 전) · `settled`(추첨 후 적중 계산 완료) |
| `top10`, `top20` | ML 점수 순 상위 10개·20개. `top10`은 `top20`의 앞부분이다 |
| `training_end`, `training_rounds` | 학습에 쓴 마지막 회차와 회차 수 |
| `actual_numbers`, `bonus` | 그 회차 당첨번호(추첨 후) |
| `top10_hits`, `top20_hits` | 본번호와 겹친 개수. **보너스는 세지 않는다** |
| `games` | 산 게임별 `ml_numbers`(ML이 고정한 번호)와 `auto_numbers`(자동으로 채워진 번호), 각각의 적중 수 |
| `purchases` | 그 회차 구매 요약. `semi_games`(ML 번호가 기록된 게임)의 `ml_picks`/`ml_hits`와 `auto_picks`/`auto_hits`, `unknown_picks`(반자동인데 ML 번호가 기록되기 전에 산 게임), `auto_only_games`(전부 자동) |

## 지키는 규칙

- **누수 없음**: 어떤 회차의 예측이든 그 회차 *직전까지*의 당첨번호로만 학습한다
  (`ml.train(draws, training_end=round-1)`). 백테스트로 과거를 채워도 실제 구매 때와 같은 조건이다.
- **한 번 쓴 예측은 바꾸지 않는다**: 예측은 추첨 전에, 적중 수는 추첨 뒤에 한 번만 쓴다.
  항목이 없던 과거 회차를 나중에 채우면 그 사실이 `training_end`에 남는다.
- **무작위 기댓값**: 45개 중 6개가 나오므로 10개를 찍으면 평균 10×6/45 = 1.33개, 20개면 2.67개,
  번호 하나는 13.33%다. 이 값과 비교해야 성적을 읽을 수 있다.
- **표본이 적다**: 30회차로는 0.1~0.3개 차이가 우연과 구분되지 않는다. 성적이 기댓값보다 조금
  높거나 낮다는 것만으로 모델이 낫다고 말하지 않는다.

## 언제 갱신되나 (워크플로 수정 없이)

| 시점 | 부르는 명령 (기존 워크플로) | 실험 일지에서 하는 일 |
| --- | --- | --- |
| 평일 구매 기록 커밋 | `python -m monitor stats --records records` | 진행 중인 회차의 예측이 없으면 만든다 (학습 1회, 약 2초) |
| 토요일 당첨 확인 | `python -m monitor check --records records --save` | 방금 확인한 회차의 적중 수를 채우고, Discord 알림에 `🧪 ML 가상 예측: Top 10 x/10 …` 한 줄을 덧붙인다 |
| 수동 | `python3 -m monitor ml-experiment --backfill N` | 최근 N회차 백테스트 |

바뀐 항목이 없으면 파일을 건드리지 않는다(불필요한 커밋 방지).
