#!/bin/sh
# Say whether this run may push a prepared image:
#   image_push_guard.sh <event> <ref> <default branch> <push: true|false> <image>
# Prints `push=true` or `push=false`. Only a push to the default branch, a schedule or a manual run on
# it may push: what a pull request builds, also one from a branch of the repository, is only ever
# built and checked. Asking for a push from anywhere else is an error, not a push left out quietly.
set -euf

fail() {
  echo "::error::image: $1"
  exit 1
}

event=$1 ref=$2 default=$3 push=$4 image=$5
# registry/owner/name in lower case, without tag or digest: the digest is the result.
case "$image" in
  *[!a-z0-9._/-]* | /* | */ | *//* | "") fail "'$image' is not registry/owner/name in lower case" ;;
  *.*/*/*) ;;
  *) fail "'$image' is not registry/owner/name in lower case" ;;
esac
case "$push" in
  false)
    echo "push=false"
    exit 0
    ;;
  true) ;;
  *) fail "push is true or false, not '$push'" ;;
esac
case "$event" in
  push | schedule | workflow_dispatch) ;;
  *) fail "a '$event' run may not push an image: it is built and checked only" ;;
esac
[ -n "$default" ] && [ "$ref" = "refs/heads/$default" ] ||
  fail "only the default branch may push an image, not '$ref'"
echo "push=true"
