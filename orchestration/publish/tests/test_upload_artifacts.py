"""Unit tests for E3 dbt artifact archival."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import upload_artifacts as ua  # noqa: E402


class FakeBlob:
    def __init__(self, bucket, name: str):
        self.bucket = bucket
        self.name = name

    def upload_from_filename(self, filename: str, content_type: str | None = None) -> None:
        if self.bucket.fail:
            raise RuntimeError("bucket not found")
        self.bucket.uploads.append((self.name, Path(filename).read_text(encoding="utf-8"), content_type))


class FakeBucket:
    def __init__(self, name: str, fail: bool = False):
        self.name = name
        self.fail = fail
        self.uploads: list[tuple[str, str, str | None]] = []

    def blob(self, name: str) -> FakeBlob:
        return FakeBlob(self, name)


class FakeStorageClient:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.buckets: dict[str, FakeBucket] = {}

    def bucket(self, name: str) -> FakeBucket:
        if name not in self.buckets:
            self.buckets[name] = FakeBucket(name, fail=self.fail)
        return self.buckets[name]


def test_resolve_run_id_prefers_run_id_then_cloud_run_execution():
    assert ua.resolve_run_id({"RUN_ID": "wf-123", "CLOUD_RUN_EXECUTION": "cr-1"}) == "wf-123"
    assert ua.resolve_run_id({"CLOUD_RUN_EXECUTION": "cr-1"}) == "cr-1"
    assert ua.resolve_run_id({}).endswith("Z")


def test_resolve_bucket_precedence(monkeypatch):
    monkeypatch.delenv("DBT_ARTIFACTS_BUCKET", raising=False)
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("POC_PROJECT", raising=False)

    assert ua.resolve_bucket() is None
    assert ua.resolve_bucket(project="my-proj") == "my-proj-dbt-artifacts"
    assert ua.resolve_bucket(bucket="custom-bkt", project="my-proj") == "custom-bkt"
    assert ua.resolve_bucket(environ={"DBT_ARTIFACTS_BUCKET": "env-bkt", "GCP_PROJECT": "p"}) == "env-bkt"


def test_uploads_existing_artifacts_to_env_and_run_id(tmp_path):
    (tmp_path / "run_results.json").write_text('{"results": []}', encoding="utf-8")
    (tmp_path / "manifest.json").write_text('{"nodes": {}}', encoding="utf-8")
    client = FakeStorageClient()

    rc = ua.main(
        ["--env", "dev", "--target-dir", str(tmp_path), "--run-id", "exec-42", "--bucket", "proj-dbt-artifacts"],
        client=client,
    )

    assert rc == 0
    uploads = client.buckets["proj-dbt-artifacts"].uploads
    assert [(name, ctype) for name, _, ctype in uploads] == [
        ("dev/exec-42/run_results.json", "application/json"),
        ("dev/exec-42/manifest.json", "application/json"),
    ]


def test_skips_cleanly_when_no_artifacts_exist(tmp_path):
    client = FakeStorageClient()
    rc = ua.main(
        ["--env", "dev", "--target-dir", str(tmp_path), "--run-id", "exec-42", "--bucket", "proj-dbt-artifacts"],
        client=client,
    )
    assert rc == 0
    assert client.buckets == {}


def test_best_effort_swallows_upload_error_while_strict_fails(tmp_path):
    (tmp_path / "run_results.json").write_text("{}", encoding="utf-8")
    client = FakeStorageClient(fail=True)

    assert (
        ua.main(
            [
                "--env",
                "dev",
                "--target-dir",
                str(tmp_path),
                "--run-id",
                "exec-42",
                "--bucket",
                "proj-dbt-artifacts",
                "--best-effort",
            ],
            client=client,
        )
        == 0
    )
    assert (
        ua.main(
            ["--env", "dev", "--target-dir", str(tmp_path), "--run-id", "exec-42", "--bucket", "proj-dbt-artifacts"],
            client=client,
        )
        == 1
    )
