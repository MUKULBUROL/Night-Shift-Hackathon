"""Deterministic, read-only Java / Spring Boot repository reconnaissance."""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from typing import Any

from packages.analysis_engine.analyzers.base import (
    AnalysisBatchResult,
    AnalyzerExecutionOutcome,
    AnalyzerToolStatus,
    CoverageMetrics,
)
from packages.analysis_engine.analyzers.checkstyle import CheckstyleAnalyzer
from packages.analysis_engine.analyzers.jacoco import JaCoCoAnalyzer
from packages.analysis_engine.analyzers.java_checks import JavaStructuralChecks
from packages.analysis_engine.analyzers.pmd import PMDAnalyzer
from packages.analysis_engine.analyzers.spotbugs import SpotBugsAnalyzer
from packages.analysis_engine.normalization import deduplicate_findings
from packages.analysis_engine.paths import is_excluded_path, normalize_analyzer_file_path
from packages.analysis_engine.reader import (
    RepoContentReader,
    SandboxContentReader,
    filter_safe_tree_paths,
)
from packages.analysis_engine.xml_safety import XmlNode, parse_safe_xml
from packages.domain.errors import CaretakerError, ErrorCode, ValidationDomainError
from packages.domain.interfaces import SandboxAdapter
from packages.domain.schemas import EntryPointInfo, NormalizedFinding, RepoProfile

_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_MAX_JAVA_FILES_INSPECT = 300
_COMMENT_OR_STRING_RE = re.compile(
    r'"""[\s\S]*?"""|"(?:\\.|[^"\\])*"|//[^\n]*|/\*[\s\S]*?\*/',
)
_PACKAGE_RE = re.compile(r"^\s*package\s+([A-Za-z_][A-Za-z0-9_.]*)\s*;", re.MULTILINE)
_TYPE_DECL_RE = re.compile(
    r"\b(?:public\s+)?(?:abstract\s+|final\s+|sealed\s+|non-sealed\s+)*"
    r"(?:class|interface|record|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_SPRING_DATA_REPO_RE = re.compile(
    r"\binterface\s+([A-Za-z_][A-Za-z0-9_]*)\s+extends\s+"
    r"(?:JpaRepository|CrudRepository|ListCrudRepository|PagingAndSortingRepository|"
    r"ListPagingAndSortingRepository|ReactiveCrudRepository|JpaSpecificationExecutor)\b"
)
_POM_PROP_REF_RE = re.compile(r"\$\{([^}]+)\}")
_SAFE_BUILD_CMD_RE = re.compile(
    r"^(?:mvn|\./mvnw|gradle|\./gradlew)(?: [A-Za-z0-9_.:=,/+\-]+)+$"
)
_SHELL_META_RE = re.compile(r"[;&|`$><\r\n]")
_CI_JAVA_VERSION_RE = re.compile(r"java-version\s*:\s*['\"]?(\d+(?:\.\d+)?)['\"]?")
_GRADLE_JAVA_VERSION_RE = re.compile(
    r"(?:JavaLanguageVersion\.of|jvmToolchain)\s*\(\s*(\d+)\s*\)|"
    r"sourceCompatibility\s*=\s*(?:JavaVersion\.VERSION_)?['\"]?(\d+(?:\.\d+)?)['\"]?"
)
_FLYWAY_MIGRATION_RE = re.compile(r"(?:^|/)db/migration/[VR]\d+__[^/]+\.sql$")

_NON_JAVA_MANIFESTS: dict[str, str] = {
    "pyproject.toml": "Python",
    "requirements.txt": "Python",
    "setup.py": "Python",
    "package.json": "JavaScript/TypeScript",
    "tsconfig.json": "TypeScript",
    "go.mod": "Go",
    "cargo.toml": "Rust",
    "gemfile": "Ruby",
    "composer.json": "PHP",
}

_EXT_TO_LANGUAGE: dict[str, str] = {
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".go": "Go",
    ".rs": "Rust",
    ".rb": "Ruby",
    ".cs": "C#",
    ".php": "PHP",
}

_CANONICAL_FRAMEWORK_ORDER: tuple[str, ...] = (
    "Spring Boot",
    "Spring Web",
    "Spring WebFlux",
    "Spring Data JPA",
    "Spring Security",
    "Spring Validation",
    "Spring Actuator",
    "Flyway",
    "Liquibase",
)

_LINT_CONFIG_FILENAMES: frozenset[str] = frozenset(
    {
        "checkstyle.xml",
        "pmd.xml",
        "spotbugs.xml",
        "spotbugs-exclude.xml",
        ".editorconfig",
        "sonar-project.properties",
        "detekt.yml",
    }
)


@dataclass
class _MavenDependency:
    group_id: str
    artifact_id: str
    version: str | None = None
    scope: str | None = None


@dataclass
class _MavenPlugin:
    group_id: str
    artifact_id: str
    version: str | None = None
    config_locations: list[str] = field(default_factory=list)


@dataclass
class _MavenPomSummary:
    path: str
    parent_group: str | None = None
    parent_artifact: str | None = None
    parent_version: str | None = None
    jdk_version: str | None = None
    dependencies: list[_MavenDependency] = field(default_factory=list)
    plugins: list[_MavenPlugin] = field(default_factory=list)


@dataclass
class _SourceReconSummary:
    entry_points: list[str] = field(default_factory=list)
    entry_point_details: list[EntryPointInfo] = field(default_factory=list)
    frameworks: set[str] = field(default_factory=set)
    test_frameworks: set[str] = field(default_factory=set)
    package_roots: list[str] = field(default_factory=list)
    security_config_paths: list[str] = field(default_factory=list)
    java_main_count: int = 0
    java_test_count: int = 0
    java_files_inspected: int = 0
    inspection_truncated: bool = False
    sql_migration_count: int = 0
    migration_dirs: set[str] = field(default_factory=set)


def _strip_java_comments_and_strings(source: str) -> str:
    """Strip comments and string literals so annotation/import scans avoid false positives."""

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith('"'):
            return '""'
        return "\n" if "\n" in token else " "

    return _COMMENT_OR_STRING_RE.sub(_replace, source)


def _resolve_pom_prop(value: str | None, properties: dict[str, str]) -> str | None:
    if not value:
        return None
    resolved = value.strip()
    for _ in range(3):
        match = _POM_PROP_REF_RE.search(resolved)
        if not match:
            break
        key = match.group(1)
        if key not in properties:
            break
        resolved = resolved[: match.start()] + properties[key] + resolved[match.end() :]
    return resolved


def _normalize_jdk_version(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.startswith("1.") and len(cleaned) > 2 and cleaned[2:].isdigit():
        return cleaned[2:]
    if cleaned.isdigit():
        return cleaned
    match = re.search(r"(\d{1,2})", cleaned)
    return match.group(1) if match else None


def _parse_pom_manifest(pom_path: str, content: str) -> _MavenPomSummary:
    try:
        root = parse_safe_xml(content)
    except ValidationDomainError as exc:
        raise CaretakerError(
            ErrorCode.REPOSITORY_UNSUPPORTED,
            f"Repository contains an invalid Maven manifest at '{pom_path}'.",
            status_code=422,
            retryable=False,
            details={"manifest": pom_path, "reason": "malformed_pom_xml"},
        ) from exc

    if root.tag != "project":
        raise CaretakerError(
            ErrorCode.REPOSITORY_UNSUPPORTED,
            f"Maven manifest '{pom_path}' does not have a <project> root element.",
            status_code=422,
            retryable=False,
            details={"manifest": pom_path, "reason": "invalid_pom_root"},
        )

    properties: dict[str, str] = {}
    props_node = root.find_child("properties")
    if props_node is not None:
        for prop in props_node.children:
            if prop.text:
                properties[prop.tag] = prop.text.strip()

    parent_node = root.find_child("parent")
    parent_group = parent_node.child_text("groupId") if parent_node else None
    parent_artifact = parent_node.child_text("artifactId") if parent_node else None
    parent_version = (
        _resolve_pom_prop(parent_node.child_text("version"), properties) if parent_node else None
    )

    jdk_raw = (
        properties.get("java.version")
        or properties.get("maven.compiler.release")
        or properties.get("maven.compiler.source")
        or properties.get("maven.compiler.target")
    )

    dependencies: list[_MavenDependency] = []
    deps_node = root.find_child("dependencies")
    if deps_node is not None:
        for dep in deps_node.find_children("dependency"):
            artifact_id = dep.child_text("artifactId")
            if not artifact_id:
                continue
            dependencies.append(
                _MavenDependency(
                    group_id=dep.child_text("groupId") or "",
                    artifact_id=artifact_id,
                    version=_resolve_pom_prop(dep.child_text("version"), properties),
                    scope=dep.child_text("scope"),
                )
            )

    plugins: list[_MavenPlugin] = []
    plugin_containers: list[XmlNode] = []
    build_node = root.find_child("build")
    if build_node is not None:
        if (pl := build_node.find_child("plugins")) is not None:
            plugin_containers.append(pl)
        if (pm := build_node.find_child("pluginManagement")) is not None and (
            pm_pl := pm.find_child("plugins")
        ) is not None:
            plugin_containers.append(pm_pl)
    reporting_node = root.find_child("reporting")
    if reporting_node is not None and (rp_pl := reporting_node.find_child("plugins")) is not None:
        plugin_containers.append(rp_pl)

    for container in plugin_containers:
        for plugin in container.find_children("plugin"):
            artifact_id = plugin.child_text("artifactId")
            if not artifact_id:
                continue
            config_locations: list[str] = []
            cfg_node = plugin.find_child("configuration")
            if cfg_node is not None:
                if artifact_id == "maven-compiler-plugin" and jdk_raw is None:
                    jdk_raw = (
                        _resolve_pom_prop(cfg_node.child_text("release"), properties)
                        or _resolve_pom_prop(cfg_node.child_text("source"), properties)
                        or _resolve_pom_prop(cfg_node.child_text("target"), properties)
                    )
                for cfg_tag in ("configLocation", "ruleset", "rulesets", "excludeFilterFile"):
                    for matched in cfg_node.iter_descendants(cfg_tag):
                        if matched.text:
                            config_locations.append(matched.text.strip())
            plugins.append(
                _MavenPlugin(
                    group_id=plugin.child_text("groupId") or "",
                    artifact_id=artifact_id,
                    version=_resolve_pom_prop(plugin.child_text("version"), properties),
                    config_locations=config_locations,
                )
            )

    return _MavenPomSummary(
        path=pom_path,
        parent_group=parent_group,
        parent_artifact=parent_artifact,
        parent_version=parent_version,
        jdk_version=_normalize_jdk_version(jdk_raw),
        dependencies=dependencies,
        plugins=plugins,
    )


def _detect_unsupported_details(paths: list[str]) -> dict[str, Any]:
    """Summarize detected non-Java manifests/extensions for REPOSITORY_UNSUPPORTED error."""
    manifests: list[str] = []
    languages: set[str] = set()
    for path in paths:
        basename = posixpath.basename(path).lower()
        if basename in _NON_JAVA_MANIFESTS:
            manifests.append(path)
            languages.add(_NON_JAVA_MANIFESTS[basename])
        _, ext = posixpath.splitext(basename)
        if ext in _EXT_TO_LANGUAGE:
            languages.add(_EXT_TO_LANGUAGE[ext])
    return {
        "reason": "empty_repository" if not paths else "unsupported_language_or_build_system",
        "supported_languages": ["Java (Maven / Gradle + Spring Boot)"],
        "detected_manifests": sorted(manifests),
        "detected_languages": sorted(languages),
    }


def _classify_maven_signals(
    pom: _MavenPomSummary,
    frameworks: set[str],
    test_frameworks: set[str],
    lint_configs: list[str],
) -> tuple[str | None, bool]:
    """Extract frameworks, test libs, lint plugins, and coverage tool from a parsed POM."""
    coverage_tool: str | None = None
    has_failsafe = False

    if (
        pom.parent_group == "org.springframework.boot"
        or pom.parent_artifact == "spring-boot-starter-parent"
    ):
        frameworks.add("Spring Boot")

    for dep in pom.dependencies:
        ga = f"{dep.group_id}:{dep.artifact_id}".lower()
        art = dep.artifact_id.lower()
        if "spring-boot" in ga:
            frameworks.add("Spring Boot")
        if art in {"spring-boot-starter-web", "spring-webmvc", "spring-web"}:
            frameworks.add("Spring Web")
        if art == "spring-boot-starter-webflux":
            frameworks.add("Spring WebFlux")
        if art in {"spring-boot-starter-data-jpa", "spring-data-jpa"}:
            frameworks.add("Spring Data JPA")
        if "spring-boot-starter-security" in art or dep.group_id == "org.springframework.security":
            frameworks.add("Spring Security")
        if art == "spring-boot-starter-validation":
            frameworks.add("Spring Validation")
        if art == "spring-boot-starter-actuator":
            frameworks.add("Spring Actuator")
        if art.startswith("flyway-"):
            frameworks.add("Flyway")
        if art == "liquibase-core":
            frameworks.add("Liquibase")

        if art == "spring-boot-starter-test":
            test_frameworks.update({"JUnit 5", "Mockito", "Spring Boot Test"})
        if art in {"junit-jupiter", "junit-jupiter-api", "junit-jupiter-engine"}:
            test_frameworks.add("JUnit 5")
        if art == "junit":
            test_frameworks.add("JUnit 4")
        if art.startswith("mockito-"):
            test_frameworks.add("Mockito")
        if art == "spring-security-test":
            test_frameworks.add("Spring Security Test")
        if art == "h2":
            test_frameworks.add("H2")
        if "testcontainers" in ga:
            test_frameworks.add("Testcontainers")

    for plugin in pom.plugins:
        art = plugin.artifact_id.lower()
        if art == "spring-boot-maven-plugin":
            frameworks.add("Spring Boot")
        elif art == "jacoco-maven-plugin":
            coverage_tool = f"jacoco-maven-plugin:{plugin.version}" if plugin.version else art
        elif art == "maven-failsafe-plugin":
            has_failsafe = True
        elif art in {
            "maven-checkstyle-plugin",
            "maven-pmd-plugin",
            "spotbugs-maven-plugin",
            "spotless-maven-plugin",
            "sonar-maven-plugin",
        }:
            lint_configs.append(f"{pom.path}:{art}")
            for loc in plugin.config_locations:
                lint_configs.append(loc)

    return coverage_tool, has_failsafe


def _classify_gradle_signals(
    gradle_path: str,
    content: str,
    frameworks: set[str],
    test_frameworks: set[str],
    lint_configs: list[str],
) -> tuple[str | None, str | None]:
    """Extract JDK version, frameworks, coverage, and lint plugins from Gradle files."""
    jdk_version: str | None = None
    if match := _GRADLE_JAVA_VERSION_RE.search(content):
        jdk_version = _normalize_jdk_version(match.group(1) or match.group(2))

    lower = content.lower()
    if "org.springframework.boot" in lower or "spring-boot-starter" in lower:
        frameworks.add("Spring Boot")
    if "spring-boot-starter-web" in lower:
        frameworks.add("Spring Web")
    if "spring-boot-starter-webflux" in lower:
        frameworks.add("Spring WebFlux")
    if "spring-boot-starter-data-jpa" in lower or "spring-data-jpa" in lower:
        frameworks.add("Spring Data JPA")
    if "spring-boot-starter-security" in lower or "spring-security" in lower:
        frameworks.add("Spring Security")
    if "spring-boot-starter-validation" in lower:
        frameworks.add("Spring Validation")
    if "flyway" in lower:
        frameworks.add("Flyway")
    if "liquibase" in lower:
        frameworks.add("Liquibase")

    if "spring-boot-starter-test" in lower:
        test_frameworks.update({"JUnit 5", "Mockito", "Spring Boot Test"})
    if "junit-jupiter" in lower or "usejunitplatform()" in lower:
        test_frameworks.add("JUnit 5")
    if "mockito" in lower:
        test_frameworks.add("Mockito")
    if "testcontainers" in lower:
        test_frameworks.add("Testcontainers")

    coverage_tool: str | None = "jacoco" if "jacoco" in lower else None
    for plugin in ("checkstyle", "pmd", "spotbugs", "spotless", "sonarqube"):
        if plugin in lower:
            lint_configs.append(f"{gradle_path}:{plugin}")

    return jdk_version, coverage_tool


def _extract_ci_commands_and_jdk(
    ci_contents: dict[str, str],
) -> tuple[list[str], list[str], str | None]:
    """Safely extract candidate Maven/Gradle commands and JDK version from CI YAML text."""
    build_cmds: list[str] = []
    test_cmds: list[str] = []
    jdk_version: str | None = None

    for text in ci_contents.values():
        if jdk_version is None and (ver_match := _CI_JAVA_VERSION_RE.search(text)):
            jdk_version = _normalize_jdk_version(ver_match.group(1))
        for raw_line in text.splitlines():
            stripped = raw_line.strip().lstrip("-").strip()
            if stripped.startswith("run:"):
                stripped = stripped[4:].strip().strip("'\"")
            if not stripped or _SHELL_META_RE.search(stripped):
                continue
            if not _SAFE_BUILD_CMD_RE.match(stripped):
                continue
            normalized = stripped.replace("./mvnw", "mvn").replace("./gradlew", "gradle")
            normalized = " ".join(normalized.split())
            if any(tok in normalized.split() for tok in ("test", "verify", "check")):
                if "-DskipTests" in normalized or "-Dmaven.test.skip=true" in normalized:
                    build_cmds.append(normalized)
                else:
                    test_cmds.append(normalized)
            elif any(tok in normalized.split() for tok in ("compile", "test-compile", "package")):
                build_cmds.append(normalized)

    return build_cmds, test_cmds, jdk_version


async def _inspect_java_sources(
    paths: list[str],
    reader: RepoContentReader,
) -> _SourceReconSummary:
    """Inspect non-secret Java sources and migration files read-only for entry points."""
    summary = _SourceReconSummary()
    packages: set[str] = set()
    main_java_paths: list[str] = []
    test_java_paths: list[str] = []

    for path in paths:
        if _FLYWAY_MIGRATION_RE.search(path):
            summary.sql_migration_count += 1
            summary.frameworks.add("Flyway")
            summary.migration_dirs.add(posixpath.dirname(path))
        if not path.endswith(".java"):
            continue
        if path.startswith("src/test/") or "/src/test/" in path or path.endswith(
            ("Test.java", "Tests.java", "IT.java")
        ):
            summary.java_test_count += 1
            test_java_paths.append(path)
        else:
            summary.java_main_count += 1
            main_java_paths.append(path)

    prioritized_java = main_java_paths + test_java_paths
    if len(prioritized_java) > _MAX_JAVA_FILES_INSPECT:
        summary.inspection_truncated = True
        prioritized_java = prioritized_java[:_MAX_JAVA_FILES_INSPECT]
    summary.java_files_inspected = len(prioritized_java)

    entry_point_paths: set[str] = set()
    details: list[EntryPointInfo] = []

    for path in prioritized_java:
        raw_source = await reader.read_file(path)
        cleaned = _strip_java_comments_and_strings(raw_source)
        is_test_file = (
            path.startswith("src/test/")
            or "/src/test/" in path
            or path.endswith(("Test.java", "Tests.java", "IT.java"))
        )

        if is_test_file:
            if "org.junit.jupiter" in cleaned:
                summary.test_frameworks.add("JUnit 5")
            if "org.mockito" in cleaned:
                summary.test_frameworks.add("Mockito")
            if any(
                ann in cleaned for ann in ("@SpringBootTest", "@WebMvcTest", "@DataJpaTest")
            ):
                summary.test_frameworks.add("Spring Boot Test")
            continue

        pkg_match = _PACKAGE_RE.search(cleaned)
        pkg_name = pkg_match.group(1) if pkg_match else ""
        if pkg_name:
            packages.add(pkg_name)

        type_match = _TYPE_DECL_RE.search(cleaned)
        type_name = type_match.group(1) if type_match else posixpath.splitext(
            posixpath.basename(path)
        )[0]
        fqcn = f"{pkg_name}.{type_name}" if pkg_name else type_name

        if "org.springframework.boot" in cleaned:
            summary.frameworks.add("Spring Boot")
        if "org.springframework.web" in cleaned:
            summary.frameworks.add("Spring Web")
        if "org.springframework.data.jpa" in cleaned or "jakarta.persistence" in cleaned:
            summary.frameworks.add("Spring Data JPA")
        if "org.springframework.security" in cleaned:
            summary.frameworks.add("Spring Security")

        kinds: list[str] = []
        if re.search(r"@SpringBootApplication\b", cleaned):
            kinds.append("@SpringBootApplication")
            summary.frameworks.add("Spring Boot")
        if re.search(r"@RestController\b", cleaned):
            kinds.append("@RestController")
            summary.frameworks.add("Spring Web")
        elif re.search(r"@Controller\b", cleaned):
            kinds.append("@Controller")
            summary.frameworks.add("Spring Web")
        if re.search(r"@Service\b", cleaned):
            kinds.append("@Service")
        if re.search(r"@Repository\b", cleaned) or _SPRING_DATA_REPO_RE.search(cleaned):
            kinds.append("@Repository")
            if "JpaRepository" in cleaned or "JpaSpecificationExecutor" in cleaned:
                summary.frameworks.add("Spring Data JPA")

        for kind in kinds:
            entry_point_paths.add(path)
            details.append(EntryPointInfo(kind=kind, symbol=fqcn, file_path=path))

        if re.search(r"@Configuration\b", cleaned):
            details.append(EntryPointInfo(kind="@Configuration", symbol=fqcn, file_path=path))
            if (
                "SecurityFilterChain" in cleaned
                or "@EnableWebSecurity" in cleaned
                or "org.springframework.security" in cleaned
            ):
                summary.security_config_paths.append(path)
                summary.frameworks.add("Spring Security")
        if re.search(r"@RestControllerAdvice\b|@ControllerAdvice\b", cleaned):
            details.append(
                EntryPointInfo(kind="@RestControllerAdvice", symbol=fqcn, file_path=path)
            )

    summary.entry_points = sorted(entry_point_paths)
    summary.entry_point_details = sorted(
        details, key=lambda item: (item.kind, item.file_path, item.symbol)
    )
    summary.package_roots = _compute_package_roots(packages)
    summary.security_config_paths = sorted(set(summary.security_config_paths))
    return summary


def _compute_package_roots(packages: set[str]) -> list[str]:
    if not packages:
        return []
    split_pkgs = [pkg.split(".") for pkg in sorted(packages)]
    prefix: list[str] = []
    for parts in zip(*split_pkgs, strict=False):
        if len(set(parts)) == 1:
            prefix.append(parts[0])
        else:
            break
    if len(prefix) >= 2:
        return [".".join(prefix)]
    roots = {".".join(parts[: min(3, len(parts))]) for parts in split_pkgs}
    return sorted(roots)


def _build_directory_structure(paths: list[str], *, max_dirs: int = 200) -> list[str]:
    dirs: set[str] = set()
    for path in paths:
        parent = posixpath.dirname(path)
        while parent and parent != ".":
            dirs.add(parent)
            parent = posixpath.dirname(parent)
    return sorted(dirs)[:max_dirs]


def _dedupe_preserve_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result


class JavaReconnaissanceAnalyzer:
    """Deterministic Java / Spring Boot reconnaissance builder producing RepoProfile."""

    language: str = "Java"

    async def build_profile_from_reader(
        self,
        reader: RepoContentReader,
        *,
        commit_sha: str,
        default_branch: str,
    ) -> RepoProfile:
        """Inspect repository read-only and return a grounded RepoProfile."""
        if not _COMMIT_SHA_RE.match(commit_sha):
            raise ValidationDomainError(
                "commit_sha must be a pinned 40-character lowercase hex SHA.",
                details={"commit_sha": commit_sha},
            )

        paths = filter_safe_tree_paths(await reader.list_files())
        if not paths:
            raise CaretakerError(
                ErrorCode.REPOSITORY_UNSUPPORTED,
                "Repository has no inspectable files for analysis.",
                status_code=422,
                retryable=False,
                details=_detect_unsupported_details(paths),
            )

        pom_paths = sorted(
            p
            for p in paths
            if posixpath.basename(p) == "pom.xml" and "/src/test/" not in p
        )
        gradle_paths = sorted(
            p
            for p in paths
            if posixpath.basename(p) in {"build.gradle", "build.gradle.kts"}
            and "/src/test/" not in p
        )
        settings_gradle_paths = sorted(
            p
            for p in paths
            if posixpath.basename(p) in {"settings.gradle", "settings.gradle.kts"}
        )

        if not pom_paths and not gradle_paths:
            raise CaretakerError(
                ErrorCode.REPOSITORY_UNSUPPORTED,
                (
                    "Unsupported repository: MVP supports Java projects with "
                    "Maven (pom.xml) or Gradle."
                ),
                status_code=422,
                retryable=False,
                details=_detect_unsupported_details(paths),
            )

        frameworks: set[str] = set()
        test_frameworks: set[str] = set()
        lint_configs: list[str] = []
        jdk_version: str | None = None
        coverage_tool: str | None = None
        has_failsafe = False

        if pom_paths:
            build_system = "maven"
            manifests = pom_paths
            for pom_path in pom_paths:
                pom_text = await reader.read_file(pom_path)
                pom_summary = _parse_pom_manifest(pom_path, pom_text)
                if jdk_version is None and pom_summary.jdk_version:
                    jdk_version = pom_summary.jdk_version
                cov, failsafe = _classify_maven_signals(
                    pom_summary, frameworks, test_frameworks, lint_configs
                )
                if coverage_tool is None and cov is not None:
                    coverage_tool = cov
                has_failsafe = has_failsafe or failsafe
        else:
            build_system = "gradle"
            manifests = sorted(set(gradle_paths + settings_gradle_paths))
            for g_path in gradle_paths:
                g_text = await reader.read_file(g_path)
                g_jdk, g_cov = _classify_gradle_signals(
                    g_path, g_text, frameworks, test_frameworks, lint_configs
                )
                if jdk_version is None and g_jdk is not None:
                    jdk_version = g_jdk
                if coverage_tool is None and g_cov is not None:
                    coverage_tool = g_cov

        ci_configs = sorted(
            p
            for p in paths
            if (p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml")))
            or p in {".gitlab-ci.yml", "Jenkinsfile"}
        )
        ci_contents: dict[str, str] = {}
        for ci_path in ci_configs:
            ci_contents[ci_path] = await reader.read_file(ci_path)
        ci_build_cmds, ci_test_cmds, ci_jdk = _extract_ci_commands_and_jdk(ci_contents)
        if jdk_version is None and ci_jdk is not None:
            jdk_version = ci_jdk

        if jdk_version is None:
            for ver_file in (".java-version", ".sdkmanrc"):
                if ver_file in paths:
                    ver_text = await reader.read_file(ver_file)
                    jdk_version = _normalize_jdk_version(ver_text)
                    if jdk_version:
                        break

        for path in paths:
            basename = posixpath.basename(path).lower()
            if basename in _LINT_CONFIG_FILENAMES or (
                basename.endswith(".xml")
                and any(marker in basename for marker in ("checkstyle", "pmd", "spotbugs"))
            ):
                lint_configs.append(path)

        source_summary = await _inspect_java_sources(paths, reader)
        frameworks.update(source_summary.frameworks)
        test_frameworks.update(source_summary.test_frameworks)

        if build_system == "maven":
            default_build_cmds = ["mvn test-compile", "mvn -B package -DskipTests"]
            default_test_cmds = ["mvn test", "mvn verify"] if has_failsafe else ["mvn test"]
        else:
            default_build_cmds = ["gradle testClasses --no-daemon", "gradle assemble --no-daemon"]
            default_test_cmds = ["gradle test --no-daemon"]

        build_commands = _dedupe_preserve_order(default_build_cmds + ci_build_cmds)
        test_commands = _dedupe_preserve_order(default_test_cmds + ci_test_cmds)

        ordered_frameworks = [fw for fw in _CANONICAL_FRAMEWORK_ORDER if fw in frameworks]
        extra_frameworks = sorted(frameworks - set(ordered_frameworks))
        final_frameworks = ordered_frameworks + extra_frameworks

        recommended_exclusions = _build_recommended_exclusions(
            build_system=build_system,
            manifests=manifests,
            frameworks=set(final_frameworks),
            migration_dirs=source_summary.migration_dirs,
            security_config_paths=source_summary.security_config_paths,
        )

        return RepoProfile(
            commit_sha=commit_sha,
            default_branch=default_branch,
            primary_language="Java",
            frameworks=final_frameworks,
            build_system=build_system,
            jdk_version=jdk_version,
            directory_structure=_build_directory_structure(paths),
            entry_points=source_summary.entry_points,
            entry_point_details=source_summary.entry_point_details,
            dependency_manifests=manifests,
            build_commands=build_commands,
            test_commands=test_commands,
            lint_configs=sorted(set(lint_configs)),
            ci_configs=ci_configs,
            coverage_tool=coverage_tool,
            test_frameworks=sorted(test_frameworks),
            package_roots=source_summary.package_roots,
            file_counts={
                "total_inspectable_files": len(paths),
                "java_main_files": source_summary.java_main_count,
                "java_test_files": source_summary.java_test_count,
                "java_files_inspected": source_summary.java_files_inspected,
                "inspection_truncated": int(source_summary.inspection_truncated),
                "sql_migration_files": source_summary.sql_migration_count,
            },
            recommended_exclusions=recommended_exclusions,
        )


def _build_recommended_exclusions(
    *,
    build_system: str,
    manifests: list[str],
    frameworks: set[str],
    migration_dirs: set[str],
    security_config_paths: list[str],
) -> list[str]:
    exclusions: list[str] = []
    if build_system == "maven":
        exclusions.append("target/**")
    else:
        exclusions.append("build/**")
    exclusions.extend(["**/generated/**", "**/generated-sources/**"])

    for mdir in sorted(migration_dirs):
        exclusions.append(f"{mdir}/**")
    if "Flyway" in frameworks and not migration_dirs:
        exclusions.append("src/main/resources/db/migration/**")

    for manifest in manifests:
        exclusions.append(manifest)
    for sec_path in security_config_paths:
        exclusions.append(sec_path)
    return _dedupe_preserve_order(exclusions)


class JavaAnalyzerAdapter:
    """AnalyzerAdapter implementation bridging SandboxAdapter into JavaReconnaissanceAnalyzer."""

    language: str = "Java"

    def __init__(self) -> None:
        self._recon = JavaReconnaissanceAnalyzer()

    async def build_profile(
        self,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        commit_sha: str,
        default_branch: str,
    ) -> RepoProfile:
        reader = SandboxContentReader(sandbox_id=sandbox_id, sandbox=sandbox)
        return await self._recon.build_profile_from_reader(
            reader,
            commit_sha=commit_sha,
            default_branch=default_branch,
        )

    async def analyze_with_details(
        self,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        profile: RepoProfile,
        exclusion_patterns: list[str],
        *,
        min_line_coverage: float = 0.40,
        min_branch_coverage: float = 0.30,
        run_maven_tools: bool = True,
    ) -> AnalysisBatchResult:
        """Execute deterministic Java analyzers inside SandboxAdapter and normalize findings."""
        reader = SandboxContentReader(sandbox_id=sandbox_id, sandbox=sandbox)
        tree_paths = await reader.list_files()
        known_files = set(tree_paths)

        all_raw: list[NormalizedFinding] = []
        outcomes: list[AnalyzerExecutionOutcome] = []
        coverage: CoverageMetrics | None = None

        # 1. Deterministic structural checks over non-excluded safe main Java sources
        java_sources: dict[str, str] = {}
        for path in tree_paths:
            if (
                path.endswith(".java")
                and "src/test/" not in path
                and not is_excluded_path(path, exclusion_patterns)
            ):
                if len(java_sources) >= _MAX_JAVA_FILES_INSPECT:
                    break
                try:
                    java_sources[path] = await reader.read_file(path)
                except CaretakerError:
                    continue

        try:
            struct_checker = JavaStructuralChecks()
            struct_findings = struct_checker.analyze_sources(java_sources, known_files=known_files)
            outcomes.append(
                AnalyzerExecutionOutcome(
                    tool=struct_checker.name,
                    status=AnalyzerToolStatus.PASSED,
                    exit_code=0,
                    findings_count=len(struct_findings),
                )
            )
            all_raw.extend(struct_findings)
        except (CaretakerError, OSError, RuntimeError, ValueError) as exc:
            outcomes.append(
                AnalyzerExecutionOutcome(
                    tool="java_structural",
                    status=AnalyzerToolStatus.FAILED,
                    error_message=f"Structural check error: {type(exc).__name__}",
                )
            )

        # 2. Isolated offline Maven static analyzers & JaCoCo coverage
        if run_maven_tools and profile.build_system == "maven":
            sb_outcome, sb_findings = await SpotBugsAnalyzer().run_with_findings(
                sandbox_id=sandbox_id,
                sandbox=sandbox,
                known_files=known_files,
                build_system=profile.build_system,
            )
            outcomes.append(sb_outcome)
            all_raw.extend(sb_findings)

            pmd_outcome, pmd_findings = await PMDAnalyzer().run_with_findings(
                sandbox_id=sandbox_id,
                sandbox=sandbox,
                known_files=known_files,
                build_system=profile.build_system,
            )
            outcomes.append(pmd_outcome)
            all_raw.extend(pmd_findings)

            cs_outcome, cs_findings = await CheckstyleAnalyzer().run_with_findings(
                sandbox_id=sandbox_id,
                sandbox=sandbox,
                known_files=known_files,
                build_system=profile.build_system,
            )
            outcomes.append(cs_outcome)
            all_raw.extend(cs_findings)

            jc_outcome, coverage, jc_findings = await JaCoCoAnalyzer().run_with_coverage(
                sandbox_id=sandbox_id,
                sandbox=sandbox,
                known_files=known_files,
                build_system=profile.build_system,
                min_line_coverage=min_line_coverage,
                min_branch_coverage=min_branch_coverage,
            )
            outcomes.append(jc_outcome)
            all_raw.extend(jc_findings)

        # 3. Path validation and exclusion filtering across all analyzer outputs
        filtered: list[NormalizedFinding] = []
        for item in all_raw:
            safe_path = normalize_analyzer_file_path(item.file_path, known_files=known_files)
            if safe_path is None or is_excluded_path(safe_path, exclusion_patterns):
                continue
            filtered.append(item.model_copy(update={"file_path": safe_path}))

        deduped = deduplicate_findings(filtered)
        return AnalysisBatchResult(
            findings=deduped,
            outcomes=outcomes,
            coverage=coverage,
            raw_finding_count=len(filtered),
            deduplicated_count=len(deduped),
        )

    async def analyze(
        self,
        sandbox_id: str,
        sandbox: SandboxAdapter,
        profile: RepoProfile,
        exclusion_patterns: list[str],
    ) -> list[NormalizedFinding]:
        batch = await self.analyze_with_details(
            sandbox_id=sandbox_id,
            sandbox=sandbox,
            profile=profile,
            exclusion_patterns=exclusion_patterns,
        )
        return batch.findings
