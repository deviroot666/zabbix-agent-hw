#!/usr/bin/env bash
# One-time setup for the automatic fix stage (SPEC 17). Run on the server, once, with approval.
# 1. docker network "testapp-candidate", --internal: containers on it have no route out.
# 2. log directory for the candidate container: owner 10001 (app user), group adm, mode 2750,
#    like /var/log/testapp (agent2 and the logs MCP read it through the adm group).
# Connecting zabbix-server to the network is done by infra/zabbix/compose.yaml (recreate zabbix-server).
set -euo pipefail
if docker network inspect testapp-candidate >/dev/null 2>&1; then
  echo "network testapp-candidate exists (internal=$(docker network inspect -f '{{.Internal}}' testapp-candidate))"
else
  docker network create --internal testapp-candidate
fi
sudo install -d -o 10001 -g adm -m 2750 /var/log/testapp-candidate
ls -ld /var/log/testapp-candidate
