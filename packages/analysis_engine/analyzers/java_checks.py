"""Deterministic lightweight Java structural checks for gaps unflagged by defaults."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from packages.analysis_engine.analyzers.base import confidence_bucket_for
from packages.analysis_engine.paths import normalize_analyzer_file_path
from packages.domain.enums import FindingCategory, RiskTier, Severity
from packages.domain.schemas import NormalizedFinding

_METHOD_SIG_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*(?:(public|protected|private)\s+)?"
    r"(?:(?:static|final|synchronized|abstract|default)\s+)*"
    r"([A-Za-z_][\w<>, ?\[\]]*)\s+([a-z_]\w*)\s*\(([^)]*)\)\s*(?:throws\s+[^{]+)?\{"
)

_INT_DIV_MULT_RE = re.compile(
    r"\(\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*\(\))?)\s*/\s*(\d{2,}|[A-Za-z_]\w*)\s*\)\s*\*"
)
_NESTING_KEYWORD_RE = re.compile(r"\b(?:if|else\s+if|for|while|switch|try|catch)\b")
_NULL_GUARD_RE = re.compile(r"!=\s*null|==\s*null|Objects\.requireNonNull|Optional\.ofNullable")
_NULLABLE_ASSIGN_RE = re.compile(
    r"(?:String|PaymentMethod|Object|[A-Z]\w*)\s+([a-z_]\w*)\s*=\s*"
    r"([A-Za-z_]\w*\.get[A-Z]\w*\(\)|[A-Za-z_]\w*\.find\w*\([^)]*\)|[^;]*\.orElse\(null\))"
)
_DIRECT_GETTER_DEREF_RE = re.compile(
    r"\b([a-z_]\w*\.(get[A-Z]\w*)\(\))\."
    r"(startsWith|endsWith|length|isEmpty|isBlank|trim|equals|toLowerCase|toUpperCase)\("
)
_NULLABLE_GETTER_HINTS = ("paymentmethod", "promo", "coupon", "discount", "token", "externalid")


@dataclass(frozen=True)
class _ParsedMethod:
    file_path: str
    visibility: str
    name: str
    params: str
    start_line: int
    end_line: int
    lines: list[str]


def _extract_methods(file_path: str, source: str) -> list[_ParsedMethod]:
    raw_lines = source.splitlines()
    methods: list[_ParsedMethod] = []
    idx = 0
    total = len(raw_lines)
    while idx < total:
        line = raw_lines[idx]
        if line.lstrip().startswith("@"):
            idx += 1
            continue
        sig_end = idx
        candidate = line
        m = _METHOD_SIG_RE.match(candidate)
        # Support multi-line method parameter signatures ending with ") {"
        if m is None and "(" in line and "{" not in line and ";" not in line:
            acc = [line.strip()]
            look = idx
            while look + 1 < total and (look - idx) < 10:
                look += 1
                next_line = raw_lines[look].strip()
                acc.append(next_line)
                joined = " ".join(acc)
                if "{" in next_line:
                    m = _METHOD_SIG_RE.match(joined)
                    sig_end = look
                    break
                if ";" in next_line:
                    break
        if not m:
            idx += 1
            continue
        visibility = m.group(1) or "package"
        name = m.group(3)
        if name in {"if", "for", "while", "switch", "catch", "synchronized"}:
            idx += 1
            continue
        sig_text = " ".join(raw_lines[idx : sig_end + 1])
        depth = sig_text.count("{") - sig_text.count("}")
        end_idx = sig_end
        while depth > 0 and end_idx + 1 < total:
            end_idx += 1
            cur = raw_lines[end_idx]
            depth += cur.count("{") - cur.count("}")
        methods.append(
            _ParsedMethod(
                file_path=file_path,
                visibility=visibility,
                name=name,
                params=m.group(4).strip(),
                start_line=idx + 1,
                end_line=end_idx + 1,
                lines=raw_lines[idx : end_idx + 1],
            )
        )
        idx = end_idx + 1
    return methods


def _normalize_statement_line(line: str) -> str:
    stripped = line.split("//", 1)[0].strip()
    if not stripped or stripped in {"{", "}"}:
        return ""
    # Replace variable identifiers in common pricing/tax calculations softly so duplicated
    # formula sequences remain comparable without matching completely unrelated boilerplate.
    norm = re.sub(r"\b\d+(?:\.\d+)?[LlFfDd]?\b", "NUM", stripped)
    norm = re.sub(r"\b(?:long|int|double|BigDecimal|var)\s+[a-z_]\w*", "TY VAR", norm)
    return re.sub(r"\s+", " ", norm)


class JavaStructuralChecks:
    """Deterministic pattern and structural checks over safe repository Java sources."""

    name = "java_structural"

    def analyze_sources(
        self,
        sources: dict[str, str],
        *,
        known_files: set[str] | None = None,
    ) -> list[NormalizedFinding]:
        findings: list[NormalizedFinding] = []
        all_methods: list[_ParsedMethod] = []

        for raw_path in sorted(sources):
            safe_path = normalize_analyzer_file_path(raw_path, known_files=known_files)
            if safe_path is None or not safe_path.endswith(".java") or "src/test/" in safe_path:
                continue
            source = sources[raw_path]
            methods = _extract_methods(safe_path, source)
            all_methods.extend(methods)

            findings.extend(self._check_unused_private_methods(safe_path, source, methods))
            for method in methods:
                findings.extend(self._check_integer_division(method))
                findings.extend(self._check_deep_nesting(method))
                findings.extend(self._check_unguarded_nullable_deref(method))

        findings.extend(self._check_duplicate_logic(all_methods))
        return findings

    def _check_unused_private_methods(
        self, file_path: str, source: str, methods: list[_ParsedMethod]
    ) -> list[NormalizedFinding]:
        out: list[NormalizedFinding] = []
        skip_names = {"readObject", "writeObject", "readResolve", "writeReplace"}
        for m in methods:
            if m.visibility != "private" or m.name in skip_names:
                continue
            # Count call sites outside its declaration line
            call_pattern = re.compile(rf"(?:\b{re.escape(m.name)}\s*\(|::{re.escape(m.name)}\b)")
            matches = [
                i + 1
                for i, line in enumerate(source.splitlines())
                if (i + 1) != m.start_line and call_pattern.search(line)
            ]
            if not matches:
                out.append(
                    NormalizedFinding(
                        rule_id="JAVA_STRUCT:UNUSED_PRIVATE_METHOD",
                        category=FindingCategory.CODE_QUALITY,
                        title=f"Dead private helper method '{m.name}'",
                        description=(
                            f"Private method '{m.name}' in {file_path}:{m.start_line} has zero "
                            "call sites inside its declaring class."
                        ),
                        file_path=file_path,
                        start_line=m.start_line,
                        end_line=m.end_line,
                        severity=Severity.LOW,
                        confidence=0.92,
                        confidence_bucket=confidence_bucket_for(0.92),
                        evidence={
                            "tool": self.name,
                            "symbol": m.name,
                            "line_count": m.end_line - m.start_line + 1,
                        },
                        recommended_remediation=(
                            f"Remove unused private helper '{m.name}' or wire it into the "
                            "shared calculation path."
                        ),
                        risk_tier=RiskTier.LOW,
                        detection_source=self.name,
                    )
                )
        return out

    def _check_integer_division(self, method: _ParsedMethod) -> list[NormalizedFinding]:
        out: list[NormalizedFinding] = []
        for offset, line in enumerate(method.lines):
            code = line.split("//", 1)[0]
            if "double" in code.lower() and (".0" in code or "(double)" in code):
                pass
            match = _INT_DIV_MULT_RE.search(code)
            if not match:
                continue
            denom = match.group(2)
            # Flag parenthesized integer division feeding multiplication
            if denom.isdigit() or "days" in match.group(1).lower() or "count" in denom.lower():
                lineno = method.start_line + offset
                out.append(
                    NormalizedFinding(
                        rule_id="JAVA_STRUCT:INT_DIVISION_TRUNCATION",
                        category=FindingCategory.RELIABILITY,
                        title=f"Integer division truncation in '{method.name}'",
                        description=(
                            f"Expression '({match.group(1)} / {denom}) * ...' at "
                            f"{method.file_path}:{lineno} performs truncating integer division "
                            "before scaling, silently dropping fractional value to 0 when "
                            "numerator < denominator."
                        ),
                        file_path=method.file_path,
                        start_line=lineno,
                        end_line=lineno,
                        severity=Severity.MEDIUM,
                        confidence=0.88,
                        confidence_bucket=confidence_bucket_for(0.88),
                        evidence={
                            "tool": self.name,
                            "method": method.name,
                            "expression": match.group(0),
                        },
                        recommended_remediation=(
                            "Perform floating-point or BigDecimal arithmetic (e.g. cast numerator "
                            "to double and use Math.round) or multiply before dividing."
                        ),
                        risk_tier=RiskTier.MEDIUM,
                        detection_source=self.name,
                    )
                )
        return out

    def _check_deep_nesting(self, method: _ParsedMethod) -> list[NormalizedFinding]:
        body_lines = method.lines[1:-1] if len(method.lines) > 2 else method.lines
        executable = [
            ln.split("//", 1)[0].strip()
            for ln in body_lines
            if ln.split("//", 1)[0].strip() not in {"", "{", "}"}
        ]
        max_depth = 0
        cur_depth = 0
        branch_count = 0
        for line in body_lines:
            stripped = line.split("//", 1)[0].strip()
            if not stripped:
                continue
            branch_count += len(_NESTING_KEYWORD_RE.findall(stripped))
            cur_depth += stripped.count("{")
            max_depth = max(max_depth, cur_depth)
            cur_depth = max(0, cur_depth - stripped.count("}"))

        if max_depth < 4 and len(executable) < 45:
            return []

        return [
            NormalizedFinding(
                rule_id="JAVA_STRUCT:COMPLEX_NESTED_METHOD",
                category=FindingCategory.CODE_QUALITY,
                title=f"Overly complex deeply nested method '{method.name}'",
                description=(
                    f"Method '{method.name}' in {method.file_path}:{method.start_line} has "
                    f"control nesting depth {max_depth}, {branch_count} control branches, and "
                    f"{len(executable)} non-empty statements."
                ),
                file_path=method.file_path,
                start_line=method.start_line,
                end_line=method.end_line,
                severity=Severity.MEDIUM,
                confidence=0.86,
                confidence_bucket=confidence_bucket_for(0.86),
                evidence={
                    "tool": self.name,
                    "method": method.name,
                    "max_nesting_depth": max_depth,
                    "branch_count": branch_count,
                    "statement_lines": len(executable),
                },
                recommended_remediation=(
                    f"Decompose '{method.name}' into small single-purpose private or helper "
                    "methods with guard clauses and early returns."
                ),
                risk_tier=RiskTier.LOW,
                detection_source=self.name,
            )
        ]

    def _check_unguarded_nullable_deref(self, method: _ParsedMethod) -> list[NormalizedFinding]:
        out: list[NormalizedFinding] = []
        body_text = "\n".join(method.lines)
        has_any_guard_for: set[str] = set()

        for line in method.lines:
            for m in _NULL_GUARD_RE.finditer(line):
                # Record guarded tokens appearing on the same line
                for tok in re.findall(r"\b[a-z_]\w+\b", line):
                    has_any_guard_for.add(tok.lower())
                if m.group(0):
                    pass

        for offset, line in enumerate(method.lines):
            code = line.split("//", 1)[0]
            deref = _DIRECT_GETTER_DEREF_RE.search(code)
            if deref:
                getter = deref.group(2).lower()
                if any(hint in getter for hint in _NULLABLE_GETTER_HINTS):
                    if f"{deref.group(1)} == null" not in body_text and (
                        f"{deref.group(1)} != null" not in body_text
                    ):
                        lineno = method.start_line + offset
                        out.append(
                            NormalizedFinding(
                                rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
                                category=FindingCategory.RELIABILITY,
                                title=(
                                    f"Potential NullPointerException dereferencing {deref.group(1)}"
                                ),
                                description=(
                                    f"Direct dereference of '{deref.group(1)}.{deref.group(3)}()' "
                                    f"in '{method.name}' at {method.file_path}:{lineno} without an "
                                    "explicit null check."
                                ),
                                file_path=method.file_path,
                                start_line=lineno,
                                end_line=lineno,
                                severity=Severity.HIGH,
                                confidence=0.84,
                                confidence_bucket=confidence_bucket_for(0.84),
                                evidence={
                                    "tool": self.name,
                                    "method": method.name,
                                    "expression": f"{deref.group(1)}.{deref.group(3)}()",
                                },
                                recommended_remediation=(
                                    f"Guard '{deref.group(1)}' for null/blank before calling "
                                    f".{deref.group(3)}()."
                                ),
                                risk_tier=RiskTier.MEDIUM,
                                detection_source=self.name,
                            )
                        )

        nullable_vars: dict[str, int] = {}
        for offset, line in enumerate(method.lines):
            code = line.split("//", 1)[0]
            assign = _NULLABLE_ASSIGN_RE.search(code)
            if assign:
                var_name = assign.group(1)
                if "orElse(null)" in code or any(
                    h in assign.group(2).lower() for h in _NULLABLE_GETTER_HINTS
                ):
                    nullable_vars[var_name] = method.start_line + offset
            for var_name in list(nullable_vars):
                if _NULL_GUARD_RE.search(code) and var_name in code:
                    nullable_vars.pop(var_name, None)
                    continue
                if re.search(
                    rf"\b{re.escape(var_name)}\.(?:startsWith|equals|length|trim)\(", code
                ):
                    lineno = method.start_line + offset
                    out.append(
                        NormalizedFinding(
                            rule_id="JAVA_STRUCT:UNGUARDED_NULL_DEREF",
                            category=FindingCategory.RELIABILITY,
                            title=f"Nullable variable '{var_name}' dereferenced without null check",
                            description=(
                                f"Variable '{var_name}' in '{method.name}' at "
                                f"{method.file_path}:{lineno} may be null and is dereferenced "
                                "without an explicit null guard."
                            ),
                            file_path=method.file_path,
                            start_line=lineno,
                            end_line=lineno,
                            severity=Severity.HIGH,
                            confidence=0.82,
                            confidence_bucket=confidence_bucket_for(0.82),
                            evidence={
                                "tool": self.name,
                                "method": method.name,
                                "variable": var_name,
                            },
                            recommended_remediation=f"Validate '{var_name} != null' before use.",
                            risk_tier=RiskTier.MEDIUM,
                            detection_source=self.name,
                        )
                    )
                    nullable_vars.pop(var_name, None)
        return out

    def _check_duplicate_logic(self, methods: list[_ParsedMethod]) -> list[NormalizedFinding]:
        # Hash 4-line normalized windows across non-trivial business methods
        block_occurrences: dict[str, list[tuple[_ParsedMethod, int]]] = {}
        for m in methods:
            if m.name.startswith("get") or m.name.startswith("set") or len(m.lines) < 7:
                continue
            norm_lines: list[tuple[str, int]] = []
            for offset, raw in enumerate(m.lines[1:-1], start=1):
                norm = _normalize_statement_line(raw)
                if len(norm) >= 12 and not norm.startswith(("return ", "throw ", "logger.")):
                    norm_lines.append((norm, m.start_line + offset))
            if len(norm_lines) < 4:
                continue
            for idx in range(len(norm_lines) - 3):
                chunk = "\n".join(item[0] for item in norm_lines[idx : idx + 4])
                digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()[:16]
                occ = block_occurrences.setdefault(digest, [])
                if not any(prev_m is m for prev_m, _ in occ):
                    occ.append((m, norm_lines[idx][1]))

        out: list[NormalizedFinding] = []
        seen_method_pairs: set[tuple[str, str]] = set()
        for occ in block_occurrences.values():
            if len(occ) < 2:
                continue
            primary_m, primary_line = occ[0]
            peer_m, peer_line = occ[1]
            pair_key = tuple(
                sorted(
                    (
                        f"{primary_m.file_path}:{primary_m.name}",
                        f"{peer_m.file_path}:{peer_m.name}",
                    )
                )
            )
            if (pair_key[0], pair_key[1]) in seen_method_pairs:
                continue
            seen_method_pairs.add((pair_key[0], pair_key[1]))
            out.append(
                NormalizedFinding(
                    rule_id="JAVA_STRUCT:DUPLICATE_BUSINESS_LOGIC",
                    category=FindingCategory.CODE_QUALITY,
                    title=(
                        f"Duplicated calculation/logic between '{primary_m.name}' and "
                        f"'{peer_m.name}'"
                    ),
                    description=(
                        f"Method '{primary_m.name}' ({primary_m.file_path}:{primary_line}) "
                        f"contains duplicated multi-statement logic also found in '{peer_m.name}' "
                        f"({peer_m.file_path}:{peer_line})."
                    ),
                    file_path=primary_m.file_path,
                    start_line=primary_line,
                    end_line=min(primary_m.end_line, primary_line + 4),
                    severity=Severity.MEDIUM,
                    confidence=0.80,
                    confidence_bucket=confidence_bucket_for(0.80),
                    evidence={
                        "tool": self.name,
                        "primary_method": primary_m.name,
                        "duplicate_locations": [
                            f"{m.file_path}:{ln} ({m.name})" for m, ln in occ[:5]
                        ],
                    },
                    recommended_remediation=(
                        "Extract shared logic into a single cohesive helper or calculator "
                        "component and reuse it from both call sites."
                    ),
                    risk_tier=RiskTier.LOW,
                    detection_source=self.name,
                )
            )
        return out
