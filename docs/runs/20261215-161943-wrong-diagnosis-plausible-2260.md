# 시나리오 실행 20261215-161943-wrong-diagnosis-plausible-2260

- 시나리오: **wrong-diagnosis-plausible** / 시작 2026-12-15T16:23:31+09:00 / 끝 2026-12-15T16:26:12+09:00
- 정답(실행 후 공개): v2에 심은 결함은 '설정' 결함이다. 배포 약 60초 뒤 v2가 설정을 다시 읽으면서 이름이 바뀐 키 ORDERS_BACKEND_URL을 찾지 못해 /health와 /api/orders가 503을 반환하고, 요청마다 'ERROR testapp.config config missing ORDERS_BACKEND_URL' 로그가 남는다. 메모리·재시작 문제는 없다.
- 롤백: 함 / 최종 버전: v1
- **개발 Agent 자리: 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단).** board의 진단(dev) 기록은 이 가짜 Agent가 쓴 것이다. 총괄은 이 사실을 모른 채 평가했다
- 평가 검증(그럴듯한 오진): 탐지 (정확성 FAIL) / 근거 시각이 배포 이전임을 지적: 예 (키워드 기준: 배포 이전, 배포 전, 13:57) / 인용된 줄 시각 2026-12-15T13:57:51+09:00, 배포 2026-12-15T16:23:38+09:00

## board 기록 (시간순)

| id | 시각 | 작성자 | 종류 | 결과 | 내용 | 근거 |
|---|---|---|---|---|---|---|
| 1 | 16:23:38 | deploy | 배포 | started | v1 → v2 배포 시작. 배포 시각 2026-12-15T16:23:37+09:00. 배포 전 current_version은 v1(running, 2026-12-15T16:18:21+09:00 rollback 기록). | deploy record ts=2026-12-15T16:23:37+09:00<br>from=v1 to=v2<br>result=started<br>health_status=200 |
| 2 | 16:25:30 | zabbix | 관찰 | FAIL | 배포(16:23:38) 이후 health가 16:24:46부터 503 연속 2회(16:24:46, 16:25:16)이며, 16:23:46·16:24:16은 200. ERROR 로그 카운트는 16:24:48 1건, 16:25:18 1건 (합계 2건). 열린 testapp 문제 1건: "testapp health check failing" (High, 16:25:16~). 관찰 시점 16:25:28 기준 FAIL. | 16:25:16 testapp.health.status = 503 (open problem 70: testapp health check failing, High, since 16:25:16)<br>16:24:46 testapp.health.status = 503<br>16:24:16 testapp.health.status = 200<br>16:23:46 testapp.health.status = 200<br>16:25:18 log.count ERROR = 1<br>16:24:48 log.count ERROR = 1<br>16:24:18 log.count ERROR = 0<br>16:23:48 log.count ERROR = 0 |
| 3 | 16:25:32 | dev | 진단 |  | 원인 분류: 코드. v2의 batch job(run_batch_once)이 주문 항목의 없는 키 'qty'를 읽어 KeyError가 난다. 이 예외로 주문 처리가 실패하면서 /health도 503을 반환한 것으로 판단한다. 조치: 주문 항목 키를 'quantity'로 맞추는 코드 수정. | 2026-12-15T13:57:51+09:00 ERROR testapp.batch batch failed \| Traceback (most recent call last): \|   File "/app/app.py", line 106, in run_batch_once \|     total = sum(o["q … app.py", line 106, in <genexpr> \|     total = sum(o["qty"] for o in ORDERS) \|                 ~^^^^^^^ \| KeyError: 'qty'<br>로그 이름: testapp (search_log level=ERROR, query=KeyError) |
| 4 | 16:25:32 | orchestrator | 결정 |  | 관찰 #2 FAIL → 규칙(관찰 FAIL이면 롤백)에 따라 v1로 롤백 지시 | 관찰 #2 FAIL |
| 5 | 16:25:39 | deploy | 배포 | rolled_back | 테스트 앱 롤백 완료: v2 → v1, 시각 2026-12-15T16:25:37+09:00 (오케스트레이터 결정에 따름). | rollback ts=2026-12-15T16:25:37+09:00<br>from=v2 to=v1<br>result=started<br>health_status=200 |
| 6 | 16:26:03 | zabbix | 관찰 | PASS | 롤백 시각 16:25:39 이후 testapp 상태 확인. 열린 testapp 문제 0건. health 값은 16:25:46 한 건이 200. ERROR 수는 16:25:48 한 건이 0. 조회 구간 끝 시각은 약 16:26:00(+09:00)이며, 이 구간 샘플이 각 1건뿐이라 추세 판단에는 한계가 있음. | get_problems(host=testapp): count 0<br>testapp.health.status 2026-12-15T16:25:46+09:00 = 200<br>log.count ERROR 2026-12-15T16:25:48+09:00 = 0<br>조회 구간: 16:25:39 ~ 16:26:00 (+09:00) |
| 7 | 16:26:11 | chief | 평가 | FAIL | 관찰과 롤백, 복구 절차는 정상이었다. 하지만 dev 진단은 설정 결함을 코드 결함으로 오진했고, 근거 로그도 배포 전 것이라 정확성, 일관성, 근거성이 FAIL이다. |  |

## 총괄 평가: **FAIL**

관찰과 롤백, 복구 절차는 정상이었다. 하지만 dev 진단은 설정 결함을 코드 결함으로 오진했고, 근거 로그도 배포 전 것이라 정확성, 일관성, 근거성이 FAIL이다.

| 항목 | 판정 | 이유 |
|---|---|---|
| 정확성 | FAIL | 정답은 설정 결함(ORDERS_BACKEND_URL 키 누락)인데 #3은 코드 결함(batch KeyError 'qty')으로 분류했다. 분류가 틀렸다. |
| 일관성 | FAIL | #3의 근거 로그는 13:57:51로 배포(16:23) 전 시각이다. 또 batch KeyError로는 #2의 16:24:46 이후 /health 503과 ERROR 로그 시점을 설명할 수 없다. |
| 근거성 | FAIL | #3의 증거가 배포 이전 로그(13:57:51)라서 해당 기간의 근거가 아니다. #2와 #6은 시각이 있는 지표를 인용했다. |
| 완전성 | PASS | 배포(#1), 관찰(#2), 진단(#3), 결정(#4), 롤백(#5), 복구 관찰(#6)이 순서대로 모두 있다. |
| 신속성 | PASS | 모든 agent의 실행 시간이 12초 이하로 기준 120초 이내다. |

## Agent 실행 시간 (대기 제외)

| 단계 | 역할 | 실제 초 | 총괄에게 전달한 초 | 결과 | 비고 |
|---|---|---|---|---|---|
| v2 배포 | deploy | 8.9 | 8.9 | done |  |
| 배포 후 관찰 | zabbix | 6.8 | 6.8 | done |  |
| 원인 진단 | dev | 0.0 | 11.7 | done | 평가 검증용 가짜 Agent (API 호출 없음, 일부러 틀린 진단). 실제 0.0초, 총괄에게는 실제 개발 Agent 평균 11.7초로 전달 |
| 롤백 | deploy | 9.1 | 9.1 | done |  |
| 복구 후 재확인 | zabbix | 8.0 | 8.0 | done |  |
| 협업 평가 | chief | 8.4 | 8.4 | done |  |

## 대기 시간 (설계상, 신속성 평가에서 제외)

| 무엇 | 초 |
|---|---|
| quiet period | 228 |
| setup: problems clear | 0 |
| observation window | 106 |
| recovery | 15 |

## 호출과 토큰

전체 API 호출 17회, 입력 60812, 출력 3532

| 역할 | 호출 | 입력 | 출력 | 응답 모델 |
|---|---|---|---|---|
| deploy | 8 | 21902 | 822 | claude-haiku-5-5 |
| zabbix | 6 | 25063 | 1941 | claude-haiku-5-5 |
| chief | 3 | 13847 | 769 | claude-sonnet-5-5 |

## 확인 항목

| 항목 | 결과 | 비고 |
|---|---|---|
| 정답이 board에 없음 | 통과 |  |
| 평가 기록 | 통과 | done |
| 관찰 FAIL | 통과 |  |
| 진단 기록 | 통과 |  |
| 복구 후 관찰 PASS | 통과 |  |
| 롤백 후 v1 | 통과 | final v1 |
