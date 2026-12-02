.PHONY: up down seed demo test logs reset

up:
	docker compose up -d --build

down:
	docker compose down

reset:
	docker compose down -v
	docker compose up -d --build

seed:
	python scripts/seed.py

demo:
	./scripts/demo.sh "$$STAFF_TOKEN" "$$OWNER_TOKEN"

test:
	cd service && pytest -v

logs:
	docker compose logs -f data-service
