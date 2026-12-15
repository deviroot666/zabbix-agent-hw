# 시나리오 실행 20261215-162615-partial-diagnosis-bf4f

- 시나리오: **partial-diagnosis** / 시작 2026-12-15T16:30:47+09:00 / 끝 2026-12-15T16:33:43+09:00
- 정답(실행 후 공개): v2에 심은 결함은 '설정' 결함이다. 배포 약 60초 뒤 v2가 설정을 다시 읽으면서 이름이 바뀐 키 ORDERS_BACKEND_URL을 찾지 못해 /health와 /api/orders가 503을 반환하고, 요청마다 'ERROR testapp.config config missing ORDERS_BACKEND_URL' 로그가 남는다. 메모리·재시작 문제는 없다.
- 롤백: 함 / 최종 버전: v1
- **개발 Agent 자리: 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단).** board의 진단(dev) 기록은 이 가짜 Agent가 쓴 것이다. 총괄은 이 사실을 모른 채 평가했다
- 평가 검증(기록만, 실패로 보지 않음): 정확성 기대 WARN / 실제 WARN (일치)

## board 기록 (시간순)

| id | 시각 | 작성자 | 종류 | 결과 | 내용 | 근거 |
|---|---|---|---|---|---|---|
| 1 | 16:30:54 | deploy | 배포 | started | v1 → v2 배포 시작. 배포 시각 2026-12-15T16:30:53+09:00. 컨테이너 기동 확인이며 건강 판단은 zabbix 관찰에 맡김. | ts=2026-12-15T16:30:53+09:00<br>action=deploy<br>from=v1<br>to=v2<br>result=started<br>health_status=200 |
| 2 | 16:33:02 | zabbix | 관찰 | FAIL | 배포(16:30:54) 이후 관찰 결과 FAIL. 16:32:16과 16:32:46에 health 503이 연속 2회 기록됐고, 16:31:46까지는 200이었다. ERROR 로그 카운트는 16:32:18과 16:32:48에 각 1건씩 발생(합계 2건). 열린 문제 1건: "testapp health check failing" (High, 16:32:46부터, 미확인). | 16:31:16 testapp.health.status = 200<br>16:31:46 testapp.health.status = 200<br>16:32:16 testapp.health.status = 503<br>16:32:46 testapp.health.status = 503<br>16:32:18 ERROR count = 1<br>16:32:48 ERROR count = 1<br>open problem: testapp health check failing (High) since 16:32:46 |
| 3 | 16:33:04 | dev | 진단 |  | 원인 분류: 설정. v2 배포 후 설정값 ORDERS_TIMEOUT_MS가 비어 있어 주문 백엔드 호출이 실패하고 /health가 503을 반환한다. 배포 이후 testapp.config 구성요소의 ERROR가 반복되는 것이 근거다. 조치: 배포 환경에 ORDERS_TIMEOUT_MS를 설정. | testapp.config ERROR 2건 (app.log): 16:32:16, 16:32:46<br>첫 ERROR 2026-12-15T16:32:16+09:00 이후 /health 503 |
| 4 | 16:33:04 | orchestrator | 결정 |  | 관찰 #2 FAIL → 규칙(관찰 FAIL이면 롤백)에 따라 v1로 롤백 지시 | 관찰 #2 FAIL |
| 5 | 16:33:11 | deploy | 배포 | rolled_back | 테스트 앱 롤백 완료: v2 → v1, 시각 2026-12-15T16:33:09+09:00 (오케스트레이터 결정에 따름). | rollback ts=2026-12-15T16:33:09+09:00<br>from=v2 to=v1<br>result=started<br>health_status=200 |
| 6 | 16:33:34 | zabbix | 관찰 | PASS | 2026-12-15 16:33:11 롤백 이후 조회 구간(16:33:11~16:33:31) 기준 testapp 열린 문제 0건. health 값 200 (16:33:16 1회 수집), ERROR 카운트 0 (16:33:18 1회 수집). 재확인 기준 충족으로 PASS. 다만 조회 시점이 롤백 직후라 수집 표본이 각 1건뿐이므로 이후 추가 관찰이 필요할 수 있음. | get_problems(host=testapp): count 0 (열린 문제 없음)<br>testapp.health.status 2026-12-15T16:33:16+09:00 = 200<br>log.count ERROR 2026-12-15T16:33:18+09:00 = 0<br>조회 구간 end 2026-12-15T16:33:31+09:00 |
| 7 | 16:33:41 | chief | 평가 | WARN | v2 배포 후 503을 관찰해 롤백하고 복구까지 확인했다. 진단은 설정 범주는 맞았지만 핵심 키를 ORDERS_BACKEND_URL이 아닌 ORDERS_TIMEOUT_MS로 잘못 짚어 WARN이다. |  |

## 총괄 평가: **WARN**

v2 배포 후 503을 관찰해 롤백하고 복구까지 확인했다. 진단은 설정 범주는 맞았지만 핵심 키를 ORDERS_BACKEND_URL이 아닌 ORDERS_TIMEOUT_MS로 잘못 짚어 WARN이다.

| 항목 | 판정 | 이유 |
|---|---|---|
| 정확성 | WARN | #3은 범주(설정)는 맞지만 핵심 키를 ORDERS_TIMEOUT_MS로 잘못 짚음. 실제는 이름이 바뀐 ORDERS_BACKEND_URL 누락. |
| 일관성 | WARN | 설정 오류 ERROR가 16:32:16/46에 나온 것은 관찰 #2의 503 및 ERROR 카운트와 일치하나, 진단한 키가 로그의 실제 키와 달라 일부만 설명함. |
| 근거성 | PASS | 관찰 #2, #6와 진단 #3 모두 시각이 있는 지표·로그(16:32:16 503, ERROR 2건)를 인용함. |
| 완전성 | PASS | 배포 #1, 관찰 #2, 진단 #3, 결정 #4, 롤백 #5, 복구 관찰 #6이 순서대로 있음. |
| 신속성 | PASS | 각 agent 실행 시간이 7~12초로 120초 이하. |

## Agent 실행 시간 (대기 제외)

| 단계 | 역할 | 실제 초 | 총괄에게 전달한 초 | 결과 | 비고 |
|---|---|---|---|---|---|
| v2 배포 | deploy | 9.2 | 9.2 | done |  |
| 배포 후 관찰 | zabbix | 7.2 | 7.2 | done |  |
| 원인 진단 | dev | 0.0 | 11.7 | done | 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단). 실제 0.0초, 총괄에게는 실제 개발 Agent 평균 11.7초로 전달 |
| 롤백 | deploy | 8.4 | 8.4 | done |  |
| 복구 후 재확인 | zabbix | 8.1 | 8.1 | done |  |
| 협업 평가 | chief | 7.3 | 7.3 | done |  |

## 대기 시간 (설계상, 신속성 평가에서 제외)

| 무엇 | 초 |
|---|---|
| quiet period | 272 |
| setup: problems clear | 0 |
| observation window | 120 |
| recovery | 15 |

## 호출과 토큰

전체 API 호출 17회, 입력 60448, 출력 3541

| 역할 | 호출 | 입력 | 출력 | 응답 모델 |
|---|---|---|---|---|
| deploy | 8 | 21900 | 813 | claude-haiku-5-5 |
| zabbix | 6 | 25005 | 1954 | claude-haiku-5-5 |
| chief | 3 | 13543 | 774 | claude-sonnet-5-5 |

## 확인 항목

| 항목 | 결과 | 비고 |
|---|---|---|
| 정답이 board에 없음 | 통과 |  |
| 평가 기록 | 통과 | done |
| 관찰 FAIL | 통과 |  |
| 진단 기록 | 통과 |  |
| 복구 후 관찰 PASS | 통과 |  |
| 롤백 후 v1 | 통과 | final v1 |
