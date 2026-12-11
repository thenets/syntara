"""Unit tests for the CLI spec cache validation on the wheel-install path.

When the CLI is installed without a source tree, ``load_spec`` falls back to
the cache in the user config directory.  These tests pin the rule that a
cache written by a different CLI build must not mask the packaged
``openapi.yaml`` shipped with the currently installed package.
"""

from __future__ import annotations

import hashlib
import json
from typing import TYPE_CHECKING

from orchestrator_cli import spec as spec_module

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _write_packaged_spec(package_dir: Path, title: str) -> None:
    """Create a fake installed package dir bundling an openapi.yaml."""
    package_dir.mkdir(parents=True, exist_ok=True)
    (package_dir / "openapi.yaml").write_text(
        f"openapi: 3.1.0\ninfo:\n  title: {title}\n  version: '0.0.0'\npaths: {{}}\n",
    )


def _install_fake_package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, package_dir: Path) -> None:
    """Point the spec module at a fake installed package and tmp cache paths."""
    monkeypatch.setattr(spec_module, "_CACHED_SPEC_JSON", tmp_path / "openapi.json")
    monkeypatch.setattr(spec_module, "_LEGACY_CACHED_SPEC_YAML", tmp_path / "legacy-openapi.yaml")
    monkeypatch.setattr(spec_module, "_HASH_MANIFEST", tmp_path / "spec-hashes.json")
    monkeypatch.setattr(spec_module, "_find_schemas_dir", lambda: None)
    monkeypatch.setattr(spec_module, "__file__", str(package_dir / "spec.py"))


def test_load_spec_ignores_cache_written_by_older_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After an upgrade, a cache stamped for the old build must not be served."""
    package_dir = tmp_path / "orchestrator_cli"
    _write_packaged_spec(package_dir, "old-build-spec")
    old_digest = hashlib.sha256((package_dir / "openapi.yaml").read_bytes()).hexdigest()

    cached_json = tmp_path / "openapi.json"
    cached_json.write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "old-build-spec"}, "paths": {}}),
    )
    # Cache written when the older build was installed: its stamp matches the
    # packaged spec of that build, not the upgraded one.
    (tmp_path / "spec-cache-stamp.json").write_text(json.dumps(old_digest))

    # Upgrade: the installed package now bundles a different spec.
    _write_packaged_spec(package_dir, "new-build-spec")

    _install_fake_package(monkeypatch, tmp_path, package_dir)

    spec = spec_module.load_spec()

    assert spec["info"]["title"] == "new-build-spec"


def test_load_spec_ignores_cache_without_build_stamp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache from a build that recorded no stamp is not trusted."""
    package_dir = tmp_path / "orchestrator_cli"
    _write_packaged_spec(package_dir, "installed-build-spec")

    cached_json = tmp_path / "openapi.json"
    cached_json.write_text(
        json.dumps({"openapi": "3.1.0", "info": {"title": "unstamped-stale-cache"}, "paths": {}}),
    )
    # Deliberately no stamp file next to the cache.

    _install_fake_package(monkeypatch, tmp_path, package_dir)

    spec = spec_module.load_spec()

    assert spec["info"]["title"] == "installed-build-spec"


def test_load_spec_uses_cache_when_stamp_matches_current_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A cache stamped against the installed packaged spec stays the fast path."""
    package_dir = tmp_path / "orchestrator_cli"
    _write_packaged_spec(package_dir, "installed-build-spec")
    digest = hashlib.sha256((package_dir / "openapi.yaml").read_bytes()).hexdigest()

    cached_json = tmp_path / "openapi.json"
    cached_spec = {"openapi": "3.1.0", "info": {"title": "cached-current-build"}, "paths": {}}
    cached_json.write_text(json.dumps(cached_spec))
    (tmp_path / "spec-cache-stamp.json").write_text(json.dumps(digest))

    _install_fake_package(monkeypatch, tmp_path, package_dir)

    spec = spec_module.load_spec()

    assert spec == cached_spec


def test_save_cached_spec_records_packaged_spec_digest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Saving the cache stamps it with the digest of the packaged spec."""
    package_dir = tmp_path / "orchestrator_cli"
    _write_packaged_spec(package_dir, "installed-build-spec")

    monkeypatch.setattr(spec_module, "_CONFIG_DIR", tmp_path)
    monkeypatch.setattr(spec_module, "_CACHED_SPEC_JSON", tmp_path / "openapi.json")
    monkeypatch.setattr(spec_module, "__file__", str(package_dir / "spec.py"))

    spec_module._save_cached_spec({"openapi": "3.1.0", "info": {"title": "cached"}, "paths": {}})

    stamp = json.loads((tmp_path / "spec-cache-stamp.json").read_text())
    expected = hashlib.sha256((package_dir / "openapi.yaml").read_bytes()).hexdigest()
    assert stamp == expected
