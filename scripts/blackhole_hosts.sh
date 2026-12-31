#!/bin/sh
# Point hosts at an address nothing answers on, to show that a job works without them:
#   blackhole_hosts.sh <event> "<host> ..." [hosts file]
# A shell script, because it runs before a container has Python or bash. A hosts file knows no
# wildcards: every host is listed by its full name.
set -euf

fail() {
  echo "::error::blackhole-hosts: $1"
  exit 1
}

case "$1" in
  workflow_dispatch | schedule) ;;
  *) fail "only for manual and scheduled runs, not for '$1': a required run must not depend on it" ;;
esac

lines=
names=
for host in $2; do
  case "$host" in
    *[!A-Za-z0-9.-]* | .* | -* | *. | *..*) fail "'$host' is not a host name" ;;
    *.*) ;;
    *) fail "'$host' has no dot; the runner needs its own name and localhost" ;;
  esac
  names="$names $host"
  # Both families: an IPv6 lookup must not go on to the DNS server.
  lines="${lines}0.0.0.0 $host
:: $host
"
done
[ -n "$names" ] || fail "there is no host"

file="${3:-/etc/hosts}"
if [ -w "$file" ]; then
  printf '%s' "$lines" >> "$file"
else
  printf '%s' "$lines" | sudo tee -a "$file" > /dev/null
fi
echo "Not reachable in this job:$names"
