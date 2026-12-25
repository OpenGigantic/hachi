"""Check that each runtime benchmark worker completes its real workload."""

import json

import pytest

from benchmarks.runtime_baseline import main


@pytest.mark.parametrize("workload", ["no_tool", "one_tool", "og_parse"])
def test_worker_reports_only_measured_samples(
    workload: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["--worker", workload, "--samples", "2", "--warmups", "1"]) == 0

    samples = json.loads(capsys.readouterr().out)
    assert len(samples) == 2
    assert all(isinstance(sample, float) and sample >= 0 for sample in samples)
