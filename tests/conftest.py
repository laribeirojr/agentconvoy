import pytest

from agentconvoy.i18n import set_language


@pytest.fixture(autouse=True)
def isolated_settings(tmp_path_factory, monkeypatch):
    """No test reads, changes or uses the settings of whoever runs it, and all run in English."""
    folder = tmp_path_factory.mktemp("config")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(folder))
    monkeypatch.delenv("AGENTCONVOY_LANG", raising=False)
    (folder / "agentconvoy").mkdir()
    (folder / "agentconvoy" / "notifications.json").write_text('{"desktop": false}')
    set_language("en")
    yield
    set_language("en")
