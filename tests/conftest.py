import pytest


@pytest.fixture(autouse=True)
def isolate_tests_from_actions_state_push(monkeypatch):
    # Tests never run production checkpoint pushes, even on an Actions runner.
    # test_state_sync uses an explicit, local bare Git remote instead.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
