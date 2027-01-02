"""Small checks for phase coverage, visit counts and timer boundaries."""

import json

import pytest

from snp import CALLS, phase_seconds


def test_snp_phases(tmp_path):
    path = tmp_path / "snp-profile.json"
    rows = {name: dict(seconds=0.25, calls=count) for name, count in CALLS.items()}

    def read(elapsed=3):
        path.write_text(json.dumps(dict(schema_version=1, phases=rows)))
        return phase_seconds(path, elapsed)

    phases = read()
    assert phases["residual"] == 1
    assert sum(phases.values()) == 3
    with pytest.raises(ValueError, match="exceed"):
        read(1)
    rows["group"]["calls"] -= 1
    with pytest.raises(ValueError, match="group"):
        read()
    del rows["group"]
    with pytest.raises(ValueError, match="Missing"):
        read()
