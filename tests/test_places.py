"""What is along a line: the counties and states it crosses as they stood at its date, the
towns near it with their distance, the rivers it crosses; and sections found by place. Every
place, county and river here is made up, laid out around a made-up line running north."""

from __future__ import annotations

import pytest
from lineage_model import by
from test_scenarios import journal_claim, line, sheet, trace

# About 55 km, nearly due north. Not exactly: GEOS 3.9 in the amd64 PostGIS image, run under
# emulation, intersects an exactly vertical line with a polygon as empty.
SOUTH, NORTH = (-80.0, 40.0), (-80.002, 40.5)
FAR = ((-70.0, 45.0), (-70.0, 45.2))                  # another line, far away


def box(minx, miny, maxx, maxy):
    return (f"MULTIPOLYGON((({minx} {miny},{maxx} {miny},{maxx} {maxy},{minx} {maxy},{minx} {miny})))")


@pytest.fixture(scope="module")
def places(sql):
    counties = [
        # id, name, state, from, to, box: Sample covers the whole line until 1950, when its
        # south part becomes Later County
        (9001, "SAMPLE", "New Example", "1900-01-01", "1949-12-31", box(-80.2, 39.9, -79.8, 40.6)),
        (9002, "SAMPLE", "New Example", "1950-01-01", "2000-12-31", box(-80.2, 40.25, -79.8, 40.6)),
        (9003, "LATER", "New Example", "1950-01-01", "2000-12-31", box(-80.2, 39.9, -79.8, 40.25)),
        (9004, "ELSEWHERE", "Other Example", "1900-01-01", "2000-12-31", box(-71, 44, -69, 46)),
    ]
    for n, name, state, start, end, geom in counties:
        sql.execute("""INSERT INTO reference.historical_county (id_num, name, full_name, state_terr, start_date,
                                                                end_date, geom)
                       VALUES (%s, %s, %s, %s, %s, %s, ST_GeomFromText(%s, 4326))""",
                    (n, name, name, state, start, end, geom))
    towns = [(1, "Northtown", -79.99, 40.45, "Sample"),       # about 1 km east of the line
             (2, "Farville", -80.15, 40.2, "Later"),          # about 12.8 km west
             (3, "Away", -79.5, 40.2, "Later"),               # about 42 km east
             (4, "Northtown", -70.5, 45.1, "Elsewhere")]      # the same name, far away
    for gid, name, x, y, county in towns:
        sql.execute("INSERT INTO reference.place (gnis_id, name, state, county, geom) "
                    "VALUES (%s, %s, 'New Example', %s, ST_SetSRID(ST_MakePoint(%s, %s), 4326))",
                    (gid, name, county, x, y))
    sql.execute("INSERT INTO reference.river (name, geom) VALUES "
                "('Example River', ST_GeomFromText('MULTILINESTRING((-80.3 40.3,-79.7 40.3))', 4326)), "
                "('Other River', ST_GeomFromText('MULTILINESTRING((-75 42,-74 42))', 4326))")
    yield
    sql.execute("DELETE FROM reference.historical_county WHERE id_num BETWEEN 9001 AND 9004")
    sql.execute("DELETE FROM reference.place WHERE gnis_id BETWEEN 1 AND 4")
    sql.execute("DELETE FROM reference.river WHERE name IN ('Example River', 'Other River')")


@pytest.fixture(scope="module")
def sections(api, places):
    s37 = sheet(api["ann"], 1937, "1937")
    s60 = sheet(api["ann"], 1960, "1960")
    old, _ = trace(api["ann"], s37, line(SOUTH, NORTH), as_of="1937")
    new, _ = trace(api["ann"], s60, line(SOUTH, NORTH), as_of="1960")
    far, _ = trace(api["ann"], s37, line(*FAR), as_of="1937")
    return {"old": old, "new": new, "far": far}


def test_counties_as_they_stood_at_the_line_s_date(api, sections):
    p = api["ann"].get(f"/sections/{sections['old']}/places")
    assert p["as_of"] == "1937-01-01"
    assert [(c["name"], c["state"]) for c in p["counties"]] == [("Sample", "New Example")]
    assert p["counties"][0]["km"] == pytest.approx(55.6, abs=1)
    assert [(s["name"], round(s["km"])) for s in p["states"]] == [("New Example", 56)]

    later = api["ann"].get(f"/sections/{sections['new']}/places")
    assert later["as_of"] == "1960-01-01"
    assert sorted(c["name"] for c in later["counties"]) == ["Later", "Sample"]


def test_towns_near_the_line_with_their_distance_nearest_first(api, sections):
    p = api["ann"].get(f"/sections/{sections['old']}/places")
    assert [t["name"] for t in p["towns"]] == ["Northtown", "Farville"]          # Away is past 25 km
    north, far = p["towns"]
    assert north["km_from_line"] == pytest.approx(1.0, abs=0.1)
    assert far["km_from_line"] == pytest.approx(12.8, abs=0.3)
    assert north["along"] == pytest.approx(0.9, abs=0.02)                       # near the north end
    assert (north["state"], north["county"]) == ("New Example", "Sample")
    wider = api["ann"].get(f"/sections/{sections['old']}/places", within_km=50)
    assert [t["name"] for t in wider["towns"]] == ["Northtown", "Farville", "Away"]


def test_rivers_crossed_and_what_each_list_rests_on(api, sections):
    p = api["ann"].get(f"/sections/{sections['old']}/places")
    assert [r["name"] for r in p["rivers"]] == ["Example River"]
    assert p["within_km"] == 25
    assert p["sources"]["towns"]["present_day"] is True
    assert p["sources"]["counties"]["present_day"] is False
    assert p["sources"]["rivers"]["present_day"] is True


def test_places_of_a_section_store_does_not_draw(api, places):
    api["ann"].get("/sections/00000000-0000-0000-0000-00000000dead/places", expect=404)
    api["ann"].get(f"/sections/{'0' * 8}-0000-0000-0000-000000000000/places", within_km=500, expect=422)


def ids(api, **params):
    return {f["properties"]["section_id"] for f in api["ann"].get("/sections", limit=10000, **params)["features"]}


def test_sections_near_a_point(api, sections):
    found = ids(api, near="-79.99,40.45,2")
    assert {sections["old"], sections["new"]} <= found and sections["far"] not in found
    assert sections["old"] not in ids(api, near="-79.5,40.2,5")


def test_sections_by_county_and_state_as_they_stood(api, sections):
    # Later County exists from 1950: the 1960 line is in it, the 1937 line is not
    later = ids(api, county="later")
    assert sections["new"] in later and sections["old"] not in later
    assert {sections["old"], sections["new"]} <= ids(api, county="Sample", state="new example")
    assert sections["far"] not in ids(api, state="New Example")
    assert sections["far"] in ids(api, state="Other Example")


def test_sections_crossing_a_river(api, sections):
    crossing = ids(api, crosses_river="example river")
    assert {sections["old"], sections["new"]} <= crossing and sections["far"] not in crossing


def test_a_place_and_an_attribute_narrow_together(api, sections):
    # Both lines run through the same county; only one has a 10 inch diameter, in mm.
    journal_claim(api["ann"], sections["new"], "diameter", None, by("1960"), value_num=254, value_unit="mm")
    both = ids(api, county="Sample", has="diameter:10")
    assert sections["new"] in both and sections["old"] not in both
    assert sections["new"] not in ids(api, state="Other Example", has="diameter:10")


def test_bad_near_is_refused(api):
    api["ann"].get("/sections", near="here", expect=422)


def test_places_by_name(api, places):
    found = api["ann"].get("/places", q="northtown")
    assert [(p["name"], p["county"]) for p in found] == [("Northtown", "Elsewhere"), ("Northtown", "Sample")]
    assert {"lon", "lat", "state"} <= found[0].keys()
    assert api["ann"].get("/places", q="Northtown", state="nowhere") == []


def test_a_section_with_no_date_is_placed_in_the_last_counties(api, places):
    s = sheet(api["ann"], 1937, "1937")
    r = api["ann"].post("/bundles", {
        "citations": [{"ref": "c", "source": s}],
        "features": [{"ref": "f", "kind": "section", "network": "gas"}],
        "claims": [{"feature": "f", "attribute": "route", "value_geom": line(SOUTH, NORTH),
                    "citations": [{"citation": "c", "role": "map_shows"}]}]})
    p = api["ann"].get(f"/sections/{r['ids']['f']}/places")
    assert p["as_of"] is None
    assert sorted(c["name"] for c in p["counties"]) == ["Later", "Sample"]       # as they stood in 2000
