# F4 Architecture — summary

## Layering
```
             ┌─────────────────────────────────────────────┐
  HTTP ──▶   │ FastAPI routers (houses/alerts/events/...)  │
             ├─────────────────────────────────────────────┤
             │ TenantContext  (JWT → role + house_ids)     │
             ├─────────────────────────────────────────────┤
             │ Repositories (asyncpg, PyMongo, Redis, S3)  │
             ├─────────────────────────────────────────────┤
             │ Postgres 15   Mongo 7   Redis 7   MinIO/S3  │
             └─────────────────────────────────────────────┘
```

Routers only check auth and parse input. Repositories are the only
code that opens a database connection. The tenant context travels
through every call; no query runs without it.

## Tenant isolation — defense in depth
1. **Token** carries `role` and `houses:[...]`.
2. **Service guard** (`Ctx.allows`) rejects requests that name a
   disallowed house before any DB call.
3. **Query filter**: listing endpoints restrict non-staff callers to
   their own house ids in the SQL itself, so the guarantee is visible
   in the code and not only in database configuration.
4. **Postgres RLS**: `SET LOCAL app.house_ids = '...'` on every
   transaction; RLS policy matches `house_id = ANY(...)`. Staff role
   bypasses via `app.role = 'staff'`. The service connects as
   `safenest_app`, a role that is **neither a superuser nor the owner**
   of the tables — Postgres exempts both from RLS, so connecting as the
   migration role `safenest` would make every policy a no-op. Migrations
   and `pg_dump` still use `safenest`, which is correct: a backup must
   read every tenant's rows.
5. **Mongo filter**: data layer adds `house_id: {$in: ctx.houses}`
   to every query for non-staff callers.
6. **Idempotency**: `alert_event_receipts(event_id UNIQUE)` enforces
   at the database, not just the cache.

## The P24 contract (why F3 depends on this)
`POST /alert-events/apply` is atomic:
- insert unique `event_id` receipt
- either INSERT a new alert OR UPDATE an open same-type alert
  (merge window = 10 minutes)
- write audit log entry
All in one Postgres transaction. A duplicate `event_id` returns the
first result; this is the mergeOnce guarantee cited in Algorithm 12
of the design doc.

Two races are handled explicitly, because F3 retries on timeout and may
have more than one retry in flight:
- The receipt insert uses `ON CONFLICT (event_id) DO NOTHING` and
  re-reads the winning row, so a concurrent replay returns the first
  result rather than failing on the unique index.
- The transaction takes `pg_advisory_xact_lock` on the merge key
  (`house_id:event_type`) before doing anything else, and the
  merge-candidate `SELECT` takes `FOR UPDATE`. The row lock alone is not
  enough: when no open alert exists yet there is no row to lock, so a
  burst of events for one house all see "no candidate" and each insert
  their own alert. Measured: a burst of 8 produced 6 separate alerts
  without the advisory lock, 1 with it. The lock is released at COMMIT
  and is scoped to the key, so different houses never contend.

## Deployment
One `docker-compose.yml` brings up the full stack. Every service is
a Docker image with a `/health` endpoint. The compose file is the
local analog of the AWS layout in Figure 86: ALB → service tier →
data tier. For class demo we omit multi-AZ and use MinIO instead of
S3; the service code uses the boto3 S3 interface so swapping to real
S3 is a credentials change.

## Scope note
- Notifications (P25) are modeled in the schema (`notifications` fields)
  but the delivery flow lives in F3; F4 only persists attempts.
- Report job runner (P14) is sketched — the demo focuses on the
  endpoints that F1/F3 actually depend on for Deliverable #3.
