"""Unit tests for safe XML parsing, read-only tree readers, and Java reconnaissance."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from packages.analysis_engine.java_recon import (
    JavaAnalyzerAdapter,
    JavaReconnaissanceAnalyzer,
)
from packages.analysis_engine.reader import LocalReadOnlyTreeReader, RepoContentReader
from packages.analysis_engine.xml_safety import parse_safe_xml
from packages.domain.errors import (
    CaretakerError,
    ErrorCode,
    PolicyBlockedError,
    ValidationDomainError,
)
from packages.domain.interfaces import SandboxExecResult, SandboxLimits

SAMPLE_REPO_DIR = Path("/home/devcontainers/Projects/Active/saas-subscription-billing-backend")
PINNED_SHA = "7237fa2088a63cdafd213f219d65cecc1db15e87"


class _InMemoryRepoReader:
    """In-memory RepoContentReader double for deterministic unit tests."""

    def __init__(self, files: dict[str, str]) -> None:
        self._files = dict(files)

    async def list_files(self) -> list[str]:
        return sorted(self._files.keys())

    async def read_file(self, path: str) -> str:
        if path not in self._files:
            raise ValidationDomainError(f"Missing file: {path}")
        return self._files[path]


def _git_porcelain(repo_dir: Path) -> str:
    git_bin = shutil.which("git") or "git"
    proc = subprocess.run(  # noqa: S603
        [git_bin, "status", "--porcelain"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def test_parse_safe_xml_rejects_dtd_and_xxe() -> None:
    xxe_payload = (
        '<?xml version="1.0"?>'
        '<!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        "<project><name>&xxe;</name></project>"
    )
    with pytest.raises(PolicyBlockedError):
        parse_safe_xml(xxe_payload)


def test_parse_safe_xml_strips_maven_namespaces() -> None:
    pom = (
        '<project xmlns="http://maven.apache.org/POM/4.0.0">'
        "<artifactId>demo</artifactId>"
        "<properties><java.version>21</java.version></properties>"
        "</project>"
    )
    root = parse_safe_xml(pom)
    assert root.tag == "project"
    assert root.child_text("artifactId") == "demo"
    props = root.find_child("properties")
    assert props is not None
    assert props.child_text("java.version") == "21"


@pytest.mark.asyncio
async def test_local_readonly_tree_reader_blocks_secrets_traversal_and_symlinks(
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / f"outside_{tmp_path.name}.txt"
    outside.write_text("do-not-read", encoding="utf-8")

    repo = tmp_path / "repo"
    (repo / "src" / "main" / "java").mkdir(parents=True)
    (repo / "target").mkdir()
    (repo / ".git").mkdir()

    (repo / "pom.xml").write_text("<project><artifactId>demo</artifactId></project>", "utf-8")
    (repo / ".env").write_text("API_KEY=secret", "utf-8")
    (repo / "private.pem").write_text("-----BEGIN PRIVATE KEY-----", "utf-8")
    (repo / "target" / "App.class").write_bytes(b"\xca\xfe\xba\xbe")
    (repo / ".git" / "config").write_text("[core]", "utf-8")
    (repo / "escape_link").symlink_to(outside)

    try:
        reader = LocalReadOnlyTreeReader(repo)
        files = await reader.list_files()
        assert files == ["pom.xml"]
        assert "<artifactId>demo</artifactId>" in await reader.read_file("pom.xml")

        with pytest.raises(PolicyBlockedError):
            await reader.read_file(".env")
        with pytest.raises(PolicyBlockedError):
            await reader.read_file("private.pem")
        with pytest.raises(ValidationDomainError):
            await reader.read_file("../outside.txt")
        with pytest.raises(PolicyBlockedError):
            await reader.read_file("escape_link")
    finally:
        if outside.exists():
            outside.unlink()


@pytest.mark.asyncio
async def test_recon_reads_sample_repo_readonly_without_modifications(tmp_path: Path) -> None:
    if not SAMPLE_REPO_DIR.is_dir():
        pytest.skip("Sibling saas-subscription-billing-backend repo is not present locally.")

    before_status = _git_porcelain(SAMPLE_REPO_DIR)
    git_bin = shutil.which("git")
    assert git_bin is not None
    import io
    import tarfile

    archive_bytes = subprocess.check_output(  # noqa: S603
        [git_bin, "-C", str(SAMPLE_REPO_DIR), "archive", "--format=tar", PINNED_SHA]
    )
    snapshot_dir = tmp_path / "pinned_sample"
    snapshot_dir.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:") as tf:
        tf.extractall(snapshot_dir, filter="data")

    reader: RepoContentReader = LocalReadOnlyTreeReader(snapshot_dir)
    analyzer = JavaReconnaissanceAnalyzer()

    profile = await analyzer.build_profile_from_reader(
        reader,
        commit_sha=PINNED_SHA,
        default_branch="main",
    )

    after_status = _git_porcelain(SAMPLE_REPO_DIR)
    assert before_status == ""
    assert after_status == ""

    assert profile.commit_sha == PINNED_SHA
    assert profile.default_branch == "main"
    assert profile.primary_language == "Java"
    assert profile.build_system == "maven"
    assert profile.jdk_version == "21"
    assert profile.dependency_manifests == ["pom.xml"]
    assert profile.coverage_tool == "jacoco-maven-plugin:0.8.12"
    assert profile.frameworks == [
        "Spring Boot",
        "Spring Web",
        "Spring Data JPA",
        "Spring Security",
        "Spring Validation",
        "Flyway",
    ]
    assert "mvn test-compile" in profile.build_commands
    assert "mvn test" in profile.test_commands
    assert "com.acme.saas" in profile.package_roots
    assert "JUnit 5" in profile.test_frameworks
    assert "Mockito" in profile.test_frameworks
    assert "src/main/java/com/acme/saas" in profile.directory_structure
    assert "src/main/resources/db/migration" in profile.directory_structure

    # All entry points must resolve to actual files in the pinned sample snapshot
    for entry_path in profile.entry_points:
        assert (snapshot_dir / entry_path).is_file()

    assert "src/main/java/com/acme/saas/SubscriptionApplication.java" in profile.entry_points
    assert (
        "src/main/java/com/acme/saas/controller/SubscriptionController.java"
        in profile.entry_points
    )
    assert "src/main/java/com/acme/saas/service/SubscriptionService.java" in profile.entry_points
    assert (
        "src/main/java/com/acme/saas/repository/SubscriptionRepository.java"
        in profile.entry_points
    )

    kinds_by_path = {(item.kind, item.file_path) for item in profile.entry_point_details}
    assert (
        "@SpringBootApplication",
        "src/main/java/com/acme/saas/SubscriptionApplication.java",
    ) in kinds_by_path
    assert (
        "@Repository",
        "src/main/java/com/acme/saas/repository/InvoiceRepository.java",
    ) in kinds_by_path

    assert "src/main/resources/db/migration/**" in profile.recommended_exclusions
    assert "pom.xml" in profile.recommended_exclusions
    assert (
        "src/main/java/com/acme/saas/security/SecurityConfig.java"
        in profile.recommended_exclusions
    )


@pytest.mark.asyncio
async def test_recon_detects_ci_lint_configs_and_ignores_commented_annotations() -> None:
    files = {
        "pom.xml": """<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <parent>
    <groupId>org.springframework.boot</groupId>
    <artifactId>spring-boot-starter-parent</artifactId>
    <version>3.3.5</version>
  </parent>
  <properties>
    <maven.compiler.release>17</maven.compiler.release>
  </properties>
  <dependencies>
    <dependency>
      <groupId>org.springframework.boot</groupId>
      <artifactId>spring-boot-starter-web</artifactId>
    </dependency>
    <dependency>
      <groupId>org.flywaydb</groupId>
      <artifactId>flyway-core</artifactId>
    </dependency>
  </dependencies>
  <build>
    <plugins>
      <plugin>
        <groupId>org.apache.maven.plugins</groupId>
        <artifactId>maven-checkstyle-plugin</artifactId>
        <version>3.4.0</version>
        <configuration>
          <configLocation>config/checkstyle.xml</configLocation>
        </configuration>
      </plugin>
      <plugin>
        <groupId>org.jacoco</groupId>
        <artifactId>jacoco-maven-plugin</artifactId>
        <version>0.8.11</version>
      </plugin>
    </plugins>
  </build>
</project>
""",
        "config/checkstyle.xml": "<module name='Checker'/>",
        ".github/workflows/ci.yml": """name: CI
jobs:
  build:
    steps:
      - uses: actions/setup-java@v4
        with:
          java-version: '17'
      - run: ./mvnw -B verify
""",
        "src/main/java/com/example/demo/DemoApp.java": """package com.example.demo;
import org.springframework.boot.autoconfigure.SpringBootApplication;
@SpringBootApplication
public class DemoApp {}
""",
        "src/main/java/com/example/demo/CommentOnlyHelper.java": """package com.example.demo;
// @Service
/* @RestController */
public class CommentOnlyHelper {
    String note = "@Repository";
}
""",
    }
    analyzer = JavaReconnaissanceAnalyzer()
    profile = await analyzer.build_profile_from_reader(
        _InMemoryRepoReader(files),
        commit_sha="a" * 40,
        default_branch="main",
    )

    assert profile.jdk_version == "17"
    assert profile.coverage_tool == "jacoco-maven-plugin:0.8.11"
    assert ".github/workflows/ci.yml" in profile.ci_configs
    assert "pom.xml:maven-checkstyle-plugin" in profile.lint_configs
    assert "config/checkstyle.xml" in profile.lint_configs
    assert "mvn -B verify" in profile.test_commands
    assert "Flyway" in profile.frameworks
    assert profile.entry_points == ["src/main/java/com/example/demo/DemoApp.java"]


@pytest.mark.asyncio
async def test_recon_supports_gradle_projects() -> None:
    files = {
        "settings.gradle.kts": 'rootProject.name = "billing-service"',
        "build.gradle.kts": """
plugins {
    java
    id("org.springframework.boot") version "3.4.0"
    jacoco
    checkstyle
}
java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(21)
    }
}
dependencies {
    implementation("org.springframework.boot:spring-boot-starter-web")
    implementation("org.springframework.boot:spring-boot-starter-data-jpa")
    testImplementation("org.springframework.boot:spring-boot-starter-test")
}
""",
        "src/main/java/com/acme/billing/BillingApp.java": """package com.acme.billing;
import org.springframework.boot.autoconfigure.SpringBootApplication;
@SpringBootApplication
public class BillingApp {}
""",
    }
    analyzer = JavaReconnaissanceAnalyzer()
    profile = await analyzer.build_profile_from_reader(
        _InMemoryRepoReader(files),
        commit_sha="b" * 40,
        default_branch="main",
    )

    assert profile.primary_language == "Java"
    assert profile.build_system == "gradle"
    assert profile.jdk_version == "21"
    assert profile.coverage_tool == "jacoco"
    assert "build.gradle.kts:checkstyle" in profile.lint_configs
    assert "gradle test --no-daemon" in profile.test_commands
    assert "Spring Boot" in profile.frameworks
    assert "Spring Web" in profile.frameworks
    assert "Spring Data JPA" in profile.frameworks


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("files", "expected_lang"),
    [
        ({"pyproject.toml": "[project]\nname='x'\n", "src/app.py": "print('hi')\n"}, "Python"),
        ({"package.json": '{"name":"web"}', "src/index.ts": "export const x = 1;"}, "TypeScript"),
        ({}, None),
    ],
)
async def test_recon_rejects_unsupported_non_java_or_empty_repos(
    files: dict[str, str],
    expected_lang: str | None,
) -> None:
    analyzer = JavaReconnaissanceAnalyzer()
    with pytest.raises(CaretakerError) as exc_info:
        await analyzer.build_profile_from_reader(
            _InMemoryRepoReader(files),
            commit_sha="c" * 40,
            default_branch="main",
        )

    assert exc_info.value.code == ErrorCode.REPOSITORY_UNSUPPORTED
    assert exc_info.value.status_code == 422
    if expected_lang:
        assert expected_lang in exc_info.value.details["detected_languages"]


@pytest.mark.asyncio
async def test_recon_rejects_malformed_pom_xml() -> None:
    analyzer = JavaReconnaissanceAnalyzer()
    with pytest.raises(CaretakerError) as exc_info:
        await analyzer.build_profile_from_reader(
            _InMemoryRepoReader({"pom.xml": "<project><unclosed>"}),
            commit_sha="e" * 40,
            default_branch="main",
        )
    assert exc_info.value.code == ErrorCode.REPOSITORY_UNSUPPORTED
    assert exc_info.value.details["reason"] == "malformed_pom_xml"


class _FakeSandboxAdapter:
    def __init__(self, files: dict[str, str]) -> None:
        self._files = files

    async def provision(self, run_id: str, limits: SandboxLimits) -> str:
        return f"sbx_{run_id}"

    async def checkout_pinned_commit(
        self,
        sandbox_id: str,
        clone_url: str,
        commit_sha: str,
        read_token: str | None = None,
    ) -> SandboxExecResult:
        return SandboxExecResult("checkout", 0, 1, "", "")

    async def exec_allowlisted(
        self,
        sandbox_id: str,
        command_label: str,
        argv: list[str],
        timeout_seconds: int | None = None,
    ) -> SandboxExecResult:
        if argv == ["git", "ls-files"]:
            return SandboxExecResult(
                command_label, 0, 1, "\n".join(sorted(self._files.keys())), ""
            )
        return SandboxExecResult(command_label, 1, 1, "", "unsupported")

    async def read_workspace_file(self, sandbox_id: str, relative_path: str) -> str:
        return self._files[relative_path]

    async def apply_unified_diff(
        self, sandbox_id: str, diff_text: str, allowed_paths: list[str]
    ) -> SandboxExecResult:
        return SandboxExecResult("apply", 0, 1, "", "")

    async def get_git_diff(self, sandbox_id: str) -> str:
        return ""

    async def destroy(self, sandbox_id: str) -> None:
        return None


@pytest.mark.asyncio
async def test_java_analyzer_adapter_builds_profile_via_sandbox_reader() -> None:
    adapter = JavaAnalyzerAdapter()
    sandbox = _FakeSandboxAdapter(
        {
            "pom.xml": (
                "<project><properties><java.version>21</java.version></properties></project>"
            ),
            "src/main/java/com/acme/App.java": (
                "package com.acme;\n@SpringBootApplication\npublic class App {}\n"
            ),
        }
    )
    profile = await adapter.build_profile("sbx_1", sandbox, "f" * 40, "main")
    assert profile.primary_language == "Java"
    assert profile.build_system == "maven"
    assert profile.jdk_version == "21"
    assert profile.entry_points == ["src/main/java/com/acme/App.java"]
