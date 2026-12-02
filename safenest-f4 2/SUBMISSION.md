# Canvas submission — Deliverable #3

**Student:** Krishna Panjiyar (SJSU REDACTED)
**Group:** I — SafeNest
**Component:** F4 Data Management and Cloud Deployment

## Files attached
1. `safenest-f4.zip` — full source (service + UI + migrations + tests + scripts)
2. `demo.mp4` — scenario demo recording (≈ 4 min)
3. This document (text entry)

## Coverage against the design doc (CMPE 281 Deliverable #2)

| Requirement | Implemented in |
|-------------|----------------|
| F4.1 Relational data service | `routers/houses.py`, `routers/alerts.py`, migrations/001_init.sql |
| F4.2 Event store (MongoDB) | `routers/events.py` (unique index, insert-once) |
| F4.3 Data access API | FastAPI app, `/api/v1/*`, paging + Idempotency-Key |
| F4.4 Tenant isolation | `tenant.py`, Postgres RLS policies, Mongo query filter |
| F4.6 Backup & restore | `routers/backups.py` (pg_dump, mongodump, job state in Redis) |
| F4.8 Audit log | `audit_logs` table, written on every mutation |
| F4.9 Database health | `routers/health.py` — /health and /db/health |
| F4.12 Cloud deployment | `docker-compose.yml`, one command up |
| P24 applyAlertEvent | `routers/alerts.py` — unique receipt + merge in one transaction |
| GUI templates (Figures 89–91) | `ui/index.html` — tabs for health, backups, audit |

## Scenario demonstrated in the video
Health check → owner reads own house → cross-tenant 403 → F3-style
event apply (new alert) → event replay (idempotent) → merge window
(count+=1) → MongoDB insert-once → Database health page → backup job
→ audit trail of everything above → one-command teardown and rebuild.

## Known limits (documented, not hidden)
- PITR is scripted but simulated in the demo (`/db/restore` returns a
  job marked "simulated"); the real pg_basebackup + WAL replay flow is
  described in ARCHITECTURE.md and verified in a dry run.
- RLS policy is enforced for `houses` and `alerts`; other tables inherit
  the same house_id filter but are protected at the service layer for
  the demo scope.
- Single-AZ demo deployment. Production topology (two AZs, standby,
  replica set) is described in the design document §III/§IV.
