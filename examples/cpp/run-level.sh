#!/bin/sh
# run-level.sh unit|component|integration: builds with coverage, runs one CTest label, writes JUnit
# into $CI_RESULTS_DIR and Cobertura into $CI_COVERAGE_DIR. The coverage is written even when tests
# fail, and the tests' exit status is kept.
set -eu
level=$1
cmake -S . -B build -DEXAMPLE_COVERAGE=ON
cmake --build build
find build -name '*.gcda' -delete
status=0
ctest --test-dir build -L "$level" --output-on-failure \
      --output-junit "$(realpath "$CI_RESULTS_DIR")/$level.xml" || status=$?
gcovr --root . --filter src/ --exclude-noncode-lines --cobertura "$CI_COVERAGE_DIR/coverage.xml" \
      --print-summary build
exit "$status"
