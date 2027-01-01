"""Use a real child and an empty runtime to reproduce an unfinished Compose launch."""
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

from newpat.desktop.admission import CoordinatedComposeRunner, DesktopAdmission
from newpat.experiments.options import ExecutionOptions
from newpat.experiments.transport import DockerTransport
from newpat.paths import ProjectLayout
from newpat.resources import ResourceLockBusy


def test_producer_outlives_client_without_losing_grant_or_allowing_update(tmp_path):
    runtime = DockerTransport()
    owner = DesktopAdmission(runtime.metadata, "c" * 32, home=tmp_path)
    peer = DesktopAdmission(runtime.metadata, "b" * 32, home=tmp_path)
    layout = ProjectLayout(tmp_path, tmp_path, tmp_path / "data", tmp_path / "runs", tmp_path / "compose.yaml")
    runner = CoordinatedComposeRunner(layout, transport=runtime)
    runner._admission = owner
    gate = tmp_path / "complete"
    command = [sys.executable, "-c", """
import sys, time
from pathlib import Path
print("creating", flush=True)
deadline = time.monotonic() + 30
while not Path(sys.argv[1]).exists() and time.monotonic() < deadline:
    time.sleep(0.02)
""", str(gate)]
    idle = Mock(return_value=True)
    child = None

    def launch(*args, **kwargs):
        nonlocal child
        child = runner._start_command({"argv": command})

    try:
        with owner.registration(), patch.object(runner, "_run_command", side_effect=launch):
            assert owner.try_admit(4, 4096, ExecutionOptions(), idle, daemon_id="original")
            runner.run([])
            owner.unconfirmed_cleanup = True  # Leave the ticket, but release all client handles.
        assert child.stdout.readline().strip() == "creating"
        with patch("newpat.desktop.admission._ORPHAN_INTERVAL", 0):
            with pytest.raises(ResourceLockBusy):
                peer._require_idle(idle)
            with peer.registration():
                for _ in range(3):
                    assert peer.try_admit(4, 4096, ExecutionOptions(), idle, daemon_id="original") is None
            idle.assert_not_called()
            assert owner.path.exists()
            gate.touch()
            assert child.wait(timeout=10) == 0
            peer._require_idle(idle)
            assert idle.call_count == 2
            assert not owner.path.exists()
            assert not owner.path.with_suffix(".launch").exists()
    finally:
        gate.touch(exist_ok=True)
        if child is not None:
            child.wait(timeout=10)
            child.stdout.close()
