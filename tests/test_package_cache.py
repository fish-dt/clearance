import pytest
from botocore.exceptions import ClientError

from clearance import deploy


class S3:
    def __init__(self, existing=()):
        self.existing, self.uploads = set(existing), []

    def head_object(self, Bucket, Key):
        if Key not in self.existing:
            raise ClientError({"Error": {"Code": "404"}}, "HeadObject")

    def upload_file(self, path, bucket, key):
        self.uploads.append(key)


def test_digest_is_stable_and_depends_on_the_engine():
    assert deploy.source_digest("duckdb") == deploy.source_digest("duckdb")
    assert deploy.source_digest("duckdb") != deploy.source_digest("athena")


def test_unchanged_package_is_reused_without_building(monkeypatch):
    key = f"lambda/clearance-duckdb-{deploy.source_digest('duckdb')}.zip"
    monkeypatch.setattr(deploy, "build_lambda_zip", lambda *a, **k: pytest.fail("must not rebuild"))
    s3 = S3(existing=[key])
    assert deploy.ensure_lambda_package(s3, "b", "duckdb") == key and s3.uploads == []


def test_missing_or_forced_package_is_built_and_uploaded(monkeypatch, tmp_path):
    z = tmp_path / "x.zip"
    z.write_bytes(b"zip")
    built = []
    monkeypatch.setattr(deploy, "build_lambda_zip", lambda d, e: built.append(e) or z)
    key = f"lambda/clearance-duckdb-{deploy.source_digest('duckdb')}.zip"
    s3 = S3()
    assert deploy.ensure_lambda_package(s3, "b", "duckdb") == key and s3.uploads == [key]
    s3b = S3(existing=[key])
    deploy.ensure_lambda_package(s3b, "b", "duckdb", force=True)
    assert built == ["duckdb", "duckdb"] and s3b.uploads == [key]
