"""A projection is drawn once per state of the workspace, by one caller."""

from __future__ import annotations

import os
import threading
import time

import pytest

from app import projection_cache


@pytest.fixture(autouse=True)
def _clean():
    projection_cache.clear()
    yield
    projection_cache.clear()


def _write(path, text):
    # A replace, the way ``write_json_atomic`` writes: a new file under the
    # old name, with its own size and time.
    tmp = str(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def test_the_same_workspace_is_drawn_once(tmp_path):
    (tmp_path / "workspace.json").write_text('{"revision": 1}', encoding="utf-8")
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return {"drawn": calls["n"]}

    first = projection_cache.cached(tmp_path, "record", draw)
    second = projection_cache.cached(tmp_path, "record", draw)

    assert first is second
    assert calls["n"] == 1


def test_a_changed_file_anywhere_under_the_root_redraws(tmp_path):
    (tmp_path / "DocTests").mkdir()
    _write(tmp_path / "DocTests" / "DT-1.json", '{"status": "draft"}')
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return calls["n"]

    assert projection_cache.cached(tmp_path, "record", draw) == 1
    # The replaced file is a different size, which signs even when the clock
    # has not moved between the two writes.
    _write(tmp_path / "DocTests" / "DT-1.json", '{"status": "completed"}')

    assert projection_cache.cached(tmp_path, "record", draw) == 2


def test_a_new_file_and_a_removed_file_both_redraw(tmp_path):
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return calls["n"]

    assert projection_cache.cached(tmp_path, "record", draw) == 1
    _write(tmp_path / "new.json", "{}")
    assert projection_cache.cached(tmp_path, "record", draw) == 2
    os.remove(tmp_path / "new.json")
    assert projection_cache.cached(tmp_path, "record", draw) == 3


def test_projections_are_keyed_by_name_as_well_as_root(tmp_path):
    record = projection_cache.cached(tmp_path, "record", lambda: "record")
    status = projection_cache.cached(tmp_path, "status", lambda: "status")

    assert (record, status) == ("record", "status")


def test_the_telemetry_database_does_not_count(tmp_path):
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return calls["n"]

    assert projection_cache.cached(tmp_path, "record", draw) == 1
    _write(tmp_path / "telemetry.db-wal", "x" * 64)

    assert projection_cache.cached(tmp_path, "record", draw) == 1


def test_concurrent_misses_share_one_drawing(tmp_path):
    """Three requests at once are one computation, not three slow ones."""
    started = threading.Barrier(3)
    calls = {"n": 0}
    lock = threading.Lock()

    def draw():
        with lock:
            calls["n"] += 1
        time.sleep(0.05)
        return "drawn"

    results = []

    def request():
        started.wait()
        results.append(projection_cache.cached(tmp_path, "record", draw))

    threads = [threading.Thread(target=request) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results == ["drawn"] * 3
    assert calls["n"] == 1


def test_the_cache_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(projection_cache, "MAX_ENTRIES", 2)
    for name in ("a", "b", "c"):
        projection_cache.cached(tmp_path, name, lambda name=name: name)
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return "a"

    # "a" was evicted; "c" was not.
    projection_cache.cached(tmp_path, "a", draw)
    projection_cache.cached(tmp_path, "c", draw)

    assert calls["n"] == 1


def test_derived_state_in_the_database_does_not_redraw(tmp_path):
    from app import workspace_manifest

    workspace_manifest.create(tmp_path, {
        "schema_version": 4, "revision": 1, "id": "ws_p", "uid": "ws_p", "owner_id": "local",
        "name": "P", "description": "", "created": "2026-01-01", "tables": [], "joins": [],
    })
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return calls["n"]

    projection_cache.cached(tmp_path, "record", draw)
    generation = workspace_manifest.advance_generation(tmp_path)
    workspace_manifest.write_derived(tmp_path, "stages", {"x": 1}, generation=generation)
    projection_cache.cached(tmp_path, "record", draw)
    assert calls["n"] == 1

    workspace_manifest.update(tmp_path, revision=2)
    projection_cache.cached(tmp_path, "record", draw)
    assert calls["n"] == 2


def _database(root):
    from app import workspace_manifest

    workspace_manifest.create(root, {
        "schema_version": 4, "revision": 1, "id": "ws_s", "uid": "ws_s", "owner_id": "local",
        "name": "S", "description": "", "created": "2026-01-01", "tables": [], "joins": [],
    })


def _forget_memory():
    # What a restart does: the memory goes, the database stays.
    with projection_cache._entries_lock:
        projection_cache._entries.clear()


def test_a_drawn_projection_outlives_the_process(tmp_path):
    _database(tmp_path)
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return {"drawn": calls["n"], "rows": [1, 2]}

    first = projection_cache.cached(tmp_path, "record", draw)
    _forget_memory()
    second = projection_cache.cached(tmp_path, "record", draw)

    assert second == first
    assert calls["n"] == 1

    _write(tmp_path / "artifact.json", "{}")
    _forget_memory()
    assert projection_cache.cached(tmp_path, "record", draw)["drawn"] == 2


def test_a_stored_projection_drawn_by_other_code_is_drawn_again(tmp_path, monkeypatch):
    # A restart onto changed code: the files are as they were, but the
    # function over them is not, so what it stored may have another shape.
    _database(tmp_path)
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return {"drawn": calls["n"]}

    projection_cache.cached(tmp_path, "overview", draw)
    _forget_memory()
    monkeypatch.setattr(projection_cache, "_code_fingerprint", "another build")

    assert projection_cache.cached(tmp_path, "overview", draw) == {"drawn": 2}
    _forget_memory()
    assert projection_cache.cached(tmp_path, "overview", draw) == {"drawn": 2}
    assert calls["n"] == 2


def test_a_row_stored_without_a_code_fingerprint_is_drawn_again(tmp_path):
    # Rows stored before the fingerprint existed are exactly the stale ones.
    from app import workspace_manifest

    _database(tmp_path)
    signature = projection_cache._shared_signature(tmp_path)
    workspace_manifest.write_derived(
        tmp_path, "projection:overview", {"signature": signature, "value": {"old": True}}, generation=0,
    )
    assert projection_cache.cached(tmp_path, "overview", lambda: {"old": False}) == {"old": False}


def test_a_value_json_would_change_is_left_to_memory(tmp_path):
    _database(tmp_path)
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return {"pair": (1, 2)}

    projection_cache.cached(tmp_path, "pairs", draw)
    _forget_memory()
    assert projection_cache.cached(tmp_path, "pairs", draw) == {"pair": (1, 2)}
    assert calls["n"] == 2


def test_clear_forgets_the_stored_projections_too(tmp_path):
    _database(tmp_path)
    calls = {"n": 0}

    def draw():
        calls["n"] += 1
        return calls["n"]

    projection_cache.cached(tmp_path, "record", draw)
    projection_cache.clear()
    projection_cache.cached(tmp_path, "record", draw)
    assert calls["n"] == 2


def test_overlapping_readers_batch_after_an_external_edit(tmp_path, monkeypatch):
    """Readers arriving after an edit cannot inherit the first reader's scan."""
    from concurrent.futures import Future, ThreadPoolExecutor

    artifact = tmp_path / "artifact.json"
    _write(artifact, "old")
    started = threading.Event()
    joined = threading.Event()
    release = threading.Event()
    original = projection_cache.workspace_signature
    signatures = []

    def scan(root):
        signature = original(root)
        signatures.append(signature)
        if len(signatures) == 1:
            started.set()
            assert release.wait(5)
        return signature

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout=timeout)

    monkeypatch.setattr(projection_cache, "Future", ObservedFuture)
    monkeypatch.setattr(projection_cache, "workspace_signature", scan)
    with ThreadPoolExecutor(max_workers=3) as pool:
        first = pool.submit(projection_cache._shared_signature, tmp_path)
        assert started.wait(5)
        _write(artifact, "changed")
        second = pool.submit(projection_cache._shared_signature, tmp_path)
        third = pool.submit(projection_cache._shared_signature, tmp_path)
        assert joined.wait(5)
        release.set()
        assert first.result() != second.result() == third.result() == original(tmp_path)
    assert len(signatures) == 2
    assert str(tmp_path) not in projection_cache._scans


def test_failed_scan_does_not_block_next_reader(tmp_path, monkeypatch):
    with monkeypatch.context() as m:
        def fail(root):
            raise RuntimeError("unreadable")

        m.setattr(projection_cache, "workspace_signature", fail)
        with pytest.raises(RuntimeError, match="unreadable"):
            projection_cache.cached(tmp_path, "status", lambda: 1)
    assert projection_cache.cached(tmp_path, "status", lambda: 2) == 2
