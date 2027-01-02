# What reach.sh and selftest-guards.yml build: `fetch` needs HOST, `cut-off` needs HOST out of reach.
# The legacy builder builds every stage up to the one asked for, so `fetch` comes first.
FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS base
ARG HOST

FROM base AS fetch
RUN wget -q -T 30 -O /dev/null "https://$HOST"

FROM base AS cut-off
RUN ! wget -q -T 30 -O /dev/null "https://$HOST" && wget -q -T 30 -O /dev/null https://github.com
