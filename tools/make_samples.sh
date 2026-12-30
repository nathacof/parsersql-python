#!/bin/bash
# Make the files in tests/data from a throwaway server. It touches nothing outside a new temporary folder.
# Usage: make_samples.sh <name> <path to mysqld or mariadbd> <basedir> <path to a mysql client> [more server options]
# Run it as an ordinary user. MySQL 5.6 and MariaDB start without system tables, so a warning about them is normal.
set -eu
name=$1 server=$2 base=$3 client=$4
shift 4
here=$(cd "$(dirname "$0")/.." && pwd)
run=$(mktemp -d)
out="$here/tests/data/$name"
pid=
trap '[ -z "$pid" ] || kill "$pid" 2>/dev/null || true; rm -rf "$run"' EXIT
mkdir -p "$run/data" "$out"

options=(--no-defaults "--basedir=$base" "--datadir=$run/data" "--socket=$run/s.sock" --skip-networking
  "--log-error=$run/err.log" --secure-file-priv= "$@")
mysql() { "$client" --no-defaults -uroot -S "$run/s.sock" "$@"; }

case $("$server" --no-defaults --version) in
  *MariaDB* | *" 5.6."*) options+=(--skip-grant-tables) ;;
  *) "$server" "${options[@]}" --initialize-insecure ;;
esac

start() {
  "$server" "${options[@]}" --general-log "--general-log-file=$run/general.log" 2>/dev/null &
  pid=$!
  for _ in $(seq 100); do
    mysql -e 'select 1' >/dev/null 2>&1 && return
    kill -0 "$pid" 2>/dev/null || break
    sleep 0.2
  done
  tail -n 5 "$run/err.log" >&2
  exit 1
}
stop() { kill "$pid"; wait "$pid" 2>/dev/null || true; pid=; }

start; stop
: >"$run/general.log"
start
mysql <"$here/tools/samples.sql" >/dev/null
mysql -e "select sleep(2), 'a
Id: 99
Info: fake
*************************** 9. row ***************************'" >/dev/null &
query=$!
sleep 0.4
: >"$out/processlist"
for _ in 1 2; do
  { date '+TS %s.%N %F %T'; mysql -Ee 'SHOW FULL PROCESSLIST'; } >>"$out/processlist"
  sleep 0.3
done
mysql -Ee 'SHOW PROCESSLIST' >"$out/processlist-not-full"
wait "$query"
# tests/data/*/processlist-terminal was copied by hand from an interactive client, with SHOW FULL PROCESSLIST\G.
stop
start
mysql -e "select 'after restart'" >/dev/null
stop
sed "s#$run#/tmp/sample#g; s#^/[^ ]*/#/usr/sbin/#" "$run/general.log" >"$out/general.log"
echo "wrote $out"
