"""`PATCH /sections`: a section redrawn together with the sections joined to it. All of them
change, or none does."""

from __future__ import annotations

import uuid

import pytest
from test_scenarios import HOBBS, JAL, MID, SHEET_1937, line, removal, rows, sheet, trace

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


def moved(ends, sections, claims, key=None):
    return {"sections": [
        {"id": section, "route": line(end, MOVED), "replaces": c["id"],
         **({"external_key": {"system": "studio", "key": f"{key}:{i}"}} if key else {})}
        for i, (end, section, c) in enumerate(zip(ends, sections, claims, strict=True))]}


def test_joined_sections_are_redrawn_together(api, sql):
    ends, sections, old = joined(api)
    sql.execute("UPDATE store.claim_citation SET confidence = 0.8 WHERE claim_id = %s", (old[0]["id"],))
    out = api["bob"].patch("/sections", moved(ends, sections, old))["sections"]
    assert [s["id"] for s in out] == [str(s) for s in sections]
    for i, (section, end) in enumerate(zip(sections, ends, strict=True)):
        now = route(api, section)
        assert now["id"] == out[i]["route_claim"] and out[i]["created"]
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


def test_one_section_changed_since_leaves_all_as_they_are(api):
    ends, sections, old = joined(api)
    api["ann"].post(f"/claims/{old[1]['id']}/reviews", {
        "verdict": "correct", "replacement": {"value_geom": line(JAL, WEST)}})
    now = [route(api, i)["id"] for i in sections]
    api["bob"].patch("/sections", moved(ends, sections, old, key="stale"), expect=409)
    assert [route(api, i)["id"] for i in sections] == now
    # nothing of the refused edit is kept: the same keys work for the routes there are now
    out = api["bob"].patch("/sections", moved(ends, sections, [route(api, i) for i in sections], key="stale"))
    assert all(s["created"] for s in out["sections"])


def test_the_same_edit_twice_is_made_once(api):
    ends, sections, old = joined(api)
    edit = moved(ends, sections, old, key="twice")
    first = api["bob"].patch("/sections", edit)["sections"]
    again = api["bob"].patch("/sections", edit)["sections"]
    assert [s["route_claim"] for s in again] == [s["route_claim"] for s in first]
    assert not any(s["created"] for s in again)
    assert [len(routes(api, i)) for i in sections] == [2, 2, 2]


def test_a_newer_accepted_route_refuses_the_edit(api):
    ends, sections, old = joined(api)
    api["ann"].post("/bundles", {"claims": [
        {"feature": sections[1], "attribute": "route", "value_geom": line(JAL, WEST),
         "citations": [{"citation": old[1]["citations"][0]["id"], "role": "map_shows"}]}]})
    api["bob"].patch("/sections", moved(ends, sections, old), expect=409)
    assert [len(routes(api, i)) for i in sections] == [1, 2, 1]


def test_a_section_cut_since_refuses_the_edit(api):
    ends, sections, old = joined(api)
    _, link = removal(api["ann"], line(HOBBS, (-103.15, 32.55)), sections[0], relation="overlaps")
    api["ann"].post(f"/links/{link}/reviews", {"verdict": "confirm"})
    api["bob"].patch("/sections", moved(ends, sections, old), expect=409)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_an_external_key_names_one_edit(api):
    ends, sections, old = joined(api)
    shared = moved(ends, sections, old, key="shared")
    for s in shared["sections"]:
        s["external_key"]["key"] = "shared"
    api["bob"].patch("/sections", shared, expect=409)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]
    # nor is a key used again for a later edit
    api["bob"].patch("/sections", moved(ends, sections, old, key="again"))
    now = [route(api, i) for i in sections]
    api["bob"].patch("/sections", moved(ends, sections, now, key="again"), expect=409)


@pytest.mark.parametrize("bad", [
    {"type": "Point", "coordinates": [-103.1, 32.4]},
    {"type": "LineString", "coordinates": []},
    {"type": "LineString", "coordinates": [[-103.1, 32.4]]},
    {"type": "MultiLineString", "coordinates": []},
    {"type": "MultiLineString", "coordinates": [[]]},
    {"type": "LineString"},
])
def test_a_route_is_a_line(api, bad):
    ends, sections, old = joined(api)
    edit = moved(ends, sections, old)
    edit["sections"][0]["route"] = bad
    api["bob"].patch("/sections", edit, expect=422)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_only_a_person_redraws(api):
    ends, sections, old = joined(api)
    api["trace"].patch("/sections", moved(ends, sections, old), expect=403)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_what_is_replaced_must_be_a_route_of_that_section(api):
    ends, sections, old = joined(api)
    unknown = moved(ends, sections, old)
    unknown["sections"][2]["replaces"] = str(uuid.uuid4())
    api["bob"].patch("/sections", unknown, expect=404)
    api["bob"].patch("/sections", moved(ends, sections, [old[1], old[0], old[2]]), expect=422)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_a_section_is_given_once_and_at_least_one_is(api):
    ends, sections, old = joined(api)
    twice = moved(ends, sections, old)
    twice["sections"].append(twice["sections"][0])
    api["bob"].patch("/sections", twice, expect=422)
    api["bob"].patch("/sections", {"sections": []}, expect=422)
    assert [route(api, i)["id"] for i in sections] == [c["id"] for c in old]


def test_an_import_run_again_leaves_the_new_route(api):
    s = sheet(api["ann"], 1937, SHEET_1937)
    traced = {
        "citations": [{"ref": "c", "source": s, "external_key": {"system": "import", "key": "c1"}}],
        "features": [{"ref": "f", "kind": "section", "network": "gas",
                      "external_key": {"system": "import", "key": "f1"}}],
        "claims": [{"ref": "r", "feature": "f", "attribute": "route", "value_geom": line(HOBBS, JAL),
                    "citations": [{"citation": "c", "role": "map_shows"}],
                    "external_key": {"system": "import", "key": "r1"}}]}
    made = api["ann"].post("/bundles", traced)
    api["bob"].patch("/sections", {"sections": [
        {"id": made["ids"]["f"], "route": line(HOBBS, MID, JAL), "replaces": made["ids"]["r"]}]})
    api["ann"].post("/bundles", traced)
    assert len(route(api, made["ids"]["f"])["value_geom"]["coordinates"]) == 3
