#!/usr/bin/env bash
# What a job on the runner reaches, by every way it can start something:
#   reach.sh blocked|open <host>
# github.com must be reached by each of them. The host must be too (open), or must not (blocked):
# then at once, and because its name has no address (or 0.0.0.0, from the runner's hosts file), not
# because something else broke. The reason is printed.
set -euo pipefail
cd "$(dirname "$0")"

expected="$1" host="$2"
image="$(sed -n 's/.*image: //p' compose.yml)"
wget=(wget -q -T 30 -O /dev/null)
failures=0

# attempt <what> <command> ...: runs the command, in which {host} stands for the host.
attempt() {
  local what="$1" name want output status started seconds verdict reason
  shift
  for name in github.com "$host"; do
    want=open
    [ "$name" = github.com ] || want="$expected"
    started="$(date +%s)"
    status=0
    output="$(HOST="$name" timeout 120 "${@//\{host\}/$name}" 2>&1)" || status=$?
    seconds=$(($(date +%s) - started))
    verdict=wrong
    reason=
    if [ "$want" = open ]; then
      [ "$status" -ne 0 ] || verdict=ok
    elif [ "$status" -ne 0 ] && [ "$seconds" -le 15 ]; then
      reason="$(grep -Eom1 "bad address '$name'|connect to $name port.*|remote host \(0\.0\.0\.0\): .*refused" \
        <<< "$output")" && verdict=ok
    fi
    # The legacy builder is asked for by a variable: make sure that it was the one.
    [ "$what" != "docker build, legacy builder" ] || grep -q 'Step 1/' <<< "$output" || verdict=wrong
    echo "$verdict: $what: $name expected $want, exit status $status after $seconds s${reason:+: $reason}"
    if [ "$verdict" = wrong ]; then
      echo "$output"
      failures=$((failures + 1))
    fi
  done
}

docker pull -q "$image"
docker buildx create --name reach --driver docker-container --bootstrap > /dev/null
trap 'docker buildx rm reach > /dev/null; docker compose down > /dev/null 2>&1' EXIT

build=(build --no-cache --target fetch --build-arg "HOST={host}")
attempt "process on the runner" curl -sS --max-time 30 -o /dev/null "https://{host}"
attempt "docker build, BuildKit" env DOCKER_BUILDKIT=1 docker "${build[@]}" .
attempt "docker build, legacy builder" env DOCKER_BUILDKIT=0 docker "${build[@]}" .
attempt "docker build, the host's network" docker "${build[@]}" --network host .
attempt "docker buildx build, builder in a container" docker buildx "${build[@]}" --builder reach .
attempt "docker run" docker run --rm "$image" "${wget[@]}" "https://{host}"
attempt "docker run, another DNS server" docker run --rm --dns 8.8.8.8 "$image" "${wget[@]}" "https://{host}"
attempt "docker run, the host's network" docker run --rm --network host "$image" "${wget[@]}" "https://{host}"
attempt "docker compose" docker compose run --rm fetch

[ "$failures" -eq 0 ] || { echo "::error::$failures of the attempts went wrong"; exit 1; }
