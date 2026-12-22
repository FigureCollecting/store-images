#!/usr/bin/env bash
# rollback.sh <traces|logs> <old image> <new image>: one data directory, opened by old, new, old, new in turn.
# Every start must read back every batch written so far, by any version; every version also writes a batch, forces a
# merge of all parts and is stopped cleanly. Each server logs no panic and no error.
set -uo pipefail
kind=$1 old=$2 new=$3
vol=$(docker volume create) failures=0 batches=()
cleanup() { [ -z "${cid:-}" ] || docker rm -fv "$cid" >/dev/null 2>&1; docker volume rm "$vol" >/dev/null 2>&1; }
trap cleanup EXIT
check() { local d=$1; shift; if "$@"; then echo "PASS  $d"; else echo "FAIL  $d"; failures=$((failures + 1)); fi; }
case $kind in traces) port=10428 ;; logs) port=9428 ;; esac
url=http://127.0.0.1:$port
write() {  # write <batch>: 20000 records
  if [ "$kind" = logs ]; then
    seq 1 20000 | awk -v b="$1" -v t="$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      '{printf "{\"_time\":\"%s\",\"_msg\":\"m %d %s\",\"batch\":\"%s\",\"n\":\"%d\"}\n", t, $1, b, b, $1}' \
      | gzip -c | curl -fsS -H 'Content-Type: application/stream+json' -H 'Content-Encoding: gzip' --data-binary @- "$url/insert/jsonline?_stream_fields=batch"
  else
    seq 1 20000 | awk -v b="$1" -v t="$(date +%s)" \
      'BEGIN{printf "{\"resourceSpans\":[{\"resource\":{\"attributes\":[{\"key\":\"service.name\",\"value\":{\"stringValue\":\"%s\"}}]},\"scopeSpans\":[{\"scope\":{\"name\":\"s\"},\"spans\":[", b}
       {printf "%s{\"traceId\":\"%s%024x\",\"spanId\":\"%016x\",\"name\":\"op\",\"kind\":1,\"startTimeUnixNano\":\"%d%09d\",\"endTimeUnixNano\":\"%d%09d\"}", (NR>1?",":""), b, int(($1-1)/10)+1, $1, t, $1, t, $1+1000}
       END{printf "]}]}]}"}' \
      | gzip -c | curl -fsS -H 'Content-Type: application/json' -H 'Content-Encoding: gzip' --data-binary @- "$url/insert/opentelemetry/v1/traces"
  fi
}
count() {  # count <batch>: records of that batch the server returns
  if [ "$kind" = logs ]; then
    # a stream filter (the index), then a scan of the message and a plain field (the data)
    curl -fsS "$url/select/logsql/query" --data-urlencode "query={batch=\"$1\"} _msg:$1 n:* | count() n" | jq -r .n
  else
    curl -fsS "$url/select/logsql/query" --data-urlencode "query={\"resource_attr:service.name\"=\"$1\"} | count() n" | jq -r .n
  fi
}
step=0
for img in "$old" "$new" "$old" "$new"; do
  step=$((step + 1)) batch="aaaa000$step"
  cid=$(docker run -d --ulimit core=1 -p "127.0.0.1:$port:$port" -v "$vol:/data" "$img" -storageDataPath=/data -retentionPeriod=30d)
  for _ in $(seq 1 60); do [ "$(curl -fsS "$url/health" 2>/dev/null)" = OK ] && break; sleep 1; done
  echo "--- start $step: $img: $(curl -fsS "$url/metrics" | grep -oE '^vm_app_version\{[^}]*\}')"
  for b in "${batches[@]}"; do check "start $step reads all 20000 of batch $b: $(count "$b")" test "$(count "$b")" = 20000; done
  write "$batch"; check "start $step writes batch $batch" test $? = 0
  curl -fsS -X POST "$url/internal/force_flush" >/dev/null; check "start $step flushes" test $? = 0
  for _ in $(seq 1 30); do [ "$(count "$batch")" = 20000 ] && break; sleep 1; done
  check "start $step reads its own batch $batch: $(count "$batch")" test "$(count "$batch")" = 20000
  if [ "$kind" = traces ]; then
    id=$(printf '%s%024x' "$batch" 7)
    check "start $step: Jaeger returns the 10 spans of trace $id" test "$(curl -fsS "$url/select/jaeger/api/traces/$id" | jq '.data[0].spans|length')" = 10
  fi
  parts() { curl -fsS "$url/metrics" | grep -E '^v[lt]_storage_parts\{type="storage/(small|big|file)' | tr '\n' ' '; }
  before=$(parts)
  curl -fsS -X POST "$url/internal/force_merge" >/dev/null; check "start $step merges all parts" test $? = 0
  sleep 5
  echo "      parts before: $before; after: $(parts)"
  batches+=("$batch")
  for b in "${batches[@]}"; do check "start $step reads batch $b after the merge: $(count "$b")" test "$(count "$b")" = 20000; done
  docker stop -t 60 "$cid" >/dev/null
  check "start $step stops cleanly: exit $(docker inspect -f '{{.State.ExitCode}}' "$cid")" test "$(docker inspect -f '{{.State.ExitCode}}' "$cid")" = 0
  bad=$(docker logs "$cid" 2>&1 | grep -cE $'\t(error|panic|fatal)\t|^panic:')
  check "start $step logs $bad errors" test "$bad" = 0
  [ "$bad" = 0 ] || docker logs "$cid" 2>&1 | grep -E $'\t(error|panic|fatal)\t|^panic:' | head -5
  docker rm -fv "$cid" >/dev/null; cid=
done
echo "ROLLBACK $kind $([ "$failures" = 0 ] && echo PASS || echo "FAIL ($failures)")"
[ "$failures" = 0 ]
