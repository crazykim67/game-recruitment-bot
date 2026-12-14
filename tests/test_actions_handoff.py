import io
from contextlib import redirect_stdout

import pytest


class Queue:
    def __init__(self, waiting=None, failure=None):
        self.waiting = waiting or []
        self.calls = []
        self.failure = failure

    def request(self, method, path, body=None):
        import actions_handoff as handoff

        self.calls.append((method, path, body))
        if method == "GET":
            if self.failure == "get-transient":
                self.failure = None
                raise handoff.ApiError(503)
            if self.failure == "forbidden":
                raise handoff.ApiError(403)
            return {"workflow_runs": self.waiting}
        self.waiting.append({"id": 200, "status": "pending", "head_branch": "main"})
        if self.failure == "accepted-response-lost":
            self.failure = None
            raise handoff.ApiError(None)
        return None


def test_completed_session_dispatches_one_normal_automatic_successor():
    import actions_handoff as handoff

    queue = Queue()
    result = handoff.ensure_successor(queue, "main", 100, sleep=lambda _: None)
    assert result == "dispatched"
    posts = [call for call in queue.calls if call[0] == "POST"]
    assert len(posts) == 1
    assert posts[0][2] == {"ref": "main", "inputs": {"automatic_run": "true", "sync_commands": "false",
                                                   "session_minutes": "330"}}


def test_existing_successor_is_kept_without_replacing_its_manual_options():
    import actions_handoff as handoff

    queue = Queue(waiting=[{"id": 101, "status": "queued", "head_branch": "main"}])
    assert handoff.ensure_successor(queue, "main", 100, sleep=lambda _: None) == "existing"
    assert all(call[0] == "GET" for call in queue.calls)


def test_other_branch_or_finished_run_cannot_suppress_successor():
    import actions_handoff as handoff

    queue = Queue(waiting=[{"id": 101, "status": "completed", "head_branch": "main"},
                           {"id": 102, "status": "pending", "head_branch": "feature"}])
    assert handoff.ensure_successor(queue, "main", 100, sleep=lambda _: None) == "dispatched"


@pytest.mark.parametrize("failure", ["get-transient", "accepted-response-lost"])
def test_transient_error_rechecks_queue_before_retrying_dispatch(failure):
    import actions_handoff as handoff

    queue = Queue(failure=failure)
    handoff.ensure_successor(queue, "main", 100, sleep=lambda _: None)
    assert len([call for call in queue.calls if call[0] == "POST"]) == 1


def test_permission_error_is_fatal_without_repeated_requests():
    import actions_handoff as handoff

    queue = Queue(failure="forbidden")
    with pytest.raises(handoff.ApiError):
        handoff.ensure_successor(queue, "main", 100, sleep=lambda _: pytest.fail("fatal error was retried"))
    assert len(queue.calls) == 1


def test_cli_does_not_log_credentials_or_api_error_body(monkeypatch):
    import actions_handoff as handoff

    monkeypatch.setenv("GH_TOKEN", "fake-private-token")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("BOT_HANDOFF_REF", "main")
    monkeypatch.setenv("GITHUB_RUN_ID", "100")

    def request(*args, **kwargs):
        raise handoff.ApiError(403)

    monkeypatch.setattr(handoff.GitHub, "request", request)
    output = io.StringIO()
    with redirect_stdout(output):
        assert handoff.main() == 1
    assert "fake-private-token" not in output.getvalue()
    assert "403" in output.getvalue()
