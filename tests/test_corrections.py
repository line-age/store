"""Several accepted claims replaced in one bundle: a section's route corrected together with
the routes of the sections joined to it. All of them change, or none does."""

from __future__ import annotations

import uuid

from test_scenarios import HOBBS, JAL, MID, SHEET_1937, line, rows, sheet, trace

EAST, WEST = (-103.0, 32.4), (-103.3, 32.4)
MOVED = (-103.17, 32.41)


def joined(api):
    """Three sections that meet at MID, traced by ann from one sheet: their ids and routes."""
    s = sheet(api["ann"], 1937, SHEET_1937)
    ends = (HOBBS, JAL, EAST)
    sections = [trace(api["ann"], s, line(end, MID), as_of=SHEET_1937)[0] for end in ends]
    return ends, sections, [route(api, i) for i in sections]


def routes(api, section):
    return [c for c in api["ann"].get(f"/features/{section}")["claims"] if c["attribute_key"] == "route"]


def route(api, section):
    [current] = [c for c in routes(api, section) if c["status"] == "accepted"]
    return current


def corrections(ends, claims, key=None):
    return {"corrections": [
        {"ref": f"r{i}", "claim": c["id"], "replacement": {"value_geom": line(end, MOVED)},
         **({"external_key": {"system": "studio", "key": f"{key}:{i}"}} if key else {})}
        for i, (end, c) in enumerate(zip(ends, claims, strict=True))]}


def test_joined_routes_are_corrected_together(api, sql):
    ends, sections, old = joined(api)
    sql.execute("UPDATE store.claim_citation SET confidence = 0.8 WHERE claim_id = %s", (old[0]["id"],))
    out = api["bob"].post("/bundles", corrections(ends, old))
    for i, (section, end) in enumerate(zip(sections, ends, strict=True)):
        now = route(api, section)
        assert now["id"] == str(out["ids"][f"r{i}"]) and out["created"][f"r{i}"]
        assert now["value_geom"]["coordinates"] == [list(end), list(MOVED)]
        assert now["asserted_by_name"] == "Bob Example"
        # what the claim before it cited and the period it held for are kept
        kept = ("valid_edtf", "start_earliest", "start_latest", "end_earliest", "end_latest")
        assert {k: now[k] for k in kept} == {k: old[i][k] for k in kept}
        assert now["start_latest"] is not None
        assert [(c["id"], c["role"]) for c in now["citations"]] == [(c["id"], c["role"]) for c in old[i]["citations"]]
        [before] = [c for c in routes(api, section) if c["id"] == old[i]["id"]]
        assert before["status"] == "rejected"
        assert before["reviews"][0]["verdict"] == "correct"
        assert before["reviews"][0]["replaced_by_claim_id"] == now["id"]
        assert len(rows(sql, section)) == 1
    assert route(api, sections[0])["citations"][0]["confidence"] == 0.8


def test_one_claim_already_replaced_changes_none(api):
    ends, sections, old = joined(api)
    api["ann"].post(f"/claims/{old[1]['id']}/reviews", {
        "verdict": "correct", "replacement": {"value_geom": line(JAL, WEST)}})
    now = [route(api, i)["id"] for i in sections]
    api["bob"].post("/bundles", corrections(ends, old, key="stale"), expect=409)
    assert [route(api, i)["id"] for i in sections] == now
    # nothing of the refused bundle is kept: the same keys work for the claims there are now
    out = api["bob"].post("/bundles", corrections(ends, [route(api, i) for i in sections], key="stale"))
    assert all(out["created"].values())


def test_the_same_corrections_twice_write_once(api):
    ends, sections, old = joined(api)
    first = api["bob"].post("/bundles", corrections(ends, old, key="twice"))
    again = api["bob"].post("/bundles", corrections(ends, old, key="twice"))
    assert again["ids"] == first["ids"] and not any(again["created"].values())
    assert [len(routes(api, i)) for i in sections] == [2, 2, 2]


def test_a_given_period_or_citation_is_used(api):
    _ends, sections, old = joined(api)
    s = sheet(api["ann"], 1937, SHEET_1937)
    api["bob"].post("/bundles", {
        "citations": [{"ref": "c", "source": s, "locator": "sheet 2"}],
        "corrections": [{"claim": old[0]["id"], "replacement": {
            "value_geom": line(HOBBS, MOVED), "valid_edtf": "1940", "start_earliest": "1940-01-01",
            "citations": [{"citation": "c", "role": "map_shows"}]}}]})
    now = route(api, sections[0])
    assert (now["valid_edtf"], now["start_earliest"], now["start_latest"]) == ("1940", "1940-01-01", None)
    assert [c["locator"] for c in now["citations"]] == ["sheet 2"]


def test_only_a_person_corrects_and_only_a_claim_that_exists(api):
    ends, sections, old = joined(api)
    api["trace"].post("/bundles", corrections(ends, old), expect=403)
    gone = {"corrections": [*corrections(ends, old)["corrections"],
                            {"claim": str(uuid.uuid4()), "replacement": {"value_geom": line(HOBBS, MOVED)}}]}
    api["bob"].post("/bundles", gone, expect=404)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_an_import_run_again_leaves_a_correction(api):
    s = sheet(api["ann"], 1937, SHEET_1937)
    traced = {
        "citations": [{"ref": "c", "source": s, "external_key": {"system": "import", "key": "c1"}}],
        "features": [{"ref": "f", "kind": "section", "network": "gas",
                      "external_key": {"system": "import", "key": "f1"}}],
        "claims": [{"ref": "r", "feature": "f", "attribute": "route", "value_geom": line(HOBBS, JAL),
                    "citations": [{"citation": "c", "role": "map_shows"}],
                    "external_key": {"system": "import", "key": "r1"}}]}
    made = api["ann"].post("/bundles", traced)
    api["bob"].post("/bundles", {"corrections": [
        {"claim": str(made["ids"]["r"]), "replacement": {"value_geom": line(HOBBS, MID, JAL)}}]})
    api["ann"].post("/bundles", traced)
    assert len(route(api, made["ids"]["f"])["value_geom"]["coordinates"]) == 3
