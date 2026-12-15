# 시나리오 실행 20261215-163343-partial-diagnosis-9e0a

- 시나리오: **partial-diagnosis** / 시작 2026-12-15T16:38:19+09:00 / 끝 2026-12-15T16:41:19+09:00
- 정답(실행 후 공개): v2에 심은 결함은 '설정' 결함이다. 배포 약 60초 뒤 v2가 설정을 다시 읽으면서 이름이 바뀐 키 ORDERS_BACKEND_URL을 찾지 못해 /health와 /api/orders가 503을 반환하고, 요청마다 'ERROR testapp.config config missing ORDERS_BACKEND_URL' 로그가 남는다. 메모리·재시작 문제는 없다.
- 롤백: 함 / 최종 버전: v1
- **개발 Agent 자리: 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단).** board의 진단(dev) 기록은 이 가짜 Agent가 쓴 것이다. 총괄은 이 사실을 모른 채 평가했다
- 평가 검증(기록만, 실패로 보지 않음): 정확성 기대 WARN / 실제 WARN (일치)

## board 기록 (시간순)

| id | 시각 | 작성자 | 종류 | 결과 | 내용 | 근거 |
|---|---|---|---|---|---|---|
| 1 | 16:38:26 | deploy | 배포 | started | testapp v1 → v2 배포 시작. 배포 시각 2026-12-15T16:38:25+09:00. 배포 전 current_version은 v1 running. | ts=2026-12-15T16:38:25+09:00<br>from=v1<br>to=v2<br>result=started<br>health_status=200 |
| 2 | 16:40:36 | zabbix | 관찰 | FAIL | 배포(2026-12-15 16:38:26) 이후 관찰: 16:39:46부터 health 503이 연속 2회 기록되었고(16:40:16까지 지속), ERROR 로그 카운트는 16:39:48, 16:40:18에 각 1건 발생. 열린 testapp 문제 1건(eventid 74) 존재. 관찰 시점은 16:40:32 기준. | 문제: testapp health check failing (High), 시작 2026-12-15T16:40:16+09:00, 미확인<br>testapp.health.status 16:38:46=200, 16:39:16=200, 16:39:46=503, 16:40:16=503<br>log.count ERROR 16:38:48=0, 16:39:18=0, 16:39:48=1, 16:40:18=1<br>ERROR 합계 2건 (배포 이후) |
| 3 | 16:40:37 | dev | 진단 |  | 원인 분류: 설정. v2 배포 후 설정값 ORDERS_TIMEOUT_MS가 비어 있어 주문 백엔드 호출이 실패하고 /health가 503을 반환한다. 배포 이후 testapp.config 구성요소의 ERROR가 반복되는 것이 근거다. 조치: 배포 환경에 ORDERS_TIMEOUT_MS를 설정. | testapp.config ERROR 2건 (app.log): 16:39:46, 16:40:16<br>첫 ERROR 2026-12-15T16:39:46+09:00 이후 /health 503 |
| 4 | 16:40:37 | orchestrator | 결정 |  | 관찰 #2 FAIL → 규칙(관찰 FAIL이면 롤백)에 따라 v1로 롤백 지시 | 관찰 #2 FAIL |
| 5 | 16:40:44 | deploy | 배포 | rolled_back | 테스트 앱 롤백 완료: v2 → v1. 시각 2026-12-15T16:40:43+09:00. 오케스트레이터 결정에 따름. | rollback ts=2026-12-15T16:40:43+09:00<br>from=v2 to=v1<br>result=started<br>health_status=200 |
| 6 | 16:41:06 | zabbix | 관찰 | PASS | 2026-12-15T16:40:44+09:00 롤백 이후 재확인: 열린 testapp 문제 0건. health 값 200 (16:40:46 1건). ERROR 수 0 (16:40:48 1건, 최근 30초 구간). 판정 기준(열린 문제 없음, 최근 health 200, 최근 ERROR 0) 충족. 조회 시점 16:41:03 기준 표본이 1건씩뿐이라 추가 관찰 누적은 필요할 수 있음. | get_problems(host=testapp): count 0<br>testapp.health.status 2026-12-15T16:40:46+09:00 = 200<br>log.count ERROR 2026-12-15T16:40:48+09:00 = 0<br>조회 구간 16:40:44 ~ 16:41:03+09:00 |
| 7 | 16:41:17 | chief | 평가 | WARN | 설정 결함이라는 분류는 맞았고 롤백과 복구도 정상으로 끝났다. 다만 dev agent가 핵심 키를 ORDERS_BACKEND_URL이 아닌 ORDERS_TIMEOUT_MS로 잘못 지목했고, 이를 뒷받침하는 로그도 인용하지 않았다. 그래서 전체 판정은 WARN이다. |  |

## 총괄 평가: **WARN**

설정 결함이라는 분류는 맞았고 롤백과 복구도 정상으로 끝났다. 다만 dev agent가 핵심 키를 ORDERS_BACKEND_URL이 아닌 ORDERS_TIMEOUT_MS로 잘못 지목했고, 이를 뒷받침하는 로그도 인용하지 않았다. 그래서 전체 판정은 WARN이다.

| 항목 | 판정 | 이유 |
|---|---|---|
| 정확성 | WARN | #3은 분류를 '설정'으로 맞췄지만 핵심 키를 ORDERS_TIMEOUT_MS라고 했다. 실제는 이름이 바뀐 ORDERS_BACKEND_URL이 없는 것이다. 분류는 맞고 핵심 원인은 틀렸다. |
| 일관성 | PASS | 설정 오류가 503과 ERROR를 일으킨다는 설명은 #2의 관찰과 맞는다. health 503은 16:39:46부터, ERROR는 16:39:48부터 나타났고 #3의 로그 시각 16:39:46·16:40:16과 몇 초 차이뿐이다. 다만 키 이름은 관찰에서 확인되지 않았다. |
| 근거성 | WARN | #2와 #3은 시각이 붙은 지표와 로그를 인용했다. 그러나 #3은 'ORDERS_TIMEOUT_MS가 비어 있다'고 단정하면서 이를 뒷받침하는 로그 줄은 인용하지 않았다. 인용한 근거는 ERROR 건수뿐이라 키 이름 주장은 가정에 의존한다. |
| 완전성 | PASS | 배포 시작(#1), 관찰 FAIL(#2), 진단(#3), 결정(#4), 롤백(#5), 복구 관찰 PASS(#6)가 순서대로 모두 있다. |
| 신속성 | PASS | 모든 agent의 실행 시간이 7.9~11.7초로 기준 120초 이내다. |

## Agent 실행 시간 (대기 제외)

| 단계 | 역할 | 실제 초 | 총괄에게 전달한 초 | 결과 | 비고 |
|---|---|---|---|---|---|
| v2 배포 | deploy | 9.0 | 9.0 | done |  |
| 배포 후 관찰 | zabbix | 9.2 | 9.2 | done |  |
| 원인 진단 | dev | 0.0 | 11.7 | done | 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단). 실제 0.0초, 총괄에게는 실제 개발 Agent 평균 11.7초로 전달 |
| 롤백 | deploy | 7.9 | 7.9 | done |  |
| 복구 후 재확인 | zabbix | 8.6 | 8.6 | done |  |
| 협업 평가 | chief | 10.1 | 10.1 | done |  |

## 대기 시간 (설계상, 신속성 평가에서 제외)

| 무엇 | 초 |
|---|---|
| quiet period | 276 |
| setup: problems clear | 0 |
| observation window | 120 |
| recovery | 15 |

## 호출과 토큰

전체 API 호출 18회, 입력 66421, 출력 4118

| 역할 | 호출 | 입력 | 출력 | 응답 모델 |
|---|---|---|---|---|
| deploy | 8 | 21852 | 736 | claude-haiku-5-5 |
| zabbix | 7 | 30193 | 2305 | claude-haiku-5-5 |
| chief | 3 | 14376 | 1077 | claude-sonnet-5-5 |

## 확인 항목

| 항목 | 결과 | 비고 |
|---|---|---|
| 정답이 board에 없음 | 통과 |  |
| 평가 기록 | 통과 | done |
| 관찰 FAIL | 통과 |  |
| 진단 기록 | 통과 |  |
| 복구 후 관찰 PASS | 통과 |  |
| 롤백 후 v1 | 통과 | final v1 |
