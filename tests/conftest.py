import pytest
from clauseguard.autonomous import AutonomousWorkspace
from clauseguard.inputs import DEFAULT_BUNDLE, load_bundle
from clauseguard.sandbox import sandbox_status

@pytest.fixture
def workspace(tmp_path):
    if not sandbox_status()['available']:
        pytest.skip('Actual macOS Seatbelt required')
    bundle = load_bundle(DEFAULT_BUNDLE)
    item = AutonomousWorkspace(bundle['case']['id'], tmp_path.resolve() / 'workspace-run', bundle=bundle)
    item.prepare()
    try:
        yield item
    finally:
        item.cancel()
