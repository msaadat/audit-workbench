"""Tests for V5: evidence voucher fixtures builder and acceptance verification script."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from app import document_segmentation, documents, workspaces

SCRIPT_PATH = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "evidence_vouchers_acceptance.py"
)


def _load_script():
    spec = importlib.util.spec_from_file_location("evidence_vouchers_acceptance", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_v5_fixture_builder_produces_valid_vouchers_a_b_c_d(tmp_path, monkeypatch):
    """V5: rebuilds A (scanned invoice), B (4p text pack), C (mixed 3p), D (4p scanned pack)."""
    mod = _load_script()
    monkeypatch.setenv("DOCUMENT_EXTRACTOR", "legacy")
    fixtures = mod.build_test_vouchers(output_dir=tmp_path / "fixtures", dpi=100)
    assert set(fixtures) == {"A", "B", "C", "D"}

    ws = workspaces.create_workspace("V5 fixtures structural check")
    extracted = {}
    for key, path in fixtures.items():
        doc = documents.add_document(ws, path.name, path.read_bytes(), category="evidence")
        extracted[key] = documents.extract_document(ws, doc["id"])

    # A: 1-page scanned invoice, image-only (no text layer).
    assert len(extracted["A"]["pages"]) == 1
    assert extracted["A"]["pages"][0]["image_only"] is True

    # B: 4-page born-digital pack, splits deterministically into 4 single-page vouchers.
    assert len(extracted["B"]["pages"]) == 4
    assert all(not p["image_only"] for p in extracted["B"]["pages"])
    det_b = document_segmentation.detect_boundaries(extracted["B"])
    assert det_b["needs_model"] is False
    assert [part["pages"] for part in det_b["parts"]] == [[1], [2], [3], [4]]

    # C: 3-page mixed pack: page 1 born-digital PV, pages 2-3 image-only scans.
    assert len(extracted["C"]["pages"]) == 3
    assert extracted["C"]["pages"][0]["image_only"] is False
    assert extracted["C"]["pages"][1]["image_only"] is True
    assert extracted["C"]["pages"][2]["image_only"] is True

    # D: 4-page fully scanned version of Pack B (all pages image-only).
    assert len(extracted["D"]["pages"]) == 4
    assert all(p["image_only"] for p in extracted["D"]["pages"])


def test_copy_to_inside_the_source_workspace_is_refused(tmp_path, monkeypatch):
    """The copy is deleted before it is rewritten, so it must never be the source."""
    import pytest

    mod = _load_script()
    monkeypatch.setattr(mod, "build_test_vouchers", lambda *_args, **_kwargs: {})
    source = tmp_path / "procurementsol"
    source.mkdir()
    (source / "keep.txt").write_text("evidence")
    for copy_to in (source, source / "scratch"):
        with pytest.raises(SystemExit, match="separate directory"):
            mod.main(["--workspace", str(source), "--copy-to", str(copy_to)])
    assert (source / "keep.txt").read_text() == "evidence"


def test_the_copy_gets_its_own_identity(tmp_path):
    """A copy keeps the source's manifest; left alone, a copy placed under the
    data root would register as the workspace it was copied from."""
    import shutil

    from app import registry, workspace_manifest

    mod = _load_script()
    source = workspaces.create_workspace("Acceptance identity source")
    copy_root = tmp_path / "copy"
    shutil.copytree(source.root, copy_root)

    updated = mod.give_copy_its_own_identity(copy_root)
    assert updated["uid"] != source.id
    assert updated["id"] == updated["uid"]
    assert updated.get("legacy_slug") is None
    assert updated["name"] == "Acceptance identity source (acceptance copy)"

    copy = workspaces.Workspace(copy_root)
    assert copy.id == updated["uid"]
    # The source is untouched, and still the one its uid resolves to.
    assert workspace_manifest.read(source.root)["uid"] == source.id
    assert registry.find(source.id)["dir_name"] == source.root.name
