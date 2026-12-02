#!/usr/bin/env bash
# End-to-end scenario for the Deliverable #3 video.
set -e
STAFF="${1:?pass STAFF_TOKEN as first arg}"
OWNER="${2:?pass OWNER_TOKEN as second arg}"
BASE=http://localhost:8005/api/v1
JQ="${JQ:-jq}"

banner() { printf "\n\e[1;34m=== %s ===\e[0m\n" "$1"; }

banner "1. Platform health"
curl -s $BASE/health | $JQ

banner "2. Owner lists own houses (tenant filter)"
curl -s -H "Authorization: Bearer $OWNER" $BASE/houses | $JQ

banner "3. Cross-tenant write is REFUSED (403)"
curl -s -o /dev/null -w "HTTP %{http_code}\n" \
  -H "Authorization: Bearer $OWNER" -H "Content-Type: application/json" \
  -d '{"event_id":"ev-forbidden","house_id":"H-9999",
       "event_type":"glass_break","severity":"emergency","confidence":0.9}' \
  $BASE/alert-events/apply

banner "4. Staff applies glass_break event — NEW alert"
curl -s -H "Authorization: Bearer $STAFF" -H "Content-Type: application/json" \
  -d '{"event_id":"ev-001","house_id":"H-1042","device_id":"D-2210",
       "event_type":"glass_break","severity":"emergency","confidence":0.91}' \
  $BASE/alert-events/apply | $JQ

banner "5. Same event replayed — IDEMPOTENT (duplicate:true)"
curl -s -H "Authorization: Bearer $STAFF" -H "Content-Type: application/json" \
  -d '{"event_id":"ev-001","house_id":"H-1042","device_id":"D-2210",
       "event_type":"glass_break","severity":"emergency","confidence":0.91}' \
  $BASE/alert-events/apply | $JQ

banner "6. Fresh event in merge window — MERGED (count:2)"
curl -s -H "Authorization: Bearer $STAFF" -H "Content-Type: application/json" \
  -d '{"event_id":"ev-002","house_id":"H-1042","device_id":"D-2210",
       "event_type":"glass_break","severity":"emergency","confidence":0.88}' \
  $BASE/alert-events/apply | $JQ

banner "7. MongoDB event insert-once"
curl -s -H "Authorization: Bearer $STAFF" -H "Content-Type: application/json" \
  -d '{"event_id":"ev-001","house_id":"H-1042","device_id":"D-2210",
       "label":"glass_break","confidence":0.91}' $BASE/events | $JQ

banner "8. Staff — database health"
curl -s -H "Authorization: Bearer $STAFF" $BASE/db/health | $JQ

banner "9. Staff — start Postgres backup"
JOB=$(curl -s -H "Authorization: Bearer $STAFF" \
  -H "Content-Type: application/json" \
  -d '{"target":"postgres"}' $BASE/db/backups | $JQ -r .job_id)
echo "Job: $JOB"
sleep 4
curl -s -H "Authorization: Bearer $STAFF" $BASE/db/backups | $JQ

banner "10. Audit trail of every write above"
curl -s -H "Authorization: Bearer $STAFF" "$BASE/audit-logs?size=10" | $JQ
