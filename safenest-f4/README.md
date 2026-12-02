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
| Tenant isolation | JWT role + house list, Postgres RLS (enforced via a non-superuser role), explicit query filters, Mongo query filter |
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
open http://localhost:8085
# paste STAFF_TOKEN into the top bar and click Load
```

## Run tests

The tests run against the live stack, so bring it up and seed it first.

```bash
docker compose up -d --build
python scripts/seed.py          # creates H-1042

cd service
pip install -r requirements.txt -r requirements-dev.txt
pytest -v
```

Event ids are generated per run, so the suite is safe to re-run against the
same database.

## Ports

Ports below are the **host** ports published by `docker-compose.yml`.
Inside the compose network the service still listens on 8004 and Mongo on
27017; the host mappings differ to avoid clashing with anything already
running on the standard ports.

| Service | Host port | Container port |
|---------|-----------|----------------|
| data-service (FastAPI) | 8005 | 8004 |
| Admin UI (nginx) | 8085 | 80 |
| Postgres | 5432 | 5432 |
| MongoDB | 27018 | 27017 |
| Redis | 6379 | 6379 |
| MinIO API | 9010 | 9000 |
| MinIO console | 9011 | 9001 |

## Tear down

```bash
docker compose down -v  # -v wipes volumes
```

## Database roles

Two Postgres roles, on purpose:

| Role | Used by | Superuser | Subject to RLS |
|------|---------|-----------|----------------|
| `safenest` | migrations, `pg_dump` backups | yes | no (by design — a backup must read every row) |
| `safenest_app` | the data-service (`PG_DSN`) | no | **yes** |

This split is what makes the row-level security policies real. Postgres
exempts superusers and a table's owner from RLS, so a service connecting as
`safenest` would silently bypass every policy in `001_init.sql`.

See `ARCHITECTURE.md` for the design summary and `docs/demo_script.md`
for the exact scenario walked through in the video.
