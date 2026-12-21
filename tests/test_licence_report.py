"""Unit tests for the automated licence report / register gate.

Pure-function tests use inline fixture lockfiles; the end-to-end test runs the
real generator against this repo (the CI `licence-gate` job runs the module
directly, this test re-checks it inside the default pytest run).
"""

from __future__ import annotations

import importlib.metadata as importlib_metadata
import json
import pathlib

import pytest

from scripts.licence_report import (
    ALLOWED_LICENCES,
    EXCEPTIONS,
    LicenceGateError,
    MarkerEnv,
    Report,
    check_licence,
    check_npm_lock,
    check_register,
    evaluate_marker,
    main,
    parse_register_rows,
    python_default_closure,
)

ENV = MarkerEnv(
    python_full_version="3.12.6",
    sys_platform="linux",
    platform_machine="x86_64",
    platform_python_implementation="CPython",
    implementation_name="cpython",
)


def make_uv_lock(packages: list[str]) -> str:
    """packages: raw [[package]] blocks text."""
    return "\n\n".join(f"[[package]]\n{block}" for block in packages)


def pkg(
    name: str,
    version: str,
    deps: tuple[tuple[str, str | None], ...] = (),
) -> str:
    dep_lines = ",\n    ".join(
        f'{{ name = "{d}" }}' if m is None else f'{{ name = "{d}", marker = "{m}" }}'
        for d, m in deps
    )
    deps_text = f"dependencies = [\n    {dep_lines},\n]\n" if deps else ""
    return f'name = "{name}"\nversion = "{version}"\nsource = {{ registry = "https://pypi.org/simple" }}\n{deps_text}'


# ---------------------------------------------------------------------------
# allowlist / expression evaluation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expression",
    ["MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "ISC", "0BSD", "Unlicense"],
)
def test_permissive_licences_pass(expression: str) -> None:
    verdict = check_licence("some-package", expression, exceptions={})
    assert verdict.allowed


def test_mpl_2_0_passes_but_is_flagged_weak_copyleft() -> None:
    verdict = check_licence("some-package", "MPL-2.0", exceptions={})
    assert verdict.allowed
    assert verdict.weak_copyleft


def test_gpl_fails_closed() -> None:
    verdict = check_licence("some-package", "GPL-3.0-only", exceptions={})
    assert not verdict.allowed
    assert verdict.failed_token == "GPL-3.0-only"


def test_or_expression_passes_when_one_branch_is_allowed() -> None:
    verdict = check_licence("some-package", "(MIT OR GPL-3.0-or-later)", exceptions={})
    assert verdict.allowed


def test_and_expression_fails_when_any_branch_is_disallowed() -> None:
    verdict = check_licence("some-package", "(MIT AND Zlib)", exceptions={})
    assert not verdict.allowed
    assert verdict.failed_token == "Zlib"


def test_and_expression_passes_when_all_branches_allowed() -> None:
    verdict = check_licence("numpy", "BSD-3-Clause AND 0BSD AND MIT AND CC0-1.0", exceptions={})
    assert verdict.allowed


def test_exception_applies_only_to_the_documented_package() -> None:
    allowed = check_licence("pako", "(MIT AND Zlib)", exceptions=EXCEPTIONS)
    assert allowed.allowed
    other = check_licence("other-package", "(MIT AND Zlib)", exceptions=EXCEPTIONS)
    assert not other.allowed


def test_exception_covers_only_its_declared_spdx_id() -> None:
    # sax is excepted for BlueOak-1.0.0, not for anything else
    verdict = check_licence("sax", "GPL-2.0-only", exceptions=EXCEPTIONS)
    assert not verdict.allowed


def test_unknown_long_form_fails_closed() -> None:
    with pytest.raises(LicenceGateError):
        check_licence("some-package", "Proprietary Commercial EULA", exceptions={})


def test_unparseable_expression_fails_closed() -> None:
    with pytest.raises(LicenceGateError):
        check_licence("some-package", "MIT and or AND", exceptions={})


def test_built_in_exceptions_are_documented_in_the_real_register() -> None:
    register = pathlib.Path("docs/licensing/README.md").read_text(encoding="utf-8")
    for name, (spdx, _rationale) in EXCEPTIONS.items():
        assert name in register, f"exception {name} ({spdx}) must stay in the register"


# ---------------------------------------------------------------------------
# uv.lock closure + extras exclusion
# ---------------------------------------------------------------------------


def test_marker_python_version_gates_the_edge() -> None:
    import tomllib

    lock = tomllib.loads(
        make_uv_lock(
            [
                (
                    'name = "root"\nversion = "1"\nsource = { editable = "." }\n'
                    'dependencies = [\n    { name = "a" },\n]\n'
                ),
                pkg("a", "1.0", deps=(("b", "python_full_version < '3.13'"),)),
                pkg("b", "1.0"),
            ]
        )
    )
    closure, _ = python_default_closure(lock, ENV)
    assert "b" in closure  # 3.12 < 3.13
    py313 = MarkerEnv("3.13.0", "linux", "x86_64", "CPython", "cpython")
    closure_313, _ = python_default_closure(lock, py313)
    assert "b" not in closure_313


def test_unknown_marker_variable_fails_closed() -> None:
    with pytest.raises(LicenceGateError):
        evaluate_marker("some_unknown_var == 'x'", ENV)


# ---------------------------------------------------------------------------
# package-lock.json
# ---------------------------------------------------------------------------


def _npm_lock(entries: dict) -> dict:
    return {"lockfileVersion": 3, "packages": entries}


def test_npm_third_party_missing_license_fails() -> None:
    report = Report()
    check_npm_lock(
        report,
        _npm_lock(
            {
                "": {"name": "sheethappens"},
                "apps/web": {"name": "@sheethappens/web"},
                "node_modules/rogue": {
                    "resolved": "https://registry.npmjs.org/rogue/-/rogue-1.0.0.tgz",
                    "version": "1.0.0",
                },
            }
        ),
    )
    assert [v.kind for v in report.violations] == ["licence-unavailable"]


def test_npm_workspace_links_are_skipped() -> None:
    report = Report()
    check_npm_lock(
        report,
        _npm_lock(
            {
                "": {"name": "sheethappens"},
                "apps/web": {"name": "@sheethappens/web", "version": "0.2.0"},
                "node_modules/@sheethappens/web": {"resolved": "apps/web", "link": True},
                "node_modules/react": {
                    "resolved": "https://registry.npmjs.org/react/-/react-18.3.1.tgz",
                    "version": "18.3.1",
                    "license": "MIT",
                },
            }
        ),
    )
    assert report.violations == []
    assert [p["name"] for p in report.npm_packages] == ["react"]


def test_npm_disallowed_licence_fails() -> None:
    report = Report()
    check_npm_lock(
        report,
        _npm_lock(
            {
                "node_modules/agpl": {
                    "resolved": "https://registry.npmjs.org/agpl/-/agpl-1.0.0.tgz",
                    "version": "1.0.0",
                    "license": "AGPL-3.0-only",
                },
            }
        ),
    )
    assert [v.kind for v in report.violations] == ["licence-not-allowed"]


def test_npm_unknown_origin_fails_closed() -> None:
    report = Report()
    check_npm_lock(report, _npm_lock({"node_modules/ghost": {"version": "1.0.0"}}))
    assert [v.kind for v in report.violations] == ["npm-unknown-origin"]


# ---------------------------------------------------------------------------
# register cross-check
# ---------------------------------------------------------------------------


def _register_row(artefact: str, licence: str, production: str = "✔") -> str:
    return f"| {artefact} | kind | source | checksum | {licence} | ✔ | {production} |"


BASE_REGISTER = "\n".join(
    [
        "# Licensing register",
        "## Register",
        "| Artefact | Kind | Source | Checksum | License | Distribution | Production |",
        "|---|---|---|---|---|---|---|",
        _register_row("basic-pitch icassp-2022", "Apache-2.0"),
        "### Machine-gate exceptions",
        "| caniuse-lite | CC-BY-4.0 | why | scope |",
        "| sax | BlueOak-1.0.0 | why | scope |",
        "| pako | MIT AND Zlib | why | scope |",
        "| numpy | Zlib | why | scope |",
        "## Other section",
    ]
)


def test_register_row_parsing() -> None:
    rows = parse_register_rows(BASE_REGISTER)
    assert len(rows) == 1


def test_register_malformed_row_fails_closed() -> None:
    bad = BASE_REGISTER.replace("### Machine-gate exceptions", "| only three | columns | here |\n\n### Machine-gate exceptions")
    with pytest.raises(LicenceGateError):
        parse_register_rows(bad)


def test_missing_font_register_entry_fails(tmp_path: pathlib.Path) -> None:
    fonts = tmp_path / "apps" / "web" / "public" / "fonts"
    fonts.mkdir(parents=True)
    (fonts / "MysteryFont.woff2").write_bytes(b"x")
    report = Report()
    check_register(report, BASE_REGISTER, tmp_path)
    missing = [v for v in report.violations if v.kind == "register-missing"]
    assert any(v.artefact == "MysteryFont.woff2" for v in missing)


def test_registered_font_passes_cross_check(tmp_path: pathlib.Path) -> None:
    fonts = tmp_path / "apps" / "web" / "public" / "fonts"
    fonts.mkdir(parents=True)
    (fonts / "Bravura.woff2").write_bytes(b"x")
    register = BASE_REGISTER.replace(
        "### Machine-gate exceptions",
        "| Bravura.woff2 | font | source | sha | OFL-1.1 | ✔ | ✔ |\n\n### Machine-gate exceptions",
    )
    report = Report()
    check_register(report, register, tmp_path)
    assert report.violations == []


def test_real_repository_gate_is_green(tmp_path: pathlib.Path) -> None:
    """Runs the real generator; CI's licence-gate job runs the same module."""
    exit_code = main(["--dist-dir", str(tmp_path)])
    assert exit_code == 0
    payload = json.loads((tmp_path / "licences.json").read_text(encoding="utf-8"))
    assert payload["summary"]["violations"] == 0
    assert payload["summary"]["python"] > 0
    assert payload["summary"]["npm"] > 0
    assert payload["summary"]["registerRows"] > 0
    assert (tmp_path / "NOTICE.md").is_file()


def test_allowlist_covers_the_documented_permissive_set() -> None:
    assert {"MIT", "Apache-2.0", "ISC", "0BSD", "Python-2.0", "Unlicense", "CC0"} <= ALLOWED_LICENCES
    assert any(lic.startswith("BSD-") for lic in ALLOWED_LICENCES)
    assert "MPL-2.0" in ALLOWED_LICENCES


def test_installed_metadata_lookup_matches_importlib() -> None:
    from scripts.licence_report import _python_licence_expr

    version = importlib_metadata.version("pydantic")
    assert version
    assert _python_licence_expr("pydantic") is not None
