# The image of selftest-level-extras.yml. `base` writes a value no rebuild repeats, so a job that
# finds the same value got the layer from the cache. `test` takes a build argument; it is not the
# last stage, so building it proves the target input.
FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS base
RUN cat /proc/sys/kernel/random/uuid > /stamp

FROM base AS test
ARG EXAMPLE_ARG=unset
RUN echo "test stage, EXAMPLE_ARG=$EXAMPLE_ARG" > /example.txt

FROM base AS last
RUN echo "last stage" > /example.txt
