#!/bin/bash
# prod-peek: write statements refused before Postgres, reads passed to a fake docker with the read-only options; units
# outside the list refused. No network, no database.
# Usage: bash routines/tests/test-prod-peek.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
T=$(mktemp -d); trap 'rm -r -- "$T"' EXIT
fails=0; ok() { echo "ok   $1"; }; bad() { echo "FAIL $1"; fails=$((fails+1)); }
printf '%s\n' '#!/bin/bash' 'echo "ARGS $*"; echo "SQL $(cat)"' >"$T/docker"; chmod +x "$T/docker"
P() { PROD_PEEK_DOCKER="$T/docker" bash "$HERE/../bin/prod-peek" "$@" 2>&1; }
for q in "delete from users" "update t set a=1" "drop table t" "select 1; delete from t" "insert into t values (1)" \
         "with d as (delete from t returning *) select * from d" "explain analyze select 1" "set role postgres" \
         "create table x(a int)" "select pg_sleep(1); select 2" "vacuum" "copy t to '/tmp/x'" \
         "select pg_terminate_backend(123)" "select set_config('a','b',false)" "select pg_read_file('/etc/passwd')" "select lo_import('/x')"; do
  out=$(P sql "$q"); rc=$?
  [ $rc = 2 ] && [[ "$out" == *refused* ]] && [[ "$out" != *ARGS* ]] && ok "refused: $q" || bad "not refused: $q -> $out"
done
for q in "select count(*) from users" "SELECT created_at, updated_at FROM t OFFSET 5;" "with a as (select 1) select * from a" \
         "explain select 1" "show default_transaction_read_only" "table t"; do
  out=$(P sql "$q"); rc=$?
  [ $rc = 0 ] && [[ "$out" == *"default_transaction_read_only=on"* ]] && [[ "$out" == *"statement_timeout"* ]] && [[ "$out" == *"SQL ${q%;};"* ]] \
    && ok "allowed read-only: $q" || bad "select not passed: $q -> $out"
done
out=$(P sql --db oplify "select 1"); [[ "$out" == *"oplify-messaging-api-postgres-1"* ]] && ok "--db picks the container" || bad "--db: $out"
out=$(P sql --db nope "select 1"); [ $? = 2 ] && ok "unknown db refused" || bad "unknown db: $out"
out=$(P logs sshd 1h); [ $? = 2 ] && [[ "$out" == *"not in the allowed list"* ]] && ok "unit outside the list refused" || bad "unit: $out"
out=$(P logs founderos "1h; rm -rf /"); [ $? = 2 ] && ok "bad since refused" || bad "since: $out"
[ $fails = 0 ] || exit 1
