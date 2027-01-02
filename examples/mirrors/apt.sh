#!/usr/bin/env bash
# What ci-install does with an index that does not arrive, and with failures that are not the fault of a
# mirror: with the apt of an Ubuntu image, in containers on a machine with docker. Needs port 80.
#   apt.sh <image>
# security.ubuntu.com is this machine, which never sends the indexes of the security updates (mirror.py).
set -euo pipefail
cd "$(dirname "$0")"

image="$1"
sudo python3 mirror.py withhold security.ubuntu.com &
trap 'sudo pkill -f "mirror.py withhold"; docker rm --force apt > /dev/null' EXIT

# A new container of the image; the arguments are for docker run.
container() {
  docker rm --force apt > /dev/null 2>&1 || true
  docker run --detach --name apt "$@" \
    --volume "$(command -v ci-install):/usr/local/bin/ci-install:ro" "$image" sleep 7200 > /dev/null
}
inside() { docker exec apt sh -euc "$1"; }
sources() { inside 'find /etc/apt -type f -exec sha256sum {} + | sort'; }
# install <environment> <package>...: its exit status and seconds are in $status and $took.
install() {
  local setting="$1" started
  shift
  started="$(date +%s)"
  status=0
  docker exec --env "$setting" apt ci-install "$@" > apt.log 2>&1 || status=$?
  took=$(($(date +%s) - started))
  grep -vE '^(Get:|\(Reading)' apt.log
  echo "APT $image, $setting ci-install $*: exit status $status after $took s"
}

echo "== apt-get alone, to compare"
container --add-host security.ubuntu.com:host-gateway
inside 'apt-config dump | grep -iE "^Acquire::(Retries|https?::Timeout|http::ConnectionAttemptDelayMsec)" || echo "apt names no retries or timeout"'
started="$(date +%s)"
# shellcheck disable=SC2016  # for the shell inside
inside 'status=0; timeout 400 apt-get update -qq || status=$?
  echo "ALONE: apt-get update, exit status $status"; ls /var/lib/apt/lists | grep -e -security || echo "ALONE: no security index"'
echo "ALONE: $(($(date +%s) - started)) s"

echo "== An index that one mirror withholds comes from another one"
for setting in CI_MISSING_INDEX=accept CI_MISSING_INDEX=fail; do
  container --add-host security.ubuntu.com:host-gateway
  before="$(sources)"
  install "$setting" git python3
  [ "$status" = 0 ]
  if grep '::warning::' apt.log; then exit 1; fi
  grep 'not every index arrived' apt.log
  [ "$(sources)" = "$before" ]
  # Under the name the system's own sources give it, so that the later steps of a job have it too.
  inside 'ls /var/lib/apt/lists; ls /var/lib/apt/lists/security.ubuntu.com_ubuntu_dists_*-security_main_binary-*_Packages*
    apt-cache policy | grep -A1 "security.ubuntu.com.*-security/main"
    apt-get install -y --no-install-recommends cowsay > /dev/null; test -x /usr/games/cowsay'
done

echo "== An index no mirror has"
for setting in CI_MISSING_INDEX=accept CI_MISSING_INDEX=fail; do
  container
  inside 'echo "deb [trusted=yes] http://archive.example.invalid/ubuntu stable main" > /etc/apt/sources.list.d/lost.list'
  install "$setting" git
  if [ "$setting" = CI_MISSING_INDEX=accept ]; then
    [ "$status" = 0 ]
    grep '^::warning::.*archive\.example\.invalid' apt.log
    inside 'git --version'
  else
    [ "$status" != 0 ]
  fi
done

echo "== Not the fault of a mirror"
container
install CI_MISSING_INDEX=accept python3
before="$(sources)"
install CI_MISSING_INDEX=accept postfix exim4-daemon-light
[ "$status" = 100 ] && [ "$took" -lt 20 ]
docker exec --detach apt python3 -c 'import fcntl, time
lock = open("/var/lib/dpkg/lock-frontend", "w"); fcntl.lockf(lock, fcntl.LOCK_EX); time.sleep(600)'
sleep 2
install CI_MISSING_INDEX=accept cowsay
[ "$status" = 100 ] && [ "$took" -lt 20 ]
grep 'Could not get lock' apt.log
[ "$(sources)" = "$before" ]
inside 'test ! -e /run/ci-install/moved'
