"""Existing callers follow @latest, so what v1.9.0 offered must stay: every input with its type and
default, every job, and every step in its order. New inputs must be optional."""

import json
from pathlib import Path

import pytest
from workflow_files import ROOT, inputs, job_names, jobs

SNAPSHOT = json.loads((Path(__file__).parent / "fixtures/workflow_inputs/v1.9.0.json").read_text("utf-8"))


@pytest.mark.parametrize("path", SNAPSHOT["inputs"])
def test_inputs_keep_their_type_and_default(path):
    now = inputs(ROOT / path)
    then = SNAPSHOT["inputs"][path]
    assert {name: now.get(name) for name in then} == then
    added = {name: fields for name, fields in now.items() if name not in then}
    assert [name for name, fields in added.items() if "default" not in fields or "required" in fields] == []


@pytest.mark.parametrize("path", SNAPSHOT["jobs"])
def test_jobs_and_steps_stay_in_order(path):
    now = jobs(ROOT / path)
    then = SNAPSHOT["jobs"][path]
    assert list(now) == list(then)  # a new job would be a new (skipped) check in every caller
    assert job_names(ROOT / path) == SNAPSHOT["job-names"][path]  # the names of the checks
    for job, steps in then.items():
        remaining = iter(now[job])
        assert [step for step in steps if step not in remaining] == [], job


def test_the_reader_sees_the_inputs():
    cpp = SNAPSHOT["inputs"][".github/workflows/cpp.yml"]
    assert cpp["timeout-minutes"] == {"type": "number", "default": "30"}
    assert SNAPSHOT["inputs"][".github/workflows/python.yml"]["source"] == {
        "type": "string",
        "required": "true",
    }
    assert "coverage" in SNAPSHOT["inputs"]["actions/test-level/action.yml"]
