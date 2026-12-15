# dashboard: 시연용 화면 (SPEC 16, 1차)

Agent 협업(board 기록과 총괄 평가)을 한 화면에 보여 주는 **읽기 전용** 화면이다. 표준 라이브러리만 쓴다(새 패키지 없음).

## 1차 범위
- 한 실행의 board 기록을 시간순으로 보여 준다. 글자로만 표시하고 마스킹을 거친다
- 총괄 판정: 종합 판정, 기준별 판정과 이유. 기준 키는 그대로 받아 표시한다(`fix_safety` → 수정 안전성, 모르는 키는 키 이름 그대로)
- 지난 실행 목록. 행을 누르면 그 실행을 보여 준다. 화면은 10초마다 새로 읽는다
- 끝난 실행을 외부 자원 없는 HTML 파일 하나로 내보낸다

## 실행
서버, 저장소 루트에서 (실행 전 승인을 받는다. SPEC 15의 반복 실행 중에는 띄우지 않는다):
```
dashboard/run.sh            # systemd-run --user --scope, MemoryMax=64M, 127.0.0.1:8765
```
PC에서 SSH 터널(`<server-alias>`는 자기 ssh 설정의 별칭):
```
ssh -N -L 8765:127.0.0.1:8765 <server-alias>
```
그다음 브라우저에서 `http://127.0.0.1:8765/`를 연다.

PC에서 표본 데이터로 미리 보기:
```
.venv\Scripts\python.exe dashboard\dash_server.py --data-root dashboard\tests\fixtures\real
```

## 내보내기
```
python dashboard/dash_export.py <run_id> [-o OUT.html] [--data-root VAR_DIR]   # 기본 출력 var/exports/<run_id>.html
```
화면의 "HTML로 내보내기" 링크(GET `/export/<run_id>.html`)도 같은 파일을 만든다. 진행 중인 실행은 거부한다(409).
저장된 보고서(`docs/runs/*.md`)는 `dashboard/md_to_fixture.py`로 board JSONL로 되돌릴 수 있다.

## 안전 설계
- `127.0.0.1`에만 바인드(코드에 고정). 8080·10050·10051 포트는 거부. 외부 공개 포트는 늘지 않는다
- GET/HEAD만 받는다. 상태를 바꾸는 경로가 없고 요청 본문을 읽지 않는다. 파일은 읽기만 한다
- Host 헤더의 이름이 `127.0.0.1`이나 `localhost`가 아니면 400 (DNS rebinding 방지). 포트는 상관없음: 터널이 다른 로컬 포트를 쓸 수 있음(`ssh -N -L 18765:127.0.0.1:8765 lighthouse`)
- CSP: `default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'` 등. 외부 글꼴·스크립트·스타일 없음(시스템 글꼴만)
- 화면은 `textContent`로만 글을 넣는다(`innerHTML` 등은 테스트로 금지). 내보내기는 `html.escape`, 스크립트 없음, style은 sha256 해시로만 허용
- 모든 글은 `shared.masking.mask`를 거친다. run_id는 `[A-Za-z0-9_-]{1,100}`만 받고, 경로가 board 디렉터리 바로 아래인지 확인한다
- 동시 요청 8개, 요청당 10초 타임아웃, 파일당 4MB까지만 읽는다

## 테스트
```
.venv\Scripts\python.exe -m pytest -q dashboard/tests
```
`tests/fixtures/real/`은 `docs/runs/20261215-120443-wrong-diagnosis-0071.md`를 `md_to_fixture.py`로 바꾼 실제 기록이다(테스트가 변환 결과와 같은지 확인한다). 나머지 표본은 테스트 안에서 만드는 가짜 데이터다.

## 2차 예정, 미검증
- Zabbix 문제 목록 패널과 Zabbix 클라이언트(토큰은 서버 프로그램 안에만)
- 테스트 앱 현재 버전(배포 기록의 마지막 started)과 `/health` 상태(Zabbix 항목 `testapp.health.status`)
- 평가 요약 표(`var/runs/eval-summary-*.json`, 기준 열은 기록에 나온 기준의 합집합)
- 호출 수와 예상 비용 패널(`var/usage.jsonl`, 공식 단가, 캐시 토큰은 개수만 표시하고 비용에서 제외)
- board 실시간 추가(2초 간격 `since` 폴링)
- 서버에서 메모리 사용량 실측(`free -m`, 프로세스 RSS)
