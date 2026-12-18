"""Evaluation integration tests against saas-subscription-billing-backend in live Docker sandbox."""

from __future__ import annotations

import io
import shutil
import socket
import subprocess
import tarfile
from pathlib import Path

import pytest

from packages.analysis_engine.analyzers import AnalyzerToolStatus, JavaStructuralChecks
from packages.analysis_engine.java_recon import JavaAnalyzerAdapter
from packages.analysis_engine.reader import LocalReadOnlyTreeReader
from packages.domain.interfaces import SandboxLimits
from packages.sandbox_adapter.docker_adapter import DockerSandboxAdapter
from tests.conftest import make_test_settings

SAMPLE_REPO_DIR = Path("/home/devcontainers/Projects/Active/saas-subscription-billing-backend")
SAMPLE_COMMIT_SHA = "7237fa2088a63cdafd213f219d65cecc1db15e87"


def _docker_available_with_image() -> bool:
    if not SAMPLE_REPO_DIR.is_dir():
        return False
    try:
        import docker

        client = docker.from_env()
        client.ping()
        client.images.get("caretaker-sandbox-java:latest")
        return True
    except Exception:  # noqa: BLE001
        return False


def _archive_pinned_commit(repo_dir: Path, commit_sha: str) -> bytes:
    git_bin = shutil.which("git")
    assert git_bin is not None
    return subprocess.check_output(  # noqa: S603
        [git_bin, "-C", str(repo_dir), "archive", "--format=tar", commit_sha]
    )


@pytest.mark.asyncio
async def test_eval_static_structural_rules_against_sample_repo_readonly(tmp_path: Path) -> None:
    """Verify deterministic checks identify EVAL-01..EVAL-04 patterns on the pinned commit."""
    if not SAMPLE_REPO_DIR.is_dir():
        pytest.skip("Sample evaluation repo not present locally.")

    git_bin = shutil.which("git")
    before_status = ""
    if git_bin:
        before_status = subprocess.check_output(  # noqa: S603
            [git_bin, "-C", str(SAMPLE_REPO_DIR), "status", "--porcelain"], text=True
        )

    snapshot_dir = tmp_path / "pinned_eval"
    snapshot_dir.mkdir()
    with tarfile.open(
        fileobj=io.BytesIO(_archive_pinned_commit(SAMPLE_REPO_DIR, SAMPLE_COMMIT_SHA)), mode="r:"
    ) as tf:
        tf.extractall(snapshot_dir, filter="data")

    reader = LocalReadOnlyTreeReader(snapshot_dir)
    files = await reader.list_files()
    java_sources = {
        p: await reader.read_file(p)
        for p in files
        if p.endswith(".java") and "src/test/" not in p
    }
    findings = JavaStructuralChecks().analyze_sources(java_sources, known_files=set(files))
    rules = {f.rule_id for f in findings}

    # EVAL-01 (dead helper / duplicate logic), EVAL-02 (deeply nested renewal),
    # EVAL-03 (nullable paymentMethodId deref), EVAL-04 (integer division proration truncation)
    assert "JAVA_STRUCT:UNUSED_PRIVATE_METHOD" in rules
    assert "JAVA_STRUCT:DUPLICATE_BUSINESS_LOGIC" in rules
    assert "JAVA_STRUCT:COMPLEX_NESTED_METHOD" in rules
    assert "JAVA_STRUCT:UNGUARDED_NULL_DEREF" in rules
    assert "JAVA_STRUCT:INT_DIVISION_TRUNCATION" in rules

    if git_bin:
        after_status = subprocess.check_output(  # noqa: S603
            [git_bin, "-C", str(SAMPLE_REPO_DIR), "status", "--porcelain"], text=True
        )
        assert after_status == before_status == ""


@pytest.mark.asyncio
async def test_live_offline_docker_sandbox_analyzes_sample_repo_end_to_end() -> None:
    """Run real SpotBugs, PMD, Checkstyle, JaCoCo, and structural checks inside offline Docker."""
    if not _docker_available_with_image():
        pytest.skip("Docker daemon or caretaker-sandbox-java:latest unavailable.")

    settings = make_test_settings(
        sandbox_provider="docker",
        sandbox_java_image="caretaker-sandbox-java:latest",
    )
    adapter = DockerSandboxAdapter(settings, allow_local_fixture_clone=True)
    client = adapter._get_client()

    tar_bytes = _archive_pinned_commit(SAMPLE_REPO_DIR, SAMPLE_COMMIT_SHA)

    sbx_id = await adapter.provision("eval_live_m5", SandboxLimits(timeout_seconds=300))
    try:
        _record, container = adapter._require_ready_record(sbx_id)
        exec_obj = client.api.exec_create(
            container.id,
            ["sh", "-c", "tar -xf - -C /workspace"],
            stdin=True,
            tty=False,
            user="10001:10001",
        )
        sock = client.api.exec_start(
            exec_obj["Id"], detach=False, tty=False, stream=False, socket=True
        )
        try:
            raw_sock = getattr(sock, "_sock", sock)
            raw_sock.sendall(tar_bytes)
            if hasattr(raw_sock, "shutdown"):
                raw_sock.shutdown(socket.SHUT_WR)
            while raw_sock.recv(4096):
                pass
        finally:
            sock.close()
        assert client.api.exec_inspect(exec_obj["Id"])["ExitCode"] == 0

        profile = await JavaAnalyzerAdapter().build_profile(
            sbx_id, adapter, SAMPLE_COMMIT_SHA, "main"
        )
        batch = await JavaAnalyzerAdapter().analyze_with_details(
            sbx_id,
            adapter,
            profile,
            exclusion_patterns=["target/**", "src/main/resources/db/migration/**"],
        )

        status_by_tool = {o.tool: o.status for o in batch.outcomes}
        assert status_by_tool["java_structural"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["spotbugs"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["pmd"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["checkstyle"] == AnalyzerToolStatus.PASSED
        assert status_by_tool["jacoco"] == AnalyzerToolStatus.PASSED

        assert batch.coverage is not None
        assert batch.coverage.line_covered + batch.coverage.line_missed > 0
        assert len(batch.findings) >= 5
        assert all(f.fingerprint and len(f.fingerprint) == 64 for f in batch.findings)
    finally:
        await adapter.destroy(sbx_id)

    remaining = client.containers.list(
        all=True, filters={"label": f"caretaker.sandbox_id={sbx_id}"}
    )
    assert remaining == []
