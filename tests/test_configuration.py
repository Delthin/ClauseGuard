"""First-run configuration cannot replace credentials or block saved results."""
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from clauseguard.config import DEFAULT_ENV, ModelSettings, initialize_env
from clauseguard.server import create_app

def test_init_preserves_existing_and_linked_configuration(tmp_path):
    target = tmp_path / '.env'
    assert initialize_env(target)
    assert target.read_text() == (Path(__file__).parents[1] / '.env.example').read_text()
    assert target.stat().st_mode & 0o777 == 0o600
    target.write_text('LLM_API_KEY=keep-this-value\n')
    assert not initialize_env(target)
    assert target.read_text() == 'LLM_API_KEY=keep-this-value\n'
    link = tmp_path / 'linked.env'
    missing = tmp_path / 'not-created.env'
    link.symlink_to(missing)
    assert not initialize_env(link) and not missing.exists()

@pytest.mark.parametrize('name,value', [
    ('LLM_HEADERS_JSON', '{bad'), ('LLM_HEADERS_JSON', '[]'),
    ('LLM_TIMEOUT_SECONDS', 'nan'), ('LLM_TIMEOUT_SECONDS', 'not-a-number'),
    ('LLM_API_MODE', 'unsupported'), ('LLM_API_BASE', 'https://user:password@example.test/v1'),
])
def test_bad_model_configuration_still_allows_keyless_saved_results(tmp_path, monkeypatch, name, value):
    monkeypatch.chdir(tmp_path)
    for key in DEFAULT_ENV: monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError): ModelSettings.from_env()
    with TestClient(create_app(tmp_path / 'runs')) as client:
        response = client.get('/api/config')
        assert response.status_code == 200
        cfg = response.json()
        assert not cfg['live_available'] and name in cfg['live_disabled_reason']
        assert client.post('/api/runs', json={'mode':'replay'}).status_code == 202
