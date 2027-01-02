#!/bin/sh
# Install packages without waiting for a slow mirror, in a container or on the runner:
#
#   ci-install PACKAGE...        install them, or fail and name the mirrors that were given up
#   ci_install.sh --place DIR    put this file in DIR/bin as ci-install, and say there when the job ends
#
# To install, it needs root or sudo, which it calls itself. It uses the package manager the system has.
# What does not arrive is tried again at another mirror, four times in all; after two, no mirror is
# fast enough, so the last two attempts take what there is. What is complete stays for the next attempt.
# What is not the fault of a mirror does not change the mirror: a package that does not exist and, with
# apt, packages that conflict fail at once. A failure has the status of the package manager.
#
# Nothing it sets stays behind: the sources and the settings of the system are afterwards as they were.
# The next call goes on with the mirror the last one ended with.
#
#            a slow mirror                  a silent one              the next mirror
#   dnf      minrate                        timeout                   at once, of Fedora's list
#   zypper   download.min_download_speed    the same                  at the next attempt
#   apt      no setting                     Acquire::http::Timeout    at once, but for each file anew
#   apk      no setting                     timeout                   at the next attempt
#   pacman   no setting, 1 byte/s is fixed  fixed, 10 seconds         at once, of the list below
#   xbps     no setting                     only CONNECTION_TIMEOUT   at the next attempt
#
# Where there is no setting, the first two attempts are stopped after `attempt_seconds`, unless more than
# 200 KiB a second arrive then. dnf itself stays with a mirror as long as it sends 1000 bytes a second.
# The README says where each setting is documented. dnf is dnf5: dnf 4 does not read the file, so there
# only the time limits work.
#
# The time limits are only the last resort. They let everything through that would still end within the
# job, and end before the job does, which would hide the message. Of what is left of the job, they keep
# free: 5 minutes, or a quarter if that is less, of downloads; 2 minutes, or a tenth, of installations.
# Where nobody said how long the job is, each call has 25 minutes for its downloads and 3 more.
#
# The installation is a command of its own, so that the first limit never stops it half way.
#
# The environment may set:
#   CI_JOB_MINUTES       the job's timeout-minutes
#   CI_JOB_START         when the job began, in seconds since 1970; else it begins now
#   CI_JOB_END           when it ends, likewise, instead of both
#   CI_DOWNLOAD_SECONDS  the time for the downloads of this call, if less is left
#   CI_INSTALL_SECONDS   the time for its installation, likewise
#   CI_ATTEMPT_SECONDS   each of the first two attempts, where a slow mirror has no setting (120)
#   CI_MISSING_INDEX     "accept": after two attempts, an index apt cannot load is only a warning
set -eu

root=${CI_INSTALL_ROOT:-}  # for the tests of this file

# number TEXT DIGITS: the whole number in it, without leading zeros; nothing if it is none, 0 or longer.
number() {
    value=${1%%.*}
    case $value in *[!0-9]*) return 0 ;; esac
    while [ "$value" != "${value#0}" ]; do value=${value#0}; done
    [ "${#value}" -gt "$2" ] || echo "$value"
}

start=$(date +%s)
attempt_seconds=$(number "${CI_ATTEMPT_SECONDS:-}" 5)
: "${attempt_seconds:=120}"
pause=${CI_PAUSE_SECONDS:-20}

job_end=$(number "${CI_JOB_END:-}" 11)
minutes=$(number "${CI_JOB_MINUTES:-}" 5)
if [ -z "$job_end" ] && [ -n "$minutes" ]; then
    began=$(number "${CI_JOB_START:-}" 11)
    [ "${began:-0}" -le "$start" ] && [ "$((${began:-0} + minutes * 60))" -gt "$start" ] || began=$start
    job_end=$((began + minutes * 60))
elif [ -z "${CI_JOB_END+told}" ] && [ -r "${0%/*}/../job-end" ]; then
    job_end=$(number "$(cat "${0%/*}/../job-end")" 11)
fi

if [ "${1:-}" = --place ]; then
    mkdir -p "$2/bin"
    cp "$0" "$2/bin/ci-install"
    chmod 755 "$2/bin/ci-install"
    [ -z "$job_end" ] || echo "$job_end" >"$2/job-end"
    exit 0
fi
[ $# != 0 ] || {
    echo "usage: ci-install PACKAGE..." >&2
    exit 2
}

if [ "$(id -u)" != 0 ] && [ -z "$root" ]; then
    command -v sudo >/dev/null || {
        echo "ci-install: cannot install $*: needs root or sudo, and this job has neither" >&2
        exit 1
    }
    # Root gets the text, not the name of a file that could be another one by then. What root keeps for
    # the next call is in a directory of its own, and of the job's files it only takes a number.
    exec sudo -n env CI_JOB_END="$job_end" CI_DOWNLOAD_SECONDS="${CI_DOWNLOAD_SECONDS:-}" \
        CI_INSTALL_SECONDS="${CI_INSTALL_SECONDS:-}" CI_ATTEMPT_SECONDS="${CI_ATTEMPT_SECONDS:-}" \
        CI_MISSING_INDEX="${CI_MISSING_INDEX:-}" sh -c "$(cat "$0")" ci-install "$@"
fi

# less A B: the smaller one.
less() { if [ "$1" -lt "$2" ]; then echo "$1"; else echo "$2"; fi; }

# A job that still runs after its end has a longer limit than was said.
left=$((${job_end:-0} - start))
if [ "$left" -gt 0 ]; then
    end=$((start + left - $(less 300 $((left / 4)))))
    install_end=$((start + left - $(less 120 $((left / 10)))))
else
    end=$((start + 1500))
    install_end=$((end + 180))
fi
seconds=$(number "${CI_DOWNLOAD_SECONDS:-}" 5)
[ -z "$seconds" ] || end=$(less "$end" $((start + seconds)))
install_seconds=$(number "${CI_INSTALL_SECONDS:-}" 5)

for manager in dnf apk pacman zypper xbps apt none; do
    case $manager in
        apt) program=apt-get ;;
        xbps) program=xbps-install ;;
        *) program=$manager ;;
    esac
    ! command -v "$program" >/dev/null || break
done
[ "$manager" != none ] || {
    echo "ci-install: found none of dnf, apk, pacman, zypper, xbps-install and apt-get" >&2
    exit 1
}

# For the next call: the settings that were used last, the mirrors in their order, and `moved`, which is
# there when it is not the system's own. apt reads from here, also as its user _apt.
state=$root/run/ci-install
mkdir -p "$state"
chmod 755 "$state"
settings=$state/settings
mirrors=$state/mirrors
private=$state/apt

work=$(mktemp -d)
touch "$work/output" "$work/given-up" "$work/changed"
code=1  # the exit status of a failure
stopped=

# keep FILE...: what it is now, or that there is none, for the end.
keep() {
    for kept; do
        ! grep -qxF "$kept" "$work/changed" || continue
        if [ -e "$kept" ]; then
            mkdir -p "$work/kept${kept%/*}"
            cp "$kept" "$work/kept$kept"
        fi
        echo "$kept" >>"$work/changed"
    done
}

restore() {
    while read -r kept; do
        if [ -e "$work/kept$kept" ]; then cat "$work/kept$kept" >"$kept"; else rm -f "$kept"; fi
    done <"$work/changed"
    # The indexes get the names apt gives those of the system's own sources, for a later apt-get install.
    prefix=$(echo "$private" | sed 's#/#_#g')
    for index in "$root/var/lib/apt/lists/$prefix"_*; do
        [ -e "$index" ] || continue
        name=${index##*/"$prefix"}
        mv -f "$index" "$root/var/lib/apt/lists/${name#_http_}"
    done
    rm -rf "$work"
}
trap restore EXIT
trap 'exit 143' HUP INT TERM

# edit EXPRESSION FILE...: sed in place, the same with every sed.
edit() {
    expression=$1
    shift
    keep "$@"
    for file; do
        sed -E "$expression" "$file" >"$work/edited"
        cat "$work/edited" >"$file"
    done
}

# apt_sources COMMAND...: with the files that say where apt gets its packages, of either format.
apt_sources() {
    for file in "$root"/etc/apt/sources.list "$root"/etc/apt/sources.list.d/*.list \
        "$root"/etc/apt/sources.list.d/*.sources; do
        [ ! -e "$file" ] || set -- "$@" "$file"
    done
    "$@"
}

# The list of mirrors apt's sources name, if they do, as on GitHub's runners.
apt_list=$(apt_sources sed -nE 's|^[^#]*mirror\+file:([^[:space:]]+).*|\1|p' /dev/null | sed 1q)

# The mirrors, one a line, the image's own first. All of them serve signed indexes or packages.
known_mirrors() {
    case $manager in
        apk)
            if [ -e "$root/etc/apk/repositories" ]; then
                echo https://cdn.alpinelinux.org
                echo https://mirrors.edge.kernel.org/alpine
                echo https://mirror.leaseweb.com/alpine
            else
                echo https://repo.chimera-linux.org  # Chimera names no other
            fi
            ;;
        pacman)
            echo https://fastly.mirror.pkgbuild.com
            echo https://geo.mirror.pkgbuild.com
            echo https://mirrors.edge.kernel.org/archlinux
            ;;
        zypper)
            echo http://download.opensuse.org
            echo http://cdn.opensuse.org
            echo https://mirror.leaseweb.com/opensuse
            ;;
        xbps)
            echo https://repo-default.voidlinux.org
            echo https://repo-fastly.voidlinux.org
            echo https://mirrors.summithq.com/voidlinux
            ;;
        apt)
            if [ -n "$apt_list" ] && [ -e "$root$apt_list" ]; then
                sed -nE 's#^([a-z]+:[^[:space:]]+).*#\1#p' "$root$apt_list"
            elif apt_sources grep -q 'http://ports\.ubuntu\.com/' /dev/null; then
                echo http://ports.ubuntu.com/ubuntu-ports
                echo http://us.ports.ubuntu.com/ubuntu-ports
                echo http://azure.ports.ubuntu.com/ubuntu-ports
            elif apt_sources grep -q 'http://archive\.ubuntu\.com/' /dev/null; then
                echo http://archive.ubuntu.com/ubuntu
                echo http://azure.archive.ubuntu.com/ubuntu
                echo http://us.archive.ubuntu.com/ubuntu
            elif apt_sources grep -q 'http://deb\.debian\.org/' /dev/null; then
                echo http://deb.debian.org/debian
                echo http://ftp.us.debian.org/debian
                echo http://mirrors.edge.kernel.org/debian
            else
                echo "the image's own sources"
            fi
            ;;
    esac
}

# private_sources FILE...: a copy for apt with a list of mirrors in place of each address that has one.
private_sources() {
    names='http://((archive|security|ports)\.ubuntu\.com/ubuntu(-ports)?|deb\.debian\.org/debian)/?([[:space:]]|$)'
    for file; do
        sed -E "s#$names#mirror+file:$private/http/\\1\\4#g${apt_list:+;s#mirror\\+file:$apt_list#mirror+file:$private$apt_list#g}" \
            "$file" >"$private/${file#"$root/etc/apt/"}"
    done
}

# Tell the package manager about $mirrors, the first line first.
use_mirrors() {
    [ "$manager" != dnf ] || return 0
    first=$(sed 1q "$mirrors")
    # shellcheck disable=SC2016  # $repo and $arch are pacman's
    case $manager in
        apk)
            if [ -e "$root/etc/apk/repositories" ]; then
                edit "s#^https?://.*/([^/]+/[^/]+)/?\$#$first/\1#" "$root/etc/apk/repositories"
            else
                keep "$root/etc/apk/repositories.d/00-ci-mirror.list"
                mkdir -p "$root/etc/apk/repositories.d"
                echo "set CHIMERA_REPO_URL=$first" >"$root/etc/apk/repositories.d/00-ci-mirror.list"
            fi
            ;;
        pacman)
            keep "$root/etc/pacman.d/mirrorlist"
            sed 's#.*#Server = &/$repo/os/$arch#' "$mirrors" >"$root/etc/pacman.d/mirrorlist"
            ;;
        zypper)
            # codecs.opensuse.org, a few kilobytes, has no mirror.
            edit "/codecs\./!s#^baseurl=https?://[^/]+/(opensuse/)?#baseurl=$first/#" \
                "$root"/etc/zypp/repos.d/*.repo
            ;;
        xbps)
            keep "$root/etc/xbps.d/00-repository-main.conf"
            mkdir -p "$root/etc/xbps.d"
            echo "repository=$first/current" >"$root/etc/xbps.d/00-repository-main.conf"
            ;;
        apt)
            case $first in *://*) ;; *) return 0 ;; esac
            rm -rf "$private"
            mkdir -p "$private/sources.list.d"
            number=0
            while read -r mirror; do
                number=$((number + 1))
                printf '%s\tpriority:%s\n' "$mirror" "$number"
            done <"$mirrors" >"$work/list"
            # The name of each list gives the indexes theirs: see `restore`.
            for list in /http/archive.ubuntu.com/ubuntu /http/security.ubuntu.com/ubuntu \
                /http/ports.ubuntu.com/ubuntu-ports /http/deb.debian.org/debian $apt_list; do
                mkdir -p "$private${list%/*}"
                cp "$work/list" "$private$list"
            done
            apt_sources private_sources
            chmod -R a+rX "$private"
            ;;
    esac
    touch "$state/moved"
}

strict() {
    case $manager in
        dnf) printf '[main]\nminrate=200k\ntimeout=10\nmax_parallel_downloads=10\n' ;;
        apk) echo 'timeout 10' ;;
        zypper)
            printf '[main]\ndownload.min_download_speed = 204800\ndownload.min_download_speed_time = 10\n'
            printf 'download.connect_timeout = 10\n'
            ;;
        # A retry asks every mirror again, as the next attempt does.
        apt)
            printf 'Acquire::http::Timeout "10";\nAcquire::https::Timeout "10";\n'
            printf 'Acquire::Retries "0";\n'
            ;;
        pacman | xbps) echo strict ;;  # they have no such settings
    esac
}

# The package manager's own.
patient() {
    case $manager in
        dnf) printf '[main]\nmax_parallel_downloads=10\n' ;;
        zypper) printf '[main]\n' ;;
    esac
}

# Where the package manager reads $settings. apt and its two limits are told at each call.
use_settings() {
    case $manager in
        dnf) place=$root/etc/dnf/libdnf5.conf.d/90-ci-mirrors.conf ;;
        apk) place=$root/etc/apk/config ;;
        zypper) place=$root/etc/zypp/zypp.conf.d/90-ci-mirrors.conf ;;
        *) return 0 ;;
    esac
    keep "$place"
    mkdir -p "${place%/*}"
    cat "$settings" >"$place"
}

if [ ! -e "$settings" ]; then
    strict >"$settings"
    [ "$manager" = dnf ] || known_mirrors >"$mirrors"
fi
use_settings
# Where the packages come from changes only once a mirror has failed.
[ ! -e "$state/moved" ] || use_mirrors
# Whether an earlier run has found no fast mirror.
slow=
[ "$(cat "$settings")" != "$(patient)" ] || slow=1
export CONNECTION_TIMEOUT=10000  # milliseconds; only xbps reads it
export DEBIAN_FRONTEND=noninteractive

# What has arrived over the network until now, in bytes; 0 where the system does not tell.
received() {
    total=0
    [ ! -r "$root/proc/net/dev" ] || sed -n 's/^ *\([^: ]*\): *\([0-9][0-9]*\) .*/\1 \2/p' "$root/proc/net/dev" \
        >"$work/network"
    [ ! -e "$work/network" ] || while read -r interface bytes; do
        [ "$interface" = lo ] || total=$((total + bytes))
    done <"$work/network"
    echo "$total"
}

# watch PROCESS: stop it `attempt_seconds` after the attempt began, or later as soon as less than
# 200 KiB/s arrive.
watch() {
    window=$((attempt_seconds / 4 + 1))
    wait=$((attempt_began + attempt_seconds - window + 1 - $(date +%s)))
    [ "$wait" -le 0 ] || sleep "$wait"
    while
        before=$(received)
        sleep "$window"
        [ "$(($(received) - before))" -ge "$((window * 204800))" ]
    do :; done
    touch "$work/too-slow"
    kill "$1"
}

# limited SECONDS COMMAND...: with a time limit; the output is shown and kept. With $watched, a slow
# download ends before that.
limited() {
    seconds=$1
    shift
    began=$(date +%s)
    rm -f "$work/too-slow"
    {
        status=0
        timeout -k 10 "$seconds" "$@" &
        process=$!
        watcher=
        if [ -n "$watched" ]; then
            watch "$process" >/dev/null 2>&1 &
            watcher=$!
        fi
        wait "$process" || status=$?
        [ -z "$watcher" ] || kill "$watcher" 2>/dev/null || true
        echo "$status" >"$work/status"
    } 2>&1 | tee -a "$work/output" "$work/attempt"
    status=$(cat "$work/status")
    stopped=
    [ ! -e "$work/too-slow" ] || status=124
    # busybox's timeout gives 143 where the other one gives 124.
    case $status in
        0) return 0 ;;
        124 | 137 | 143)
            reason="stopped after $(($(date +%s) - began)) seconds"
            [ ! -e "$work/too-slow" ] || reason="$reason, too slow"
            stopped=1
            code=1
            ;;
        *)
            reason="$1 failed with status $status"
            code=$status
            ;;
    esac
    echo "ci-install: $reason" >&2
    return 1
}

# What the package managers say when something does not arrive.
problems='failed (to (fetch|download|load|synchronize)|retrieving)|(could not|unable to) (fetch|connect|resolve)'
problems="$problems|timed? ?out|connection (refused|reset|closed|failed|aborted)|curl error|temporary error"
problems="$problems|network error|transient error|returned error|hash sum mismatch|index files failed"
problems="$problems|(not have|no longer has) a release file|repomd\.xml|been refreshed|skipping repository"
problems="$problems|warning: .*(fetching|opening|updating) |\[reposync\].*fail|(signature|checksum).*(invalid|fail)"

# Whether the last attempt failed because of a mirror.
at_mirror() { [ -n "$stopped" ] || grep -Eiq "$problems" "$work/attempt"; }

# absent: whether the last attempt failed because a package does not exist. It shows what the package
# manager said. An index that did not arrive might have it, so then it is not known.
absent() {
    case $manager in
        dnf) no='^No match for argument' ;;
        apk) no='\(no such package\)' ;;
        pacman) no='^error: target not found' ;;
        zypper) no="^No provider of '" ;;
        xbps) no='not found in repository pool' ;;
        apt)
            no="^E: (Unable to locate package|Couldn't find any package|Package .* has no installation"
            no="$no candidate|Version .* was not found)"
            ;;
    esac
    ! at_mirror || return 1
    grep -E "$no" "$work/attempt" >"$work/absent" || return 1
    cat "$work/absent" >&2
}

# An image's apt that empties its directory at each update would lose what an attempt has completed.
archives=$root/var/cache/apt/archives
own_archives=
if [ "$manager" = apt ] && [ -e "$root/etc/apt/apt.conf.d/docker-clean" ]; then
    archives=$root/var/cache/ci-archives
    own_archives=1
fi

# apt SECONDS ARGUMENT...: apt-get with the settings and, once it is not the system's own, the mirror.
apt() {
    limit=$1
    shift
    [ ! -e "$private/sources.list.d" ] || set -- -o "Dir::Etc::sourcelist=$private/sources.list" \
        -o "Dir::Etc::sourceparts=$private/sources.list.d" "$@"
    limited "$limit" apt-get -c "$settings" "$@"
}

# All indexes, in the first two attempts and where a missing one is an error. apt-get itself only warns:
# with APT::Update::Error-Mode it can fail, but Ubuntu 20.04's cannot.
update() {
    apt "$1" update || return 1
    grep -E '^[WE]: (Failed to fetch|Some index files failed)' "$work/attempt" >"$work/lost" || return 0
    lost=$(sed -nE 's/^[WE]: Failed to fetch ([^[:space:]]+).*/\1/p' "$work/lost" | sort -u | while read -r index; do printf " %s" "$index"; done)
    if [ "${CI_MISSING_INDEX:-}" = accept ] && [ "$attempt" -ge 3 ]; then
        echo "::warning::ci-install goes on without what it could not load:$lost"
        : >"$work/attempt"
        return 0
    fi
    reason="not every index arrived"
    code=100
    echo "ci-install: $reason" >&2
    return 1
}

download() {
    limit=$1
    shift
    case $manager in
        dnf) limited "$limit" dnf install -y --setopt=install_weak_deps=False --downloadonly "$@" ;;
        apk)
            mkdir -p "$root/var/cache/apk"
            limited "$limit" apk --cache-dir /var/cache/apk --cache-packages --cache-max-age 0 \
                cache download --add-dependencies "$@"
            ;;
        pacman)
            rm -f "$root/var/lib/pacman/db.lck"  # of an attempt that was killed
            limited "$limit" pacman -Syuw --noconfirm --needed "$@"
            ;;
        zypper)
            limited "$limit" zypper --non-interactive install --no-recommends --download-only -- "$@"
            ;;
        xbps) limited "$limit" xbps-install -SDy "$@" ;;
        apt)
            mkdir -p "$archives/partial"
            update "$limit" || return 1
            limit=$((limit_end - $(date +%s)))
            [ "$limit" -gt 0 ] || limit=1
            apt "$limit" install -y --no-install-recommends --download-only \
                -o "Dir::Cache::archives=$archives" "$@"
            ;;
    esac
}

install() {
    seconds=$((install_end - $(date +%s)))
    [ "$seconds" -gt 0 ] || seconds=1
    [ -z "$install_seconds" ] || seconds=$(less "$seconds" "$install_seconds")
    watched=
    case $manager in
        dnf) limited "$seconds" dnf install -y --setopt=install_weak_deps=False "$@" ;;
        apk) limited "$seconds" apk --cache-dir /var/cache/apk --cache-packages add "$@" ;;
        pacman) limited "$seconds" pacman -Su --noconfirm --needed "$@" ;;
        zypper) limited "$seconds" zypper --non-interactive --no-refresh install --no-recommends -- "$@" ;;
        xbps) limited "$seconds" xbps-install -y "$@" ;;
        apt)
            apt "$seconds" install -y --no-install-recommends -o "Dir::Cache::archives=$archives" "$@"
            ;;
    esac
}

# What has to go before the next attempt. The packages that are complete stay. Without the metadata
# dnf asks for mirrors again; a mirror can also lack for a while what its index already lists.
next_mirror() {
    case $manager in
        dnf) dnf clean metadata; return ;;
        zypper) zypper --non-interactive clean --metadata ;;
    esac
    { sed 1d "$mirrors"; sed 1q "$mirrors"; } >"$work/mirrors"
    cat "$work/mirrors" >"$mirrors"
    use_mirrors
}

# The mirrors downloads were given up from. dnf tells them itself, and how often.
given_up() {
    if [ "$manager" = dnf ]; then
        sed -n 's|^.*>>> .* for [a-z]*://\([^/ ]*\)/.*$|\1|p' "$work/output" | sort | uniq -c | sort -rn
    else
        cat "$work/given-up"
    fi
}

failed() {
    echo "ci-install: the packages could not be downloaded in $1 attempts and" \
        "$(($(date +%s) - start)) seconds. Downloads given up, by mirror:" >&2
    given_up >&2
    exit "$code"
}

attempt=1
while
    left=$((end - $(date +%s)))
    [ "$left" -gt 0 ] || failed "$((attempt - 1))"
    watched=
    case $manager:$attempt:$slow in
        # It leaves a slow mirror itself, or there is no attempt to save time for.
        dnf:* | zypper:*: | *:4:*) ;;
        *:1) left=$((left / 2 + 1)) ;;
        *) watched=1 ;;
    esac
    attempt_began=$(date +%s)
    limit_end=$((attempt_began + left))
    : >"$work/attempt"
    ! download "$left" "$@"
do
    ! absent || {
        echo "ci-install: that does not exist here, so no other mirror is asked" >&2
        exit "$code"
    }
    if at_mirror; then
        [ "$manager" = dnf ] || echo "$(sed 1q "$mirrors")  $reason" >>"$work/given-up"
    elif [ "$manager" = apt ]; then
        echo "ci-install: that is not the fault of a mirror, so no other one is asked" >&2
        exit "$code"
    fi
    [ "$attempt" != 4 ] && [ "$((end - $(date +%s)))" -gt "$pause" ] || failed "$attempt"
    sleep "$pause"
    if at_mirror || [ "$manager" = dnf ]; then next_mirror; fi
    attempt=$((attempt + 1))
    if [ "$attempt" = 3 ]; then
        echo "ci-install: no mirror is fast enough, so a slow one will do"
        patient >"$settings"
        use_settings
        slow=1
    fi
done
echo "ci-install: downloaded in $(($(date +%s) - start)) seconds. Downloads given up, by mirror:"
given_up

install "$@" || {
    echo "ci-install: the packages were downloaded but could not be installed" >&2
    exit "$code"
}
[ -z "$own_archives" ] || rm -rf "$archives"
