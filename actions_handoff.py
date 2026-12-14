"""Queue one successor after a successful, checkpointed Actions bot session."""
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

WORKFLOW = "run-bot.yml"


class ApiError(RuntimeError):
    def __init__(self, status, retry_after=None):
        self.status, self.retry_after = status, retry_after
        super().__init__(f"GitHub API HTTP {status}" if status is not None else "GitHub API 연결 결과 불확실")

    @property
    def retryable(self):
        return self.status is None or self.status == 429 or self.status >= 500


class GitHub:
    def __init__(self, repository, token):
        base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
        parsed = urllib.parse.urlparse(base)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError("유효한 HTTPS GitHub API 주소가 필요합니다.")
        self.base, self.repository, self.token = base, repository, token

    def request(self, method, path, body=None):
        request = urllib.request.Request(self.base + f"/repos/{self.repository}" + path, method=method,
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Authorization": "Bearer " + self.token,
                                                  "Accept": "application/vnd.github+json",
                                                  "Content-Type": "application/json",
                                                  "X-GitHub-Api-Version": "2022-11-28",
                                                  "User-Agent": "game-recruitment-handoff"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                data = response.read()
                return json.loads(data) if data else None
        except urllib.error.HTTPError as error:
            retry_after = None
            try:
                retry_after = float(error.headers.get("Retry-After", ""))
            except (ValueError, TypeError):
                pass
            raise ApiError(error.code, retry_after) from None
        except (OSError, ValueError):
            raise ApiError(None) from None


def has_successor(api, ref, current_run):
    for status in ("pending", "queued"):
        query = urllib.parse.urlencode({"branch": ref, "status": status, "per_page": 100})
        payload = api.request("GET", f"/actions/workflows/{WORKFLOW}/runs?{query}")
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        if not isinstance(runs, list):
            raise ApiError(None)
        if any(isinstance(run, dict) and run.get("id") != current_run and run.get("head_branch") == ref
               and run.get("status") in {"pending", "queued", "requested", "waiting"} for run in runs):
            return True
    return False


def ensure_successor(api, ref, current_run, *, sleep=time.sleep, attempts=4):
    for attempt in range(attempts):
        try:
            if has_successor(api, ref, current_run):
                return "existing"
            api.request("POST", f"/actions/workflows/{WORKFLOW}/dispatches",
                        {"ref": ref, "inputs": {"automatic_run": "true", "sync_commands": "false",
                                                 "session_minutes": "330"}})
            return "dispatched"
        except ApiError as error:
            if not error.retryable or attempt == attempts - 1:
                raise
            delay = error.retry_after if error.retry_after is not None else 3 * 2 ** attempt
            sleep(min(60, max(1, delay)))
    raise ApiError(None)


def main():
    try:
        token = os.environ.get("GH_TOKEN", "").strip()
        repository = os.environ.get("GITHUB_REPOSITORY", "")
        ref = os.environ.get("BOT_HANDOFF_REF", "")
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        if (not token or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository)
                or not ref or not run_id.isdecimal() or int(run_id) <= 0):
            raise ValueError("GitHub 작업 토큰·저장소·기본 브랜치·실행 ID가 필요합니다.")
        result = ensure_successor(GitHub(repository, token), ref, int(run_id))
        message = "후속 실행이 이미 대기 중입니다." if result == "existing" else "후속 실행 요청이 수락되었습니다."
        print(message)
        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as stream:
                stream.write("\n" + message + "\n")
    except (ApiError, ValueError, OSError) as error:
        # Do not print headers, credentials, HTTP bodies or raw transport errors.
        detail = str(error) if isinstance(error, (ApiError, ValueError)) else type(error).__name__
        print("후속 실행 연결 실패:", detail)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
