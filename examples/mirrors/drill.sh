#!/usr/bin/env bash
# What ci-install does when mirrors are slow, in a container of its own on a machine with docker:
#   drill.sh <image> first|all <KiB/s per connection, 0: silent> passes|steady|fails [package...]
# first: the first mirror is slow and the others are as they are; all: there is no other.
# steady: it passes, and no download was given up, because it is not that slow.
# It must pass or fail as expected and, where it fails, say so within the time it was given.
set -euo pipefail
cd "$(dirname "$0")"

image="$1" slowed="$2" rate="$3" expected="$4"
shift 4
[ $# != 0 ] || set -- git python3
seconds=900
[ "$expected" != fails ] || seconds=150

python3 mirror.py "$rate" "$slowed" &
server=$!
trap 'kill "$server"; docker rm --force drill > /dev/null' EXIT

docker run --detach --name drill --env CI_DOWNLOAD_SECONDS="$seconds" --env SLOWED="$slowed" \
  --add-host slow1:host-gateway --add-host slow2:host-gateway \
  --add-host slow3:host-gateway --add-host slow4:host-gateway \
  --volume "$(command -v ci-install):/usr/local/bin/ci-install:ro" "$image" sleep 7200

# The mirrors of the image: slowN is this machine.
docker exec --interactive drill sh -eu <<'IN_THE_CONTAINER'
slow() { echo "http://slow$1:8000/$(echo "$2" | sed 's#://#/#')"; }
if command -v dnf; then
  files="$(grep -rl '^metalink=' /etc/yum.repos.d /etc/distro.repos.d /usr/share/dnf5/repos.d || true)"
  sed -i 's#^metalink=https://mirrors.fedoraproject.org/metalink?#mirrorlist=http://slow1:8000/mirrorlist?#' $files
  grep -H 'slow1:8000' $files
  dnf clean all
elif command -v apt-get; then
  number=0
  for mirror in http://archive.ubuntu.com/ubuntu http://azure.archive.ubuntu.com/ubuntu \
    http://us.archive.ubuntu.com/ubuntu; do
    number=$((number + 1))
    if [ "$number" = 1 ] || [ "$SLOWED" = all ]; then slow "$number" "$mirror"; else echo "$mirror"; fi
  done > /etc/apt/mirrors.txt
  sed -i -E 's#^URIs: .*#URIs: mirror+file:/etc/apt/mirrors.txt#' /etc/apt/sources.list.d/ubuntu.sources
  cat /etc/apt/mirrors.txt
fi
IN_THE_CONTAINER

started="$(date +%s)"
status=0
docker exec drill ci-install "$@" 2>&1 | tee drill.log || status=$?
took=$(($(date +%s) - started))
echo "DRILL $image, $slowed at $rate KiB/s: exit status $status after $took s"

named="$(sed -n '/Downloads given up, by mirror:/,$p' drill.log)"
if [ "$expected" = fails ]; then
  [ "$status" != 0 ]
  [ "$took" -le $((seconds + 30)) ]
  grep -q 'ci-install: the packages could not be downloaded in' drill.log
  grep -q slow1 <<< "$named"
else
  [ "$status" = 0 ]
  docker exec drill "$1" --version
  if [ "$expected" = steady ]; then
    if grep 'ci-install: stopped' drill.log; then exit 1; fi
  elif [ "$slowed" = first ]; then
    grep -q slow1 <<< "$named"
  else
    grep -q 'no mirror is fast enough, so a slow one will do' drill.log
  fi
fi
