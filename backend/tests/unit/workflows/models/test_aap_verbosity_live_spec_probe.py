"""Verify the live OpenAPI verbosity entry equals the committed contract.

The runtime model treats verbosity as optional so an unset value lets the job
template default apply at launch, but the published contract keeps verbosity
as a plain enum reference with default 0. This locks the app-generated spec
entry to the committed bundled spec so an accidental contract widening (which
the breaking-change gate rejects) cannot slip in silently.
"""

from pathlib import Path
from typing import Any

import yaml

from tools.export_openapi import build_spec_app

_BUNDLED_SPEC = Path(__file__).resolve().parents[4] / "src" / "syntara" / "schemas" / "openapi.yaml"


def test_live_verbosity_entry_matches_committed_spec() -> None:
    """The app-generated verbosity schema must equal the committed spec entry."""
    app = build_spec_app()
    spec: dict[str, Any] = app.openapi()
    live = spec["components"]["schemas"]["AAPJobTemplateExecutorParameters"]["properties"]["verbosity"]

    committed = yaml.safe_load(_BUNDLED_SPEC.read_text(encoding="utf-8"))
    published = committed["components"]["schemas"]["AAPJobTemplateExecutorParameters"]["properties"]["verbosity"]

    assert live == published
