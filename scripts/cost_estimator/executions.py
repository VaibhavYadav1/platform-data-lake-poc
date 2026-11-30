"""
Read the real duration of recent Cloud Run job executions (Cloud Run Admin API, v2).
"""

import re
from datetime import datetime
from typing import List, Optional, Tuple

import google.auth
from google.auth.transport.requests import AuthorizedSession

_API = "https://run.googleapis.com/v2/projects/{project}/locations/{region}/jobs/{job}/executions"


def _parse_ts(value: str) -> datetime:
    """RFC 3339 with up to nanosecond precision -> datetime (fraction cut to microseconds)."""
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def recent_durations(project: str, region: str, job: str, last_n: int = 20,
                     session: Optional[AuthorizedSession] = None) -> List[float]:
    """
    Durations in seconds (completionTime - startTime) of the last `last_n` finished
    executions of a job, newest first. Failed runs count: they were billed too.
    Returns [] if the job doesn't exist or has no finished execution.
    """
    if session is None:
        credentials, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        session = AuthorizedSession(credentials)

    url = _API.format(project=project, region=region, job=job)
    finished: List[Tuple[datetime, float]] = []
    page_token = None
    while True:
        params = {"pageSize": 100}
        if page_token:
            params["pageToken"] = page_token
        resp = session.get(url, params=params, headers={"x-goog-user-project": project}, timeout=30)
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        body = resp.json()
        for e in body.get("executions", []):
            if e.get("startTime") and e.get("completionTime"):
                start, end = _parse_ts(e["startTime"]), _parse_ts(e["completionTime"])
                finished.append((start, (end - start).total_seconds()))
        page_token = body.get("nextPageToken")
        if not page_token:
            break

    finished.sort(key=lambda x: x[0], reverse=True)   # do not rely on API ordering
    return [d for _, d in finished[:last_n] if d > 0]
