#!/bin/sh
# Install packages without waiting for a slow mirror, in a container or on the runner:
#
#   ci-install PACKAGE...        install them, or fail and name the mirrors that were given up
#   ci_install.sh --place DIR    put this file in DIR/bin as ci-install and start the clock
#
# To install, it needs root or sudo, which it calls itself. It uses the package manager the system has. What does not arrive in time is
# tried again at another mirror, four times in all; after two, no mirror is fast enough, so the last
# two attempts take what there is. What is complete stays for the next attempt. A package that does not
# exist fails at once, unless an index is missing that might have it. Whatever cannot be installed fails,
# with the status of the package manager.
#
#            a slow mirror                  a silent one              the next mirror
#   dnf      minrate                        timeout                   at once, of Fedora's list
#   zypper   download.min_download_speed    the same                  at the next attempt
#   apt      no setting                     Acquire::http::Timeout    at once, but for each file anew
#   apk      no setting                     timeout                   at the next attempt
#   pacman   no setting, 1 byte/s is fixed  fixed, 10 seconds         at once, of the list below
#   xbps     no setting                     only CONNECTION_TIMEOUT   at the next attempt
#
# Where there is no setting, the first two attempts are stopped after `attempt_seconds`. dnf itself
# stays with a mirror as long as it sends 1000 bytes a second. The README says where each setting is
# documented. dnf is dnf5: dnf 4 does not read the file, so there only the time limits work.
#
# The time limits are only the last resort. They let everything through that would still end within the
# job, and end before the job does, which would hide the message. Of a job of 30 minutes:
#   25  all downloads of the job together, from the first use on; a late call still gets 5
#    3  at least, for an installation: it may use all of the job but the last 2 minutes
# A job of another length keeps the same 5 minutes free of downloads, a short one a quarter of itself.
#
# The installation is a command of its own, so that the first limit never stops it half way.
#
# The environment may set:
#   CI_JOB_MINUTES       the job's timeout-minutes (30)
#   CI_DOWNLOAD_SECONDS  all downloads of the job together, instead of what follows from that
#   CI_INSTALL_SECONDS   each installation, likewise
#   CI_ATTEMPT_SECONDS   each of the first two attempts, where a slow mirror has no setting (120)
#   CI_MISSING_INDEX     "accept": an index apt cannot load is a warning, as for `apt-get update`
# The first use in a job settles the end of the downloads for the later ones.
set -eu

root=${CI_INSTALL_ROOT:-}  # for the tests of this file

job=${CI_JOB_MINUTES:-30}
case $job in *[!0-9]*) job=30 ;; esac
job=$((job * 60))
reserve=$((job / 4))
[ "$reserve" -le 300 ] || reserve=300
download_seconds=${CI_DOWNLOAD_SECONDS:-$((job - reserve))}  # where nothing before has set the end
attempt_seconds=${CI_ATTEMPT_SECONDS:-120}
pause=${CI_PAUSE_SECONDS:-20}
start=$(date +%s)

if [ "${1:-}" = --place ]; then
    mkdir -p "$2/bin"
    cp "$0" "$2/bin/ci-install"
    chmod 755 "$2/bin/ci-install"
    [ -e "$2/deadline" ] || echo "$((start + download_seconds))" >"$2/deadline"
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
    exec sudo -n env CI_JOB_MINUTES="${CI_JOB_MINUTES:-}" CI_DOWNLOAD_SECONDS="${CI_DOWNLOAD_SECONDS:-}" \
        CI_INSTALL_SECONDS="${CI_INSTALL_SECONDS:-}" CI_ATTEMPT_SECONDS="${CI_ATTEMPT_SECONDS:-}" \
        CI_MISSING_INDEX="${CI_MISSING_INDEX:-}" sh "$0" "$@"
fi

# What the calls of a job share: beside the placed command, or of the container it is mounted into.
state=${0%/*}/..
[ -e "$state/deadline" ] || state=$root/run/ci-install
mkdir -p "$state"
deadline=$state/deadline
mirrors=$state/mirrors

# A job that still runs 5 minutes after that end has a longer limit than was said: begin anew.
[ ! -e "$deadline" ] || [ "$start" -le "$(($(cat "$deadline") + 300))" ] || rm -f "$deadline"
[ -e "$deadline" ] || echo "$((start + download_seconds))" >"$deadline"
end=$(cat "$deadline")
# A late call still gets 5 minutes, because the job may have a longer limit than was said.
least=300
[ "$download_seconds" -ge "$least" ] || least=$download_seconds
[ "$((end - start))" -ge "$least" ] || end=$((start + least))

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

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
touch "$work/output" "$work/given-up"
code=1  # the exit status of a failure

# edit EXPRESSION FILE...: sed in place, the same with every sed.
edit() {
    expression=$1
    shift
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

# The list of mirrors apt's sources name, if they do, as on GitHub's runners. Else this file writes one.
apt_list=$(apt_sources sed -nE 's|^[^#]*mirror\+file:([^[:space:]]+).*|\1|p' /dev/null | sed 1q)
: "${apt_list:=/etc/apt/ci-mirrors.txt}"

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
            if [ -e "$root$apt_list" ]; then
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
                mkdir -p "$root/etc/apk/repositories.d"
                echo "set CHIMERA_REPO_URL=$first" >"$root/etc/apk/repositories.d/00-ci-mirror.list"
            fi
            ;;
        pacman) sed 's#.*#Server = &/$repo/os/$arch#' "$mirrors" >"$root/etc/pacman.d/mirrorlist" ;;
        zypper)
            # codecs.opensuse.org, a few kilobytes, has no mirror.
            edit "/codecs\./!s#^baseurl=https?://[^/]+/(opensuse/)?#baseurl=$first/#" \
                "$root"/etc/zypp/repos.d/*.repo
            ;;
        xbps)
            mkdir -p "$root/etc/xbps.d"
            echo "repository=$first/current" >"$root/etc/xbps.d/00-repository-main.conf"
            ;;
        apt)
            case $first in *://*) ;; *) return 0 ;; esac
            number=0
            while read -r mirror; do
                number=$((number + 1))
                printf '%s\tpriority:%s\n' "$mirror" "$number"
            done <"$mirrors" >"$root$apt_list"
            apt_sources edit 's#http://((archive|security|ports)\.ubuntu\.com/ubuntu(-ports)?|deb\.debian\.org/debian)/?([[:space:]]|$)#mirror+file:'"$apt_list"'\4#'
            ;;
    esac
}

# The file with the settings; it also says what an earlier run has settled on. apt's is not where apt
# reads it by itself: a later apt-get of the job's own keeps the settings the image has.
# Where the packages come from only changes once an attempt has failed.
case $manager in
    dnf) settings=$root/etc/dnf/libdnf5.conf.d/90-ci-mirrors.conf ;;
    apk) settings=$root/etc/apk/config ;;
    zypper) settings=$root/etc/zypp/zypp.conf.d/90-ci-mirrors.conf ;;
    apt) settings=$state/apt.conf ;;
    pacman | xbps) settings=$state/settled ;;
esac

strict() {
    case $manager in
        dnf) printf '[main]\nminrate=200k\ntimeout=10\nmax_parallel_downloads=10\n' ;;
        apk) echo 'timeout 10' ;;
        zypper)
            printf '[main]\ndownload.min_download_speed = 204800\ndownload.min_download_speed_time = 10\n'
            printf 'download.connect_timeout = 10\n'
            ;;
        apt)
            printf 'Acquire::http::Timeout "10";\nAcquire::https::Timeout "10";\n'
            patient
            ;;
        pacman | xbps) echo strict ;;  # they have no such settings
    esac
}

# The package manager's own.
patient() {
    case $manager in
        dnf) printf '[main]\nmax_parallel_downloads=10\n' ;;
        zypper) printf '[main]\n' ;;
        # A retry asks every mirror again, as the next attempt does.
        apt) printf 'Acquire::Retries "0";\n' ;;
    esac
}

if [ ! -e "$settings" ]; then
    mkdir -p "${settings%/*}"
    strict >"$settings"
    [ "$manager" = dnf ] || known_mirrors >"$mirrors"
fi
# Whether an earlier run has found no fast mirror.
slow=
[ "$(cat "$settings")" != "$(patient)" ] || slow=1
export CONNECTION_TIMEOUT=10000  # milliseconds; only xbps reads it
export DEBIAN_FRONTEND=noninteractive

# limited SECONDS COMMAND...: with a time limit; the output is shown and kept.
limited() {
    seconds=$1
    shift
    {
        status=0
        timeout -k 10 "$seconds" "$@" || status=$?
        echo "$status" >"$work/status"
    } 2>&1 | tee -a "$work/output" "$work/attempt"
    status=$(cat "$work/status")
    # busybox's timeout gives 143 where the other one gives 124.
    case $status in
        0) return 0 ;;
        124 | 137 | 143)
            reason="stopped after $seconds seconds"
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

# absent: whether the last attempt failed because a package does not exist. It shows what the package
# manager said. An index that did not arrive might have it, so then it is not known.
absent() {
    unsure=
    case $manager in
        dnf)
            no='^No match for argument'
            unsure='Failed to (download|load)|repomd\.xml'
            ;;
        apk)
            no='\(no such package\)'
            unsure='^WARNING: .*(fetch|open|updat)'
            ;;
        pacman)
            no='^error: target not found'
            unsure='failed (to synchronize|retrieving)'
            ;;
        zypper)
            no="^No provider of '"
            unsure='Skipping repository|not been refreshed'
            ;;
        xbps)
            no='not found in repository pool'
            unsure='\[reposync\].*fail|[Ff]ailed to fetch'
            ;;
        apt)
            no="^E: (Unable to locate package|Couldn't find any package|Package .* has no installation"
            no="$no candidate|Version .* was not found)"
            unsure='Failed to fetch|index files failed'
            ;;
    esac
    ! grep -Eq "$unsure" "$work/attempt" || return 1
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
            before=$(date +%s)
            # What --error-on=any sets, which Ubuntu 20.04's apt would refuse; it ignores this.
            any=-oAPT::Update::Error-Mode=any
            [ "${CI_MISSING_INDEX:-}" != accept ] || any=
            limited "$limit" apt-get -c "$settings" update ${any:+"$any"} || return 1
            limit=$((limit - ($(date +%s) - before)))
            [ "$limit" -gt 0 ] || limit=1
            limited "$limit" apt-get -c "$settings" install -y --no-install-recommends --download-only \
                -o "Dir::Cache::archives=$archives" "$@"
            ;;
    esac
}

install() {
    # Until 2 minutes before the job's end.
    seconds=$((end + 180 - $(date +%s)))
    [ "$seconds" -gt 180 ] || seconds=180
    case $manager in
        dnf) set -- dnf install -y --setopt=install_weak_deps=False "$@" ;;
        apk) set -- apk --cache-dir /var/cache/apk --cache-packages add "$@" ;;
        pacman) set -- pacman -Su --noconfirm --needed "$@" ;;
        zypper) set -- zypper --non-interactive --no-refresh install --no-recommends -- "$@" ;;
        xbps) set -- xbps-install -y "$@" ;;
        apt)
            set -- apt-get -c "$settings" install -y --no-install-recommends \
                -o "Dir::Cache::archives=$archives" "$@"
            ;;
    esac
    limited "${CI_INSTALL_SECONDS:-$seconds}" "$@"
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
    case $manager:$attempt:$slow in
        # It leaves a slow mirror itself, or there is no attempt to save time for.
        dnf:* | zypper:*: | *:4:*) ;;
        *:1) left=$((left / 2 + 1)) ;;
        *) [ "$left" -le "$attempt_seconds" ] || left=$attempt_seconds ;;
    esac
    : >"$work/attempt"
    ! download "$left" "$@"
do
    ! absent || {
        echo "ci-install: that does not exist here, so no other mirror is asked" >&2
        exit "$code"
    }
    [ "$manager" = dnf ] || echo "$(sed 1q "$mirrors")  $reason" >>"$work/given-up"
    [ "$attempt" != 4 ] && [ "$((end - $(date +%s)))" -gt "$pause" ] || failed "$attempt"
    sleep "$pause"
    next_mirror
    attempt=$((attempt + 1))
    if [ "$attempt" = 3 ]; then
        echo "ci-install: no mirror is fast enough, so a slow one will do"
        patient >"$settings"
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
