# Deliverable #3 — demo script

The exact scenario walked through in `demo.mp4`. Every step below is a step
in `scripts/demo.sh`, so the recording is just the script plus narration.

## Before recording

```bash
docker compose down -v          # clean slate
docker compose up -d --build
sleep 10                        # Postgres runs migrations on first boot
python scripts/seed.py          # prints STAFF_TOKEN and OWNER_TOKEN
export STAFF_TOKEN="..."        # paste from the seed output
export OWNER_TOKEN="..."
./scripts/demo.sh "$STAFF_TOKEN" "$OWNER_TOKEN"   # silent dry run
```

Then start the recorder and run it again, narrating. See
`scripts/record_notes.md` for capture settings.

## The scenario

| # | Step | What to say | What the reviewer should see |
|---|------|-------------|------------------------------|
| 1 | Platform health | "F4 owns all three data stores; here they are." | `status: ok`, Postgres / Mongo / Redis all `up` |
| 2 | Owner lists houses | "The token carries the house list. Maria only ever sees her own house." | Exactly one house, `H-1042` |
| 3 | Cross-tenant write | "Maria aims an event at a house that isn't hers." | `HTTP 403` |
| 4 | Staff applies `glass_break` | "This is P24, the call F3 makes." | `duplicate: false`, `merged: false`, a new `alert_id` |
| 5 | Replay the same `event_id` | "F3 retries after a timeout. The receipt table is a unique index, so the retry returns the first answer instead of a second alert." | `duplicate: true`, **same** `alert_id` |
| 6 | New event, merge window | "A different event, same house and type, inside ten minutes — merged, not duplicated." | `merged: true`, same `alert_id`, `count` now 2 |
| 7 | MongoDB insert-once | "The raw sensor event goes to the event store, also insert-once." | first `stored: true`, second `duplicate: true` |
| 8 | Database health | "F4.9 — staff-only operational view." | connection count, DB size, collection stats |
| 9 | Backup job | "F4.6 — `pg_dump` runs in the background, job state in Redis." | job id, then `status: done` with a byte size |
| 10 | Audit trail | "F4.8 — every write above is on the record." | the applies and the house reads, newest first |

## Tenant isolation — the part worth showing slowly

Step 3 is refused at the service layer (`Ctx.allows`), but that is only the
first of three gates. Worth saying on camera:

1. **Token** — role and house list, signed.
2. **Query filter** — the router restricts non-staff callers to their own
   house ids.
3. **Postgres RLS** — the policies in `001_init.sql`, enforced because the
   service connects as `safenest_app`, which is neither a superuser nor the
   owner of the tables. A write aimed at another tenant fails in the
   database even if both layers above were removed.

To show gate 3 on its own, bypass the API:

```bash
docker compose exec postgres psql -U safenest_app -d safenest -c \
  "BEGIN; SELECT set_config('app.role','owner',true);
   SELECT set_config('app.house_ids','H-9999',true);
   SELECT house_id FROM houses; COMMIT;"
```

Zero rows — the owner of `H-9999` cannot read `H-1042` even with a direct
database connection.

## Teardown

```bash
docker compose down -v
```
