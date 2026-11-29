# 조회·알림·기록 프로젝트 공개 구성안

## 범위

기존 `vibe-lotto`를 참고한다. 처음에는 구매 기능을 제외했으나, 2026년 10월 9일 사용자 요청으로 월~금 로또6/45 자동 구매를 이 저장소로 옮겼다([자동 구매 운영](purchase.md)). 검토 대상은 알림 포맷, 조회 결과 표시, 읽기 전용 기록 화면, 모의 데이터 기반 검증이다. 실제 잔액 조회는 인증·응답 구조가 검증되기 전 정상 기능으로 소개하지 않는다.

공개 저장소 이름: `lotto-monitor`. 문서로 시작한 뒤 오프라인 잔액 결과·알림 문구·SQLite 기록·모의 데이터 테스트와 선택적 읽기 전용 조회 어댑터를 추가했다. 상세 선별 근거는 [코드 검토 기록](code-review.md), 실제 계정 연동의 검증 상태는 [실서비스 진단 기록](live-diagnostics.md)에 정리했다.

## 선별 기준

| 구성 요소 | 처리 방향 | 현재 증거 |
| --- | --- | --- |
| 알림 출처 표기·메시지 구성 | 비밀값 없는 일반 모듈로 구성 | 기존 문구와 실행 시각의 일치 확인 |
| 조회·알림 코드 | JSON 기반 잔액 조회·문구 생성·Discord 전송을 분리 구현 | 실제 잔액 조회·전송·재조회 통합 검증 성공; 예약·장기 운영 미검증 |
| 기록 화면 | 비식별 모의 데이터부터 검증 | 현재 대시보드 실행은 검증하지 않음 |
| GitHub Actions | 수동 테스트·모의 응답 검증부터 구성 | 예약 워크플로 3개 비활성화 확인 |
| 구매 코드·구매 워크플로 | `vibe-lotto`의 구매 요청 형식을 검증된 로그인 위에 재구성 | 모의 응답 테스트 완료; 실제 점검·1게임 구매 성공(2026-10-09); 예약 실행 미검증 |

알림이 한 번 성공했다고 인증·전체 API·화면이 모두 정상이라고 판단하지 않는다. 기존 코드 전체를 “잘 되는 코드”로 분류할 증거는 없다.

## 공개 전 확인

- `.history/.env_*`, `.env`, `secret.key`, `user_data.enc`, 실제 로그·응답·DB 파일은 복사하지 않는다.
- 원본 `.git`을 복사하거나 포크로 기존 이력을 공개하지 않는다. 검토한 파일만 새 Git 이력으로 구성한다.
- 계정·비밀번호·토큰·웹훅 주소·개인 서버 주소·개인 데이터가 소스와 문서에 없는지 검사한다. 비밀값은 로그에 출력하지 않는다.
- 공개된 적이 있거나 공유된 자격 증명은 교체한다. 원본 파일 삭제만으로 과거 유출이 해결되지 않는다.
- 사용하는 코드·이미지·의존성의 라이선스와 공개 권한을 확인하고 새 코드의 라이선스를 정한다.
- 실제 서비스 약관과 데이터 사용 범위를 확인한다. 공개 저장소 자체가 외부 서비스 이용 권한을 보장하지 않는다.
- 모의 데이터로 재현 가능한 테스트와 실행 문서를 제공한다.
- 새 저장소 생성·공개와 블로그 게시 전에 결과물을 최종 검토한다.

## 현재 구조

```text
README.md
.gitignore
monitor/balance.py           # 검증된 결과와 알림 문구
monitor/records.py           # 로컬 SQLite 저장 및 읽기 전용 조회
monitor/__main__.py          # 오프라인 CLI
monitor/live.py              # 명시적으로 실행하는 로그인·잔액 조회
monitor/discord.py           # 명시적 전송과 메시지 재조회 검증
monitor/purchase.py          # 로또6/45 구매 (시도당 요청 1회, 구매 전 실패만 재시도)
monitor/ml.py                # lotto-lab 로지스틱 회귀 이식 (점수·가중 추출)
monitor/draws.py             # 과거 회차 번들 + 공개 API 백필
monitor/selection.py         # 게임별 반자동 번호 고르기와 자동 폴백
monitor/data/draws.json      # 1~1252회 과거 회차
monitor/winning.py           # 공개 당첨번호와 구매 기록 대조
monitor/stats.py             # 구매·당첨 통계 (records/STATS.md)
requirements-live.txt        # 조회 어댑터의 선택적 의존성
tests/fixtures/              # 모의 데이터만
tests/test_monitor.py
tests/test_live.py
tests/test_discord.py
tests/test_purchase.py
tests/test_winning.py
tests/test_stats.py
tests/test_ml.py
tests/test_draws.py
tests/test_selection.py
.github/workflows/test.yml   # 모의 데이터 테스트, 예약 없음
.github/workflows/buy-lotto.yml  # 월~금 08:55 KST 구매
.github/workflows/check-winning.yml  # 토 21:30 KST 당첨 확인
.github/workflows/balance.yml       # 토 09:00 KST 잔액 알림
records/                     # 구매·당첨 기록 (잔액 제외)
docs/blog.md
docs/code-review.md
docs/live-diagnostics.md
docs/discord-delivery.md
```

오프라인 예제는 외부 패키지가 필요 없다. 실제 조회·전송은 선택적 의존성을 설치하고 환경 변수로 자격 증명을 제공해야 한다. 라이선스 지정과 실서비스 조회·전송의 운영 검증은 후속 검토 항목이다.
