#!/bin/bash
# Make tests/data/<name>/binlog.* and relay.* from a throwaway source and replica. Needs a free port and the next one.
# Usage: make_binlog_samples.sh <name> <path to mysqld or mariadbd> <basedir> <path to a mysql client> <port> [more server options]
# Set KEEP to a folder to keep all of the logs in it. Run it as an ordinary user.
set -eu
name=$1 server=$2 base=$3 client=$4 port=$5
shift 5
here=$(cd "$(dirname "$0")/.." && pwd)
run=$(mktemp -d)
out="$here/tests/data/$name"
pids=()
stop() { [ ${#pids[@]} = 0 ] || { kill "${pids[@]}" 2>/dev/null || true; wait "${pids[@]}" 2>/dev/null || true; }; pids=(); }
trap 'stop; rm -rf "$run"' EXIT
mkdir -p "$out" "$run/source" "$run/replica"
export TMPDIR=$run

version=$("$server" --no-defaults --version)
options=(--no-defaults "--basedir=$base" --bind-address=127.0.0.1 --innodb-buffer-pool-size=64M --secure-file-priv= "$@")
logs=(--binlog-format=ROW --relay-log-purge=0)
hide="set session binlog_rows_query_log_events=OFF;" show="set session binlog_rows_query_log_events=ON;"
case $version in
  *MariaDB*) logs+=(--binlog-annotate-row-events=ON --binlog-checksum=CRC32)
    hide="set session binlog_annotate_row_events=OFF;" show="set session binlog_annotate_row_events=ON;" ;;
  *" 5.6."*) logs+=(--binlog-rows-query-log-events=ON) ;;
  *" 5.7."*) logs+=(--binlog-rows-query-log-events=ON --gtid-mode=ON --enforce-gtid-consistency --log-slave-updates) ;;
  *) logs+=(--binlog-rows-query-log-events=ON --gtid-mode=ON --enforce-gtid-consistency) ;;
esac
number=0
for role in source replica; do
  number=$((number + 1))
  place=("--datadir=$run/$role" "--log-error=$run/$role.err")
  case $version in
    *MariaDB* | *" 5.6."*)
      tables=$(dirname "$(find "$base/share" -name mysql_system_tables.sql)")
      { printf 'create database mysql;\nuse mysql;\n'; cat "$tables/mysql_system_tables.sql" "$tables/mysql_system_tables_data.sql"; } |
        "$server" "${options[@]}" "${place[@]}" --bootstrap 2>/dev/null ;;
    *) "$server" "${options[@]}" "${place[@]}" --initialize-insecure ;;
  esac
  "$server" "${options[@]}" "${logs[@]}" "${place[@]}" "--socket=$run/$role.sock" "--port=$((port + number - 1))" \
    "--server-id=$number" "--log-bin=$run/$role/bin" "--relay-log=$run/$role/relay" "--pid-file=$run/$role.pid" 2>/dev/null &
  pids+=($!)
done
on() { local role=$1; shift; "$client" --no-defaults --default-character-set=utf8mb4 -uroot -S "$run/$role.sock" "$@"; }
for role in source replica; do
  for _ in $(seq 120); do on $role -e 'select 1' >/dev/null 2>&1 && continue 2; sleep 0.25; done
  tail -n 5 "$run/$role.err" >&2
  exit 1
done

printf '40\tfrom a file\n' >"$run/load.txt"
chmod a+r "$run/load.txt"
on source -e "delete from mysql.user where user = ''; flush privileges" 2>/dev/null || true
on source -e "create user 'repl'@'%' identified by 'r'; grant replication slave on *.* to 'repl'@'%'"
fill() { sed "s#LOADFILE#$run/load.txt#; s/^-- HIDE/$hide/; s/^-- SHOW/$show/" "$here/tools/$1" | on source >/dev/null; }
fill binlog.sql
key= change="change master to master" start="start slave"
case $version in
  *MariaDB*) fill binlog-mariadb.sql ;;
  *" 5."*) ;;
  *" 8.0."*) fill binlog-mysql8.sql; key=", get_master_public_key=1" ;;
  *) fill binlog-mysql8.sql
    on source -e "set gtid_next='AUTOMATIC:tagged'; insert into d.st values (50, 'tag'); flush logs"
    key=", get_source_public_key=1" change="change replication source to source" start="start replica" ;;
esac
case $version in *" 9."*)
  on source -e "create table d.ve (id int primary key, v vector(3)); insert into d.ve values (1, string_to_vector('[1,2.5,-3]')); flush logs" ;;
esac
w=${change##* }
on replica -e "${change}_host='127.0.0.1', ${w}_port=$port, ${w}_user='repl', ${w}_password='r', ${w}_log_file='bin.000001', ${w}_log_pos=4$key; $start"
wanted=$(on source -Ne 'select count(*) from d.st')
for _ in $(seq 80); do [ "$(on replica -Ne 'select count(*) from d.st' 2>/dev/null)" = "$wanted" ] && break; sleep 0.25; done
[ "$(on replica -Ne 'select count(*) from d.st')" = "$wanted" ] || { echo "the replica didn't catch up" >&2; exit 1; }
stop
rm -f "$out"/binlog.0* "$out"/relay.0*
number=0
for file in "$run"/source/bin.0*; do number=$((number + 1)); cp "$file" "$out/binlog.00000$number"; done
number=0
for file in "$run"/replica/relay.0*; do number=$((number + 1)); [ "$number" -gt 6 ] || cp "$file" "$out/relay.00000$number"; done
[ -z "${KEEP:-}" ] || { mkdir -p "$KEEP"; cp "$out"/binlog.0* "$out"/relay.0* "$KEEP"; }
echo "wrote $out"
