PY ?= python3.12
VENV := .venv
BIN := $(VENV)/bin

.PHONY: setup test run run-f3 stop demo load up down logs

setup:                       ## venv + dependencies (service, edge, tests)
	test -x $(BIN)/python || $(PY) -m venv $(VENV)
	$(BIN)/pip install -q -r service/requirements.txt -r service/requirements-dev.txt -r edge/requirements.txt

test:                        ## unit + integration tests (no broker needed)
	cd service && ../$(BIN)/python -m pytest -v

run:                         ## brokers + service + gateway + simulator on this machine (needs mosquitto)
	./scripts/run_local.sh

run-f3:                      ## same, forwarding events to the alert monitor on :8000
	F3_URL=http://localhost:8000 ./scripts/run_local.sh

stop:
	./scripts/stop_local.sh

demo:                        ## a loud glass break in the kitchen
	$(BIN)/python -m simulator.ctl event D-210 glass

load:                        ## 300 directly connected devices for 60 s
	$(BIN)/python scripts/demo_setup.py --load 300 --out data
	LOG_LEVEL=WARNING timeout 60 $(BIN)/python -m simulator.devices --mode direct --creds data/load_creds.json --port 1883 --heartbeat 10 || true

up:                          ## Docker Compose stack
	docker compose up -d --build

down:
	docker compose down -v

logs:
	docker compose logs -f device-service edge-gateway
