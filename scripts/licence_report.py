"""Check default dependencies and bundled assets. Report isolated dependencies separately."""

from __future__ import annotations

import argparse
import ast
import importlib.metadata as importlib_metadata
import json
import pathlib
import platform
import re
import sys
import tomllib
from collections import deque
from dataclasses import dataclass, field
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parents[1]
UV_LOCK = "uv.lock"
NPM_LOCK = "package-lock.json"
REGISTER = "docs/licensing/README.md"
ISOLATED_ENV_LOCK = "engines/basicpitch/uv.lock"
ISOLATED_ENV_NAME = "engines/basicpitch (isolated basic-pitch inference CLI)"

# Permissive allowlist. Weak copyleft is allowed but flagged.
ALLOWED_LICENCES = frozenset(
    {
        "MIT",
        "Apache-2.0",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "ISC",
        "0BSD",
        "Python-2.0",
        "Unlicense",
        "CC0-1.0",
        "CC0",
        "MPL-2.0",
    }
)
WEAK_COPYLEFT = frozenset({"MPL-2.0"})

# Explicit per-package exceptions, each documented in docs/licensing/README.md
# ("Machine-gate exceptions"). Key = package name, value = (SPDX id the
# exception covers, rationale). Anything else outside the allowlist fails.
EXCEPTIONS: dict[str, tuple[str, str]] = {
    "caniuse-lite": (
        "CC-BY-4.0",
        "browser-compat data tables (attribution-required, freely reusable); dev-only",
    ),
    "sax": (
        "BlueOak-1.0.0",
        "permissive, patent-friendly ISC successor by the sax maintainer; attribution retained",
    ),
    "pako": (
        "Zlib",
        "dual '(MIT AND Zlib)': both components are permissive; MIT notice retained",
    ),
    "numpy": (
        "Zlib",
        "composite 'BSD-3-Clause AND 0BSD AND MIT AND Zlib AND CC0-1.0': vendored parts",
    ),
}

# SPDX PSF-2.0 is the same PSF licence text as the allowlisted Python-2.0
# (typing-extensions declares PSF-2.0).

# Long-form licence spellings mapped to SPDX ids; anything else fails closed.
_ALIASES: dict[str, str] = {
    "psf-2.0": "Python-2.0",
    "mit license": "MIT",
    "apache license 2.0": "Apache-2.0",
    "apache-2": "Apache-2.0",
    "apache 2.0": "Apache-2.0",
    "bsd-3-clause license": "BSD-3-Clause",
    "bsd 3-clause": "BSD-3-Clause",
    "isc license": "ISC",
    "unlicense": "Unlicense",
    "the unlicense": "Unlicense",
    "python software foundation license": "Python-2.0",
    "zlib": "Zlib",
    "cc-by-4.0": "CC-BY-4.0",
    "blue-oak model license 1.0.0": "BlueOak-1.0.0",
    "cc0 1.0 universal": "CC0-1.0",
}

_CLASSIFIER_TO_SPDX = {
    "License :: OSI Approved :: MIT License": "MIT",
    "License :: OSI Approved :: Apache Software License": "Apache-2.0",
    "License :: OSI Approved :: Python Software Foundation License": "Python-2.0",
    "License :: OSI Approved :: Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "License :: OSI Approved :: ISC License (ISCL)": "ISC",
}

_VERSION_RE = re.compile(r"\d+(\.\d+)*")


class LicenceGateError(Exception):
    """Unparseable licence expression or marker — always a violation, never a skip."""


@dataclass(frozen=True)
class Violation:
    kind: str
    artefact: str
    detail: str

    def render(self) -> str:
        return f"{self.kind}: {self.artefact} — {self.detail}"


@dataclass
class MarkerEnv:
    """PEP 508 marker environment used to evaluate uv.lock edges.

    ``extra`` is always False: the gate covers the default dependency
    resolution only (dev group included, extras excluded).
    """

    python_full_version: str
    sys_platform: str
    platform_machine: str
    platform_python_implementation: str
    implementation_name: str

    @classmethod
    def from_running(cls) -> MarkerEnv:
        return cls(
            python_full_version=".".join(str(p) for p in sys.version_info[:3]),
            sys_platform=sys.platform,
            platform_machine=platform.machine(),
            platform_python_implementation=platform.python_implementation(),
            implementation_name=sys.implementation.name,
        )

    def variable(self, name: str) -> str:
        values = {
            "python_full_version": self.python_full_version,
            "sys_platform": self.sys_platform,
            "platform_machine": self.platform_machine,
            "platform_python_implementation": self.platform_python_implementation,
            "implementation_name": self.implementation_name,
        }
        try:
            return values[name]
        except KeyError as exc:
            raise LicenceGateError(f"unknown marker variable: {name!r}") from exc


@dataclass(frozen=True)
class RegisterRow:
    artefact: str
    kind: str
    source: str
    checksum: str
    licence: str
    distribution: str
    production: str


@dataclass
class Report:
    violations: list[Violation] = field(default_factory=list)
    python_packages: list[dict[str, Any]] = field(default_factory=list)
    npm_packages: list[dict[str, Any]] = field(default_factory=list)
    register_rows: list[RegisterRow] = field(default_factory=list)
    register_checks: list[str] = field(default_factory=list)
    isolated_env_packages: list[dict[str, Any]] = field(default_factory=list)
    weak_copyleft: list[str] = field(default_factory=list)
    exceptions_used: list[str] = field(default_factory=list)

    def add(self, kind: str, artefact: str, detail: str) -> None:
        self.violations.append(Violation(kind, artefact, detail))


# ---------------------------------------------------------------------------
# PEP 508 marker evaluation (subset used by uv.lock; unknown syntax fails closed)
# ---------------------------------------------------------------------------


def _version_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in value.split("."))


def _marker_compare(left: str, op: str, right: str) -> bool:
    if _VERSION_RE.fullmatch(left) and _VERSION_RE.fullmatch(right):
        key_left: Any = _version_key(left)
        key_right: Any = _version_key(right)
    else:
        key_left, key_right = left, right
    if op == "==":
        return key_left == key_right
    if op == "!=":
        return key_left != key_right
    if op == "<":
        return key_left < key_right
    if op == "<=":
        return key_left <= key_right
    if op == ">":
        return key_left > key_right
    return key_left >= key_right  # ">="


def _marker_value(node: ast.AST, env: MarkerEnv) -> str:
    if isinstance(node, ast.Constant):
        return str(node.value).strip().strip("'\"")
    if isinstance(node, ast.Name):
        if node.id == "extra":
            return ""  # the default resolution has no extras
        return env.variable(node.id)
    raise LicenceGateError(f"unsupported marker operand: {type(node).__name__}")


def _eval_marker_node(node: ast.AST, env: MarkerEnv) -> bool:
    if isinstance(node, ast.Expression):
        return _eval_marker_node(node.body, env)
    if isinstance(node, ast.BoolOp):
        results = [_eval_marker_node(v, env) for v in node.values]
        return all(results) if isinstance(node.op, ast.And) else any(results)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return not _eval_marker_node(node.operand, env)
    if isinstance(node, ast.Name):
        return bool(_marker_value(node, env))
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.Compare):
        left = _marker_value(node.left, env)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            op_str = {
                ast.Eq: "==",
                ast.NotEq: "!=",
                ast.Lt: "<",
                ast.LtE: "<=",
                ast.Gt: ">",
                ast.GtE: ">=",
            }.get(type(op))
            if op_str is None:
                raise LicenceGateError(f"unsupported marker comparator: {type(op).__name__}")
            if not _marker_compare(left, op_str, _marker_value(comparator, env)):
                return False
            left = _marker_value(comparator, env)
        return True
    raise LicenceGateError(f"unsupported marker syntax: {type(node).__name__}")


def evaluate_marker(expr: str, env: MarkerEnv) -> bool:
    """Evaluate a uv.lock dependency marker; syntax errors fail closed."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise LicenceGateError(f"unparseable marker {expr!r}: {exc}") from exc
    return _eval_marker_node(tree, env)


# ---------------------------------------------------------------------------
# Licence expression evaluation (SPDX-ish subset; unknown syntax fails closed)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Verdict:
    allowed: bool
    weak_copyleft: bool
    failed_token: str | None = None
    via_exception: bool = False


def _licence_verdict(
    package: str, token: str, exceptions: dict[str, tuple[str, str]]
) -> _Verdict:
    spdx = _ALIASES.get(token.lower(), token)
    if spdx in ALLOWED_LICENCES:
        return _Verdict(allowed=True, weak_copyleft=spdx in WEAK_COPYLEFT)
    exception = exceptions.get(package)
    if exception is not None and spdx == exception[0]:
        return _Verdict(allowed=True, weak_copyleft=False, via_exception=True)
    return _Verdict(allowed=False, weak_copyleft=False, failed_token=spdx)


class _LicenceParser:
    """Recursive descent: 'ATOM (and ATOM)* (or ...)*' with parentheses."""

    def __init__(
        self,
        package: str,
        tokens: list[str],
        exceptions: dict[str, tuple[str, str]],
    ):
        self._package = package
        self._tokens = tokens
        self._pos = 0
        self._exceptions = exceptions

    def parse(self) -> _Verdict:
        verdict = self._parse_or()
        if self._pos != len(self._tokens):
            raise LicenceGateError("trailing licence-expression tokens")
        return verdict

    def _peek(self) -> str | None:
        return self._tokens[self._pos] if self._pos < len(self._tokens) else None

    def _next(self) -> str:
        token = self._peek()
        if token is None:
            raise LicenceGateError("unexpected end of licence expression")
        self._pos += 1
        return token

    def _parse_or(self) -> _Verdict:
        results = [self._parse_and()]
        while (tok := self._peek()) is not None and tok.lower() == "or":
            self._next()
            results.append(self._parse_and())
        allowed = [v for v in results if v.allowed]
        if allowed:
            return allowed[0]
        failed = [v for v in results if v.failed_token]
        return _Verdict(
            allowed=False,
            weak_copyleft=False,
            failed_token=failed[0].failed_token if failed else None,
        )

    def _parse_and(self) -> _Verdict:
        parts = [self._parse_atom()]
        while (tok := self._peek()) is not None and tok.lower() == "and":
            self._next()
            parts.append(self._parse_atom())
        if all(v.allowed for v in parts):
            return _Verdict(
                allowed=True,
                weak_copyleft=any(v.weak_copyleft for v in parts),
                via_exception=any(v.via_exception for v in parts),
            )
        token = next(
            (v.failed_token for v in parts if not v.allowed and v.failed_token), None
        )
        return _Verdict(allowed=False, weak_copyleft=False, failed_token=token)

    def _parse_atom(self) -> _Verdict:
        token = self._next()
        if token == "(":
            verdict = self._parse_or()
            if self._next() != ")":
                raise LicenceGateError("unbalanced parentheses in licence expression")
            return verdict
        if token.lower() in ("and", "or") or token == ")":
            raise LicenceGateError(f"unexpected token {token!r} in licence expression")
        return _licence_verdict(self._package, token, self._exceptions)


def check_licence(
    package: str,
    expression: str,
    exceptions: dict[str, tuple[str, str]] | None = None,
) -> _Verdict:
    """Evaluate one licence string against the allowlist + package exceptions."""
    # Multi-word long forms ("Apache 2.0", "MIT License") never tokenize into
    # a single atom, so match the whole expression against the alias map first.
    whole = _ALIASES.get(expression.strip().lower())
    if whole is not None:
        expression = whole
    tokens = re.findall(r"\(|\)|[^\s()]+", expression)
    if not tokens:
        raise LicenceGateError("empty licence expression")
    return _LicenceParser(
        package, tokens, exceptions if exceptions is not None else EXCEPTIONS
    ).parse()


# ---------------------------------------------------------------------------
# Python side: uv.lock default-resolution closure + installed metadata
# ---------------------------------------------------------------------------


def _entry_matches_env(entry: dict[str, Any], env: MarkerEnv) -> bool:
    markers = entry.get("resolution-markers")
    if not markers:
        return True
    return any(evaluate_marker(m, env) for m in markers)


def python_default_closure(
    lock: dict[str, Any], env: MarkerEnv
) -> tuple[dict[str, list[str]], dict[str, Any]]:
    """BFS the default dependency closure (runtime + dev group, no extras).

    Returns (name -> locked versions, root package entry).
    """
    packages = lock.get("package", [])
    roots = [p for p in packages if p.get("source", {}).get("editable") is not None]
    if len(roots) != 1:
        raise LicenceGateError(
            f"expected exactly one editable root package, found {len(roots)}"
        )
    root = roots[0]
    by_name: dict[str, list[dict[str, Any]]] = {}
    for pkg in packages:
        by_name.setdefault(pkg["name"], []).append(pkg)

    def edges_of(name: str) -> list[str]:
        edges: list[str] = []
        for entry in by_name.get(name, []):
            if not _entry_matches_env(entry, env):
                continue
            for dep in entry.get("dependencies", []):
                marker = dep.get("marker")
                if marker is None or evaluate_marker(marker, env):
                    edges.append(dep["name"])
        return edges

    # tomllib flattens [package.dev-dependencies] inside [[package]] to a
    # top-level key of the entry.
    dev_deps = root.get("dev-dependencies", {}).get("dev", [])
    frontier: deque[str] = deque(d["name"] for d in root.get("dependencies", []))
    frontier.extend(d["name"] for d in dev_deps)
    seen: set[str] = set(frontier)
    while frontier:
        name = frontier.popleft()
        for dep in edges_of(name):
            if dep not in seen:
                seen.add(dep)
                frontier.append(dep)
    versions = {
        name: sorted(
            e["version"]
            for e in by_name.get(name, [])
            if _entry_matches_env(e, env)
        )
        for name in sorted(seen)
    }
    return versions, root


def _python_licence_expr(name: str) -> str | None:
    """Licence string from installed distribution metadata, or None (fail closed)."""
    try:
        dist = importlib_metadata.distribution(name)
    except importlib_metadata.PackageNotFoundError:
        return None
    metadata = dist.metadata
    expression = metadata.get("License-Expression")
    if expression:
        return expression.strip()
    licence = metadata.get("License")
    if licence and "\n" not in licence and len(licence) <= 100:
        return licence.strip()
    for classifier in metadata.get_all("Classifier") or []:
        mapped = _CLASSIFIER_TO_SPDX.get(classifier)
        if mapped:
            return mapped
    return None


def _record_licence_verdict(
    report: Report, package: str, expression: str, verdict: _Verdict
) -> str:
    if verdict.allowed:
        if verdict.weak_copyleft:
            report.weak_copyleft.append(package)
            return "allowed-weak-copyleft"
        if verdict.via_exception:
            report.exceptions_used.append(package)
        return "allowed"
    report.add(
        "licence-not-allowed",
        package,
        f"licence {expression!r} (component {verdict.failed_token!r}) is not in the "
        "permissive allowlist and has no register exception",
    )
    return "violation"


def check_python_closure(
    report: Report, lock: dict[str, Any], env: MarkerEnv
) -> dict[str, list[str]]:
    closure, _ = python_default_closure(lock, env)
    for name, versions in closure.items():
        expression = _python_licence_expr(name)
        record: dict[str, Any] = {
            "name": name,
            "versionsLocked": versions,
            "licence": expression,
            "source": "importlib.metadata",
            "status": "unchecked",
        }
        if expression is None:
            report.add(
                "licence-unavailable",
                f"python:{name}",
                "no licence metadata in the installed environment; run `uv sync --dev` "
                "so importlib.metadata can read it",
            )
        else:
            try:
                verdict = check_licence(name, expression)
            except LicenceGateError as exc:
                report.add(
                    "licence-parse-error",
                    f"python:{name}",
                    f"{expression!r}: {exc}",
                )
            else:
                record["status"] = _record_licence_verdict(
                    report, f"python:{name}", expression, verdict
                )
        report.python_packages.append(record)
    return closure


# ---------------------------------------------------------------------------
# NPM side: package-lock.json
# ---------------------------------------------------------------------------


def check_npm_lock(report: Report, lock: dict[str, Any]) -> None:
    for path, entry in lock.get("packages", {}).items():
        # Workspace roots and workspace link entries carry no licence by
        # design; anything else without a registry-resolved URL fails closed.
        is_workspace = (
            path == ""
            or path.startswith("apps/")
            or "@sheethappens/" in path
            or bool(entry.get("link"))
        )
        if is_workspace:
            continue
        resolved = str(entry.get("resolved", ""))
        if not resolved.startswith(("http", "git")):
            report.add(
                "npm-unknown-origin",
                f"npm:{path}",
                "third-party entry without a registry-resolved URL",
            )
            continue
        name = entry.get("name") or path.split("node_modules/")[-1]
        expression = entry.get("license")
        record: dict[str, Any] = {
            "name": name,
            "path": path,
            "version": entry.get("version"),
            "dev": bool(entry.get("dev")),
            "licence": expression,
            "source": "package-lock.json",
            "status": "unchecked",
        }
        if not expression:
            report.add(
                "licence-unavailable",
                f"npm:{name}",
                "no license field in package-lock.json",
            )
        else:
            try:
                verdict = check_licence(name, expression)
            except LicenceGateError as exc:
                report.add(
                    "licence-parse-error",
                    f"npm:{name}",
                    f"{expression!r}: {exc}",
                )
            else:
                record["status"] = _record_licence_verdict(
                    report, f"npm:{name}", expression, verdict
                )
        report.npm_packages.append(record)


# ---------------------------------------------------------------------------
# Register: the manual source of truth for non-code artefacts
# ---------------------------------------------------------------------------


def parse_register_rows(text: str) -> list[RegisterRow]:
    """Parse the 7-column markdown register table; malformed rows fail closed."""
    section = re.search(r"^## Register\s*$", text, flags=re.MULTILINE)
    if section is None:
        raise LicenceGateError("register README has no '## Register' section")
    rows: list[RegisterRow] = []
    for line in text[section.end() :].splitlines():
        if line.startswith("#"):
            break  # the register table ends at the next section of any level
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if all(re.fullmatch(r"-{2,}", c) for c in cells if c):
            continue  # separator row
        if cells and cells[0].lower() == "artefact":
            continue  # header row
        if len(cells) != 7:
            raise LicenceGateError(
                f"register row must have 7 columns, got {len(cells)}: {line[:120]}"
            )
        rows.append(RegisterRow(*cells))
    if not rows:
        raise LicenceGateError("register table is empty")
    return rows


def check_register(report: Report, text: str, project_root: pathlib.Path) -> None:
    rows = parse_register_rows(text)
    report.register_rows = rows

    def require_token(token: str, why: str) -> None:
        if not any(token in row.artefact for row in rows):
            report.add(
                "register-missing",
                token,
                f"known artefact class without a register row: {why}",
            )
        else:
            report.register_checks.append(f"ok: {token}")

    # Shipped font files (any app) must have a register row each.
    for font in sorted(project_root.glob("apps/*/public/fonts/*")):
        if font.is_file():
            require_token(font.name, "font file shipped under apps/*/public/fonts")

    for sound in sorted(project_root.glob("apps/*/public/soundfonts/*")):
        if sound.is_file():
            require_token(sound.name, "sound asset shipped under apps/*/public/soundfonts")

    # GPL-isolated container packages.
    if (project_root / "deploy/exporter.Dockerfile").is_file():
        require_token("musescore3", "isolated MuseScore container package")
        require_token("Leland", "MuseScore default music font")

    require_token("basic-pitch icassp-2022", "basic-pitch model weights")

    # Register-documented gate exceptions must stay documented.
    for name, (spdx, _rationale) in EXCEPTIONS.items():
        if name not in text:
            report.add(
                "register-missing",
                f"exception:{name}",
                f"{name} ({spdx}) is allowlisted via EXCEPTIONS but no longer documented "
                "in docs/licensing/README.md",
            )


def check_isolated_env(report: Report, root: pathlib.Path) -> None:
    """Require a licence review when a locked inference dependency changes."""
    lock = tomllib.loads((root / ISOLATED_ENV_LOCK).read_text(encoding="utf-8"))
    inventory = root / "docs/licensing/basic-pitch.json"
    reviewed = json.loads(inventory.read_text(encoding="utf-8"))
    for package in lock["package"]:
        if "editable" in package["source"]:
            continue
        name, version = package["name"], package["version"]
        entry = reviewed.get(name, {})
        licence = entry.get("licence")
        if entry.get("version") != version or not licence:
            report.add("review-required", name, f"Review {name} {version} in {inventory.name}")
        report.isolated_env_packages.append(
            {"name": name, "versions": [version], "licence": licence}
        )


# Report assembly and output
# ---------------------------------------------------------------------------


def build_report(project_root: pathlib.Path, env: MarkerEnv) -> Report:
    report = Report()
    lock = tomllib.loads((project_root / UV_LOCK).read_text(encoding="utf-8"))
    check_python_closure(report, lock, env)
    npm_lock = json.loads((project_root / NPM_LOCK).read_text(encoding="utf-8"))
    check_npm_lock(report, npm_lock)
    check_register(report, (project_root / REGISTER).read_text(encoding="utf-8"), project_root)
    check_isolated_env(report, project_root)
    return report


def render_notice(report: Report, project_root: pathlib.Path) -> str:
    lines: list[str] = []
    add = lines.append
    add("# NOTICE")
    add("")
    add("Generated by `scripts/licence_report.py` (fail-closed gate).")
    add("Source of truth for declared licences per artefact class:")
    add("`docs/licensing/README.md`. Third-party package licences come from")
    add("`uv sync`-installed metadata and `package-lock.json`.")
    add("")
    add("## Python dependencies (default resolution, incl. dev group)")
    add("")
    add("| Package | Locked versions | Licence | Status |")
    add("|---|---|---|---|")
    for pkg in report.python_packages:
        add(
            f"| {pkg['name']} | {', '.join(pkg['versionsLocked'])} | "
            f"{pkg['licence']} | {pkg['status']} |"
        )
    add("")
    add("## NPM dependencies")
    add("")
    add("| Package | Version | Licence | Dev | Status |")
    add("|---|---|---|---|---|")
    for pkg in report.npm_packages:
        add(
            f"| {pkg['name']} | {pkg['version']} | {pkg['licence']} | "
            f"{'yes' if pkg['dev'] else 'no'} | {pkg['status']} |"
        )
    add("")
    add("## Non-code artefacts (from the licensing register)")
    add("")
    add("| Artefact | Kind | Licence | Distribution | Production |")
    add("|---|---|---|---|---|")
    for row in report.register_rows:
        add(
            f"| {row.artefact} | {row.kind} | {row.licence} | {row.distribution} | "
            f"{row.production} |"
        )
    add("")
    if report.weak_copyleft:
        add("## Weak-copyleft components (allowed, flagged)")
        add("")
        for item in sorted(set(report.weak_copyleft)):
            add(f"- {item}")
        add("")
    if report.exceptions_used:
        add("## Exceptions (documented in docs/licensing/README.md)")
        add("")
        for item in sorted(set(report.exceptions_used)):
            add(f"- {item}")
        add("")
    if report.isolated_env_packages:
        add("## Isolated engine environments (versions checked against the reviewed inventory)")
        add("")
        add(
            f"`{ISOLATED_ENV_NAME}` declares {len(report.isolated_env_packages)} packages: "
            + ", ".join(p["name"] for p in report.isolated_env_packages)
        )
        add("")
    add("## Gate coverage")
    add("")
    add(f"- Allowlist: {', '.join(sorted(ALLOWED_LICENCES))}")
    add(f"- Exceptions: {', '.join(f'{k} ({v[0]})' for k, v in sorted(EXCEPTIONS.items()))}")
    add("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=pathlib.Path, default=ROOT, help="project root")
    parser.add_argument(
        "--dist-dir", type=pathlib.Path, default=None, help="output dir (default <root>/dist)"
    )
    args = parser.parse_args(argv)

    project_root = args.root.resolve()
    report = build_report(project_root, MarkerEnv.from_running())
    dist_dir = (args.dist_dir or project_root / "dist").resolve()
    dist_dir.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "schemaVersion": 1,
        "allowlist": sorted(ALLOWED_LICENCES),
        "weakCopyleftAllowlisted": sorted(WEAK_COPYLEFT),
        "exceptions": {
            name: {"licence": spdx, "rationale": why}
            for name, (spdx, why) in EXCEPTIONS.items()
        },
        "pythonPackages": report.python_packages,
        "isolatedEnvironments": [
            {
                "name": ISOLATED_ENV_NAME,
                "versionInventoryChecked": True,
                "packages": report.isolated_env_packages,
            }
        ],
        "npmPackages": report.npm_packages,
        "register": {
            "path": REGISTER,
            "rows": len(report.register_rows),
            "checks": report.register_checks,
        },
        "weakCopyleft": report.weak_copyleft,
        "violations": [vars(v) for v in report.violations],
        "summary": {
            "python": len(report.python_packages),
            "npm": len(report.npm_packages),
            "registerRows": len(report.register_rows),
            "isolatedEnvPackages": len(report.isolated_env_packages),
            "violations": len(report.violations),
        },
    }
    (dist_dir / "licences.json").write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (dist_dir / "NOTICE.md").write_text(render_notice(report, project_root), encoding="utf-8")

    print(f"python packages: {len(report.python_packages)}")
    print(f"npm packages:    {len(report.npm_packages)}")
    print(f"register rows:   {len(report.register_rows)}")
    print(f"isolated env:    {len(report.isolated_env_packages)} packages (version inventory)")
    if report.violations:
        print(f"VIOLATIONS ({len(report.violations)}):", file=sys.stderr)
        for violation in report.violations:
            print(f"  {violation.render()}", file=sys.stderr)
        return 1
    print("licence gate: PASS (0 violations)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
