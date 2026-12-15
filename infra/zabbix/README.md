# infra/zabbix

Zabbix 8.0 LTS를 Docker Compose로 설치한다. 구성은 server, web(nginx), PostgreSQL, agent2.

## 버전 근거 (2026-12-15 확인)
| 항목 | 값 | 근거 |
|---|---|---|
| Zabbix 8.0 LTS | 2026-11-05 출시. 정식 최신 패치는 8.0.0 (8.0.1rc1은 RC 단계) | https://www.zabbix.com/life_cycle_and_release_policy , https://www.zabbix.com/release_notes |
| 지원 PostgreSQL | 15.0 ~ 19.x (19는 8.0.1에서 추가됨) | https://www.zabbix.com/documentation/8.0/en/manual/installation/requirements , 8.0.1rc1 릴리스 노트 |
| 이미지 이름 | `zabbix/zabbix-server-pgsql`, `zabbix/zabbix-web-nginx-pgsql`, `zabbix/zabbix-agent2` | https://www.zabbix.com/documentation/8.0/en/manual/installation/containers |
| 태그 형식 | `alpine-8.0-latest`, `alpine-8.0.*` (`ubuntu-`, `ol-`도 있음) | https://github.com/zabbix/zabbix-docker/blob/8.0/Dockerfiles/agent2/README.md |
| PostgreSQL 이미지 | 공식 compose 기본값 `postgres:18-alpine` | https://github.com/zabbix/zabbix-docker/blob/8.0/.env |
| 환경변수 | DB_SERVER_HOST, POSTGRES_USER/PASSWORD/DB, ZBX_SERVER_HOST, PHP_TZ, ZBX_HOSTNAME, ZBX_SERVER_ACTIVE | zabbix-docker 8.0 `env_vars/`, 이미지별 README |
| agent2 실행 사용자 | uid 1997 (ubuntu Dockerfile 기준). alpine은 설치 직전 확인 | https://github.com/zabbix/zabbix-docker/blob/8.0/Dockerfiles/agent2/ubuntu/Dockerfile |
| 웹 기본 계정 | Admin / zabbix → 첫 로그인 직후 변경 | https://www.zabbix.com/documentation/8.0/en/manual/installation/guides/basic_config/login |

## 설치 직전 확인 (서버, 이미지 pull 후)
문서만으로 확정하지 못한 항목은 실제 이미지를 열어 확인한다.
```bash
cd ~/zabbix-agent-hw/infra/zabbix
docker compose pull
docker image inspect -f '{{.Config.ExposedPorts}}' zabbix/zabbix-web-nginx-pgsql:alpine-8.0.0   # 8080/tcp 기대
docker image inspect -f '{{.Config.User}}'         zabbix/zabbix-agent2:alpine-8.0.0             # 1997 기대
docker image inspect -f '{{.Config.Env}} {{.Config.Volumes}}' postgres:18-alpine                 # PGDATA=/var/lib/postgresql/18/docker 기대
docker compose config --quiet && echo compose OK
```

## 비밀번호 생성 (화면에 출력하지 않음)
```bash
cd ~/zabbix-agent-hw/infra/zabbix
umask 077
[ -e .env ] && { echo ".env 이미 있음 → 중단"; exit 1; }
pw=$(openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 32)
{ grep -v '^POSTGRES_PASSWORD=' .env.example; printf 'POSTGRES_PASSWORD=%s\n' "$pw"; } > .env
unset pw
chmod 600 .env
stat -c '%a %n' .env
grep -c '^POSTGRES_PASSWORD=[A-Za-z0-9]\{32\}$' .env   # 1이면 정상 (값은 출력 안 함)
```
`printf`는 셸 내장 명령이라 비밀번호가 프로세스 인자(`ps`)에 나타나지 않는다.

## 설계 메모
- 10050·10051은 `ports`로 열지 않는다. `zbx` 도커 네트워크 안에서만 쓴다.
- 웹은 초기 단계라 `WEB_BIND=127.0.0.1`. 계정 작업이 끝나면 SPEC 4절의 최종 상태(8080 공개)로 바꾼다.
- agent2는 호스트 `/var/log`를 `/host/var/log`에 읽기 전용으로 마운트하고, 호스트 `adm`(gid 4) 그룹을 더한다. 로그 항목 키는 `log[/host/var/log/syslog]` 형식이다.
- 기본 호스트 "Zabbix server"의 agent 인터페이스는 127.0.0.1이다. agent2가 별도 컨테이너이므로 설치 후 DNS `zabbix-agent2`, 포트 10050으로 바꾼다.
