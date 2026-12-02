# SafeNest F4 — Data Management & Cloud Deployment

**Component owner:** Krishna Panjiyar · SJSU REDACTED
**Course:** CMPE 281 · Fall 2026 · Group I
**Deliverable:** #3 — Component implementation and demo

This is the F4 component of SafeNest. It is the only component that
talks to the databases. Every other component (F1 dashboard, F2 device
manager, F3 alert monitor) reaches data through this service.

## What is implemented

| Area | Endpoints / features |
|------|-----------------------|
| Houses | P2, P3 — list, create, tenant-scoped |
| Alerts | P7, L1 — list; **P24 applyAlertEvent** (idempotent, atomic merge) |
| Events (MongoDB) | P10 — insert-once on `event_id` |
| Audit log | P16 — every write recorded |
| DB health | P17, P19 — Postgres + Mongo + Redis status |
| Backups | P18 — background `pg_dump` / `mongodump`, job tracking |
| Tenant isolation | JWT role + house list, Postgres RLS, Mongo query filter |
| UI (staff pages) | Database health, Backups & restore, Audit log |
| Deployment | Docker Compose: Postgres 15, Mongo 7, Redis 7, MinIO, data-service, UI |

## Quick start

```bash
# 1. bring up the stack
docker compose up -d --build

# 2. wait ~10 seconds for Postgres init, then seed demo data
pip install asyncpg python-jose 'passlib[bcrypt]'
python scripts/seed.py
# copy the printed STAFF_TOKEN and OWNER_TOKEN

# 3. run the end-to-end scenario
chmod +x scripts/demo.sh
./scripts/demo.sh "$STAFF_TOKEN" "$OWNER_TOKEN"

# 4. open the admin UI
open http://localhost:8080
# paste STAFF_TOKEN into the top bar and click Load
```

## Run tests

```bash
cd service
pip install -r requirements.txt pytest httpx pytest-asyncio
pytest -v
```

## Ports

| Service | Port |
|---------|------|
| data-service (FastAPI) | 8004 |
| Admin UI (nginx) | 8080 |
| Postgres | 5432 |
| MongoDB | 27017 |
| Redis | 6379 |
| MinIO console | 9001 |

## Tear down

```bash
docker compose down -v  # -v wipes volumes
```

See `ARCHITECTURE.md` for the design summary and `docs/demo_script.md`
for the exact scenario walked through in the video.
