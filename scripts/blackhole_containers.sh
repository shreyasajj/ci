#!/bin/sh
# Make the runner's hosts file count for every image build and container of the job too:
#   blackhole_containers.sh "<host> ..." [root directory]
#
# A build or container has a hosts file of its own and asks a DNS server. So every DNS query that
# leaves a container or the runner is sent to the runner's systemd-resolved, whatever server it was
# meant for. That one answers from /etc/hosts, where blackhole_hosts.sh wrote the hosts, that they
# have no address: the caller fails at once. Docker is neither configured nor restarted, so containers
# that run already are covered as well. Nothing is reported as cut off before it was tried out.
set -euf

# shellcheck disable=SC2086 # split on purpose: one line
set -- "${2:-}" $1
root="$1"
shift
hosts="$*"

fail() {
  echo "::error::blackhole-hosts: $1"
  trap - EXIT
  exit 1
}

if [ -e "$root/.dockerenv" ]; then
  echo "Not covered: containers that this job's own container starts through the runner's Docker"
  exit 0
fi
if [ "$(uname -s)" != Linux ]; then
  echo "Not covered: image builds and containers, on a runner that is not Linux"
  exit 0
fi

trap '[ $? -eq 0 ] || echo "::error::blackhole-hosts: cannot cut off image builds and containers"' EXIT
sudo=sudo
[ "$(id -u)" -ne 0 ] || sudo=

# Addresses reserved for documentation (RFC 5737), which no network uses.
resolver=192.0.2.53
nobody=203.0.113.53

$sudo ip address add "$resolver/32" dev lo
$sudo mkdir -p "$root/run/systemd/resolved.conf.d"
printf '[Resolve]\nReadEtcHosts=yes\nDNSStubListenerExtra=%s\n' "$resolver" \
  | $sudo tee "$root/run/systemd/resolved.conf.d/blackhole-hosts.conf" > /dev/null
$sudo systemctl restart systemd-resolved

# PREROUTING sees containers, OUTPUT the runner and containers on its network. systemd-resolved's own
# queries must get out.
for protocol in udp tcp; do
  $sudo iptables -w -t nat -I PREROUTING -p "$protocol" --dport 53 -j DNAT --to-destination "$resolver"
  $sudo iptables -w -t nat -I OUTPUT ! -d 127.0.0.0/8 -p "$protocol" --dport 53 \
    -m owner ! --uid-owner systemd-resolve -j DNAT --to-destination "$resolver"
done

# A network namespace is what a container is to these rules.
$sudo ip netns add blackhole
$sudo ip link add blackhole0 type veth peer name eth0 netns blackhole
$sudo ip address add 198.51.100.1/30 dev blackhole0
$sudo ip link set blackhole0 up
$sudo ip -n blackhole address add 198.51.100.2/30 dev eth0
$sudo ip -n blackhole link set eth0 up
$sudo ip -n blackhole route add default via 198.51.100.1

# Ask an address that has no DNS server: an answer can only come from systemd-resolved.
for where in "a container" "the runner"; do
  inside=
  [ "$where" = "the runner" ] || inside="$sudo ip netns exec blackhole"
  for protocol in +notcp +tcp; do
    ask="$inside dig +short +tries=5 +time=2 $protocol @$nobody"
    answer="$($ask localhost A)" || true
    [ "$answer" = 127.0.0.1 ] || fail "DNS queries of $where are not intercepted ($protocol): $answer"
    for host in $hosts; do
      for type in A AAAA; do
        answer="$($ask "$host" "$type")" || fail "no answer about $host for $where: $answer"
        [ -z "$answer" ] || fail "$where still gets an address of $host: $answer"
      done
    done
  done
done
$sudo ip netns delete blackhole

echo "Not reachable from docker build (BuildKit, legacy builder, buildx): $hosts"
echo "Not reachable from containers (docker run, docker compose, services): $hosts"
