"""store.section_attribute: one row per accepted claim that describes a drawn section, its
own, those it takes through confirmed `same_as` and `split_into`, and its line's name, owner
and operator, with when each was seen, when it may have held and whether it disagrees with
another. All data here is made up (L-0009)."""

from __future__ import annotations

import datetime as dt

import psycopg
import pytest
from lineage_model import began, began_between, by
from test_scenarios import HOBBS, JAL, MID, SHEET_1937, journal_claim, line, removal, sheet, trace

D = dt.date


def section(api, network="gas"):
    s = sheet(api, 1937, SHEET_1937)
    return trace(api, s, line(HOBBS, JAL), as_of=SHEET_1937, network=network)[0]


def new_line(api):
    return str(api.post("/bundles", {"features": [{"ref": "line", "kind": "line", "network": "gas"}]})["ids"]["line"])


def join(api, s, ln):
    api.post("/bundles", {"links": [{"from": s, "to": ln, "relation": "part_of", "status": "confirmed"}]})


def fact(api, feature, attribute, value, when=None, **kw):
    """A claim a journal states: text, or a number with `value_unit`."""
    if isinstance(value, (int, float)):
        kw["value_num"], value = value, None
    return journal_claim(api, feature, attribute, value, when or by("1937"), **kw)


def undated(api, feature, attribute, value):
    r = api.post("/bundles", {
        "sources": [{"ref": "j", "kind": "issue", "title": "made-up journal"}],
        "citations": [{"ref": "c", "source": "j"}],
        "claims": [{"ref": "k", "feature": feature, "attribute": attribute, "value_text": value,
                    "citations": [{"citation": "c", "role": "states"}]}]})
    return str(r["ids"]["k"])


ROWS = """SELECT attribute_key, coalesce(value_text, trim_scale(value_num)::text || coalesce(' ' || value_unit, ''))
                 AS value, trim_scale(value_norm) AS norm,
                 lower(seen) AS seen_from, upper(seen) - 1 AS seen_to,
                 lower(may_hold) AS from, upper(may_hold) - 1 AS to, isempty(may_hold) AS never,
                 conflict, claim_id::text, inherited, from_line
          FROM {source}
          WHERE section_id = %s AND (%s::text IS NULL OR attribute_key = %s)
          ORDER BY attribute_key, value, seen_from NULLS FIRST, claim_id"""


def kept(sql, s, attribute=None):
    """What store keeps for a section, by value, with its ranges as first and last day,
    after checking it is what a rebuild would give."""
    args = (s, attribute, attribute)
    out = sql.execute(ROWS.format(source="store.section_attribute"), args).fetchall()
    assert out == sql.execute(ROWS.format(source="store.section_attribute_rows(ARRAY[%s::uuid])"),
                              (s, *args)).fetchall()
    return out


def values(sql, s, attribute):
    return [r["value"] for r in kept(sql, s, attribute)]


def test_an_accepted_claim_gives_a_row_and_a_candidate_none(api, sql):
    s = section(api["ann"])
    k = fact(api["ann"], s, "operator", "Acme Pipe Co.")
    fact(api["cite"], s, "operator", "Delta Gas Co.")             # a tool's claim waits as a candidate
    [r] = kept(sql, s, "operator")
    assert (r["value"], r["claim_id"], r["inherited"], r["from_line"], r["conflict"]) == (
        "Acme Pipe Co.", k, False, False, False)


def test_a_route_gives_no_row(api, sql):
    s = section(api["ann"])
    assert {r["attribute_key"] for r in kept(sql, s)} == {"status"}


def test_a_line_traced_as_gone_has_no_rows(api, sql):
    s = section(api["ann"])
    rm, _ = removal(api["ann"], line(HOBBS, JAL), s)
    fact(api["ann"], rm, "operator", "Acme Pipe Co.")
    assert kept(sql, rm) == []


def test_a_section_never_drawn_has_no_rows(api, sql):
    s = section(api["trace"])                                     # route still a candidate
    assert kept(sql, s) == []


def test_a_merged_section_has_no_rows_and_lends_its_claims(api, sql):
    kept_one, merged = section(api["ann"]), section(api["ann"])
    k = fact(api["ann"], merged, "operator", "Acme Pipe Co.")
    link = api["trace"].post("/bundles", {"links": [{"ref": "l", "from": merged, "to": kept_one,
                                                     "relation": "same_as", "score": 0.9}]})["ids"]["l"]
    api["ann"].post(f"/links/{link}/reviews", {"verdict": "confirm"})
    assert kept(sql, merged) == []
    [r] = kept(sql, kept_one, "operator")
    assert (r["claim_id"], r["inherited"], r["from_line"]) == (k, True, False)


def test_a_sections_own_operator_keeps_its_lines_out_and_owners_combine(api, sql):
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    fact(api["ann"], s, "operator", "Delta Gas Co.")
    fact(api["ann"], ln, "owner", "Acme Pipe Co.")
    fact(api["ann"], s, "owner", "Delta Gas Co.")
    assert [(r["value"], r["from_line"]) for r in kept(sql, s, "operator")] == [("Delta Gas Co.", False)]
    assert [(r["value"], r["from_line"], r["conflict"]) for r in kept(sql, s, "owner")] == [
        ("Acme Pipe Co.", True, False), ("Delta Gas Co.", False, False)]


def test_a_section_takes_its_lines_operator_but_not_its_status(api, sql):
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    k = fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    fact(api["ann"], ln, "name", "Example line")
    fact(api["ann"], ln, "status", "operational")
    rows = kept(sql, s)
    assert sorted((r["attribute_key"], r["value"], r["from_line"]) for r in rows) == [
        ("name", "Example line", True), ("operator", "Acme Pipe Co.", True), ("status", "operational", False)]
    assert next(r for r in rows if r["attribute_key"] == "operator")["claim_id"] == k


def test_an_operator_two_merges_back_is_the_sections_own(api, sql):
    a, b, c, ln = section(api["ann"]), section(api["ann"]), section(api["ann"]), new_line(api["ann"])
    fact(api["ann"], a, "operator", "Delta Gas Co.")
    for frm, to in ((a, b), (b, c)):
        link = api["trace"].post("/bundles", {"links": [{"ref": "l", "from": frm, "to": to,
                                                         "relation": "same_as", "score": 0.9}]})["ids"]["l"]
        api["ann"].post(f"/links/{link}/reviews", {"verdict": "confirm"})
    join(api["ann"], c, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    assert [(r["value"], r["inherited"], r["from_line"]) for r in kept(sql, c, "operator")] == [
        ("Delta Gas Co.", True, False)]


def test_two_sizes_disagree_whatever_their_years(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 6, by("1910"), value_unit="in")
    fact(api["ann"], s, "diameter", 20, by("1925"), value_unit="in")
    assert [(r["value"], r["conflict"]) for r in kept(sql, s, "diameter")] == [("20 in", True), ("6 in", True)]


def test_inches_and_millimetres_of_one_size_agree(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 10, value_unit="in")
    fact(api["ann"], s, "diameter", 254, value_unit="mm")
    assert [(r["value"], r["norm"], r["conflict"]) for r in kept(sql, s, "diameter")] == [
        ("10 in", 10, False), ("254 mm", 10, False)]


def test_a_size_is_for_the_whole_life(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 10, by("1950"), value_unit="in")
    [r] = kept(sql, s, "diameter")
    assert (r["seen_from"], r["seen_to"], r["from"], r["to"]) == (D(1950, 1, 1), D(1950, 12, 31), None, None)


def unitless_size(sql, s, like, value):
    sql.execute("ALTER TABLE store.claim DISABLE TRIGGER claim_fits_attribute")
    try:
        with sql.transaction():
            new = sql.execute("""INSERT INTO store.claim (feature_id, attribute_key, value_num, status, asserted_by)
                                 SELECT feature_id, attribute_key, %s, status, asserted_by FROM store.claim
                                 WHERE id = %s RETURNING id""", (value, like)).fetchone()["id"]
            sql.execute("""INSERT INTO store.claim_citation (claim_id, citation_id, role)
                           SELECT %s, citation_id, role FROM store.claim_citation WHERE claim_id = %s""", (new, like))
    finally:
        sql.execute("ALTER TABLE store.claim ENABLE TRIGGER claim_fits_attribute")


def size_claim(sql, s):
    return sql.execute("SELECT id FROM store.claim WHERE feature_id = %s AND attribute_key = 'diameter'",
                       (s,)).fetchone()["id"]


def test_a_size_without_a_unit_disagrees_with_a_different_number(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 12, value_unit="in")
    unitless_size(sql, s, size_claim(sql, s), 10)
    assert [(r["value"], r["norm"], r["conflict"]) for r in kept(sql, s, "diameter")] == [
        ("10", None, True), ("12 in", 12, True)]


def test_a_size_without_a_unit_agrees_with_the_same_number(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 12, value_unit="in")
    unitless_size(sql, s, size_claim(sql, s), 12)
    assert [(r["value"], r["norm"], r["conflict"]) for r in kept(sql, s, "diameter")] == [
        ("12", None, False), ("12 in", 12, False)]


def test_two_owners_at_once_are_joint(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "owner", "Acme Pipe Co.")
    fact(api["ann"], s, "owner", "Delta Gas Co.")
    assert {r["conflict"] for r in kept(sql, s, "owner")} == {False}


def test_operators_seen_in_one_year_disagree_and_in_two_years_follow_each_other(api, sql):
    s, t = section(api["ann"]), section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], s, "operator", "Delta Gas Co.", by("1937"))
    fact(api["ann"], t, "operator", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], t, "operator", "Delta Gas Co.", by("1945"))
    assert {r["conflict"] for r in kept(sql, s, "operator")} == {True}
    assert {r["conflict"] for r in kept(sql, t, "operator")} == {False}


def test_a_lines_two_operators_disagree_on_a_section_without_its_own(api, sql):
    s, own, ln = section(api["ann"]), section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    join(api["ann"], own, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    fact(api["ann"], ln, "operator", "Delta Gas Co.")
    fact(api["ann"], own, "operator", "Delta Gas Co.")
    assert [(r["from_line"], r["conflict"]) for r in kept(sql, s, "operator")] == [(True, True), (True, True)]
    assert [(r["from_line"], r["conflict"]) for r in kept(sql, own, "operator")] == [(False, False)]


def test_an_undated_operator_disagrees_with_a_dated_one_and_may_hold_any_time(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    undated(api["ann"], s, "operator", "Delta Gas Co.")
    rows = {r["value"]: r for r in kept(sql, s, "operator")}
    assert rows["Acme Pipe Co."]["conflict"] and rows["Delta Gas Co."]["conflict"]
    d = rows["Delta Gas Co."]
    assert (d["seen_from"], d["seen_to"], d["from"], d["to"], d["never"]) == (None, None, None, None, False)


@pytest.mark.parametrize(("when", "seen", "may_hold"), [
    (by("1937"), (D(1937, 1, 1), D(1937, 12, 31)), (None, None)),
    (began("1931-05"), (D(1931, 5, 31), D(1931, 5, 31)), (D(1931, 5, 1), None)),
    (began_between("1955-06-30", "1960"), (D(1960, 12, 31), D(1960, 12, 31)), (D(1955, 6, 30), None)),
])
def test_seen_and_may_hold_follow_the_dates_a_source_gives(api, sql, when, seen, may_hold):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", when)
    [r] = kept(sql, s, "operator")
    assert ((r["seen_from"], r["seen_to"]), (r["from"], r["to"])) == (seen, may_hold)


def test_an_owner_with_an_end_may_hold_until_then(api, sql):
    s = section(api["ann"])
    r = api["ann"].post("/bundles", {
        "sources": [{"ref": "j", "kind": "filing", "title": "made-up deed"}],
        "citations": [{"ref": "c", "source": "j"}],
        "claims": [{"feature": s, "attribute": "owner", "value_text": "Acme Pipe Co.",
                    "valid_edtf": "1931/1948", "start_earliest": "1931-01-01", "start_latest": "1931-12-31",
                    "end_earliest": "1948-01-01", "end_latest": "1948-12-31",
                    "citations": [{"citation": "c", "role": "states"}]}]})
    assert r["created"]
    [row] = kept(sql, s, "owner")
    assert (row["from"], row["to"]) == (D(1931, 1, 1), D(1948, 12, 31))


def test_the_rows_are_kept_and_rebuilt_by_command(api, database_url, sql, monkeypatch, capsys):
    from conftest import DIFFERENCE

    from lineage_store import cli
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.")
    with sql.transaction():   # damage the rows, as only a rebuild may write them
        sql.execute("SELECT set_config('lineage.section_attribute_rebuild', 'on', true)")
        sql.execute("DELETE FROM store.section_attribute WHERE section_id = %s AND attribute_key = 'status'", (s,))
        sql.execute("UPDATE store.section_attribute SET conflict = true WHERE section_id = %s", (s,))
    assert sql.execute(DIFFERENCE).fetchone()["n"] > 0
    monkeypatch.setenv("DATABASE_URL", database_url)
    for _ in range(2):
        cli.main(["attributes", "rebuild"])
        n = sql.execute("SELECT count(*) AS n FROM store.section_attribute").fetchone()["n"]
        assert f"rebuilt {n} section attribute rows" in capsys.readouterr().out
        assert sql.execute(DIFFERENCE).fetchone()["n"] == 0


@pytest.mark.parametrize("statement", [
    "INSERT INTO store.section_attribute SELECT * FROM store.section_attribute LIMIT 1",
    "UPDATE store.section_attribute SET conflict = NOT conflict",
    "DELETE FROM store.section_attribute",
    "TRUNCATE store.section_attribute",
])
def test_nobody_else_writes_the_rows(sql, statement):
    with pytest.raises(psycopg.errors.RaiseException, match="kept by store"):
        sql.execute(statement)


def test_the_kept_rows_have_no_history(sql):
    assert not sql.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid = 'store.section_attribute'::regclass
                              AND tgname = 'audit'""").fetchone()


def test_split_pieces_take_the_parents_claims_and_line(api, sql):
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    fact(api["ann"], s, "diameter", 16, value_unit="in")
    _, link = removal(api["ann"], line(MID, JAL), s, relation="overlaps", score=0.98)
    out = api["bob"].post(f"/links/{link}/reviews", {"verdict": "confirm"})
    assert kept(sql, s) == []
    for piece in (out["ended_section_id"], out["continuing_section_id"]):
        assert values(sql, str(piece), "diameter") == ["16 in"]
        assert values(sql, str(piece), "operator") == ["Acme Pipe Co."]


# Kept current as claims and links change ------------------------------------------------------

def test_accepting_adds_a_row_and_rejecting_takes_it_away(api, sql):
    s = section(api["ann"])
    k = fact(api["cite"], s, "operator", "Acme Pipe Co.")
    assert values(sql, s, "operator") == []
    api["ann"].post(f"/claims/{k}/reviews", {"verdict": "accept"})
    assert values(sql, s, "operator") == ["Acme Pipe Co."]
    api["ann"].post(f"/claims/{k}/reviews", {"verdict": "reject"})
    assert values(sql, s, "operator") == []


def test_correcting_a_size_clears_the_disagreement(api, sql):
    s = section(api["ann"])
    small = fact(api["ann"], s, "diameter", 6, by("1910"), value_unit="in")
    fact(api["ann"], s, "diameter", 20, by("1925"), value_unit="in")
    assert {r["conflict"] for r in kept(sql, s, "diameter")} == {True}
    api["bob"].post(f"/claims/{small}/reviews", {
        "verdict": "correct", "replacement": {"value_num": 20, "value_unit": "in"}})
    assert [(r["value"], r["conflict"]) for r in kept(sql, s, "diameter")] == [("20 in", False), ("20 in", False)]


def test_rejecting_a_sections_own_operator_brings_its_lines_back(api, sql):
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.")
    own = fact(api["ann"], s, "operator", "Delta Gas Co.")
    assert values(sql, s, "operator") == ["Delta Gas Co."]
    api["ann"].post(f"/claims/{own}/reviews", {"verdict": "reject"})
    assert [(r["value"], r["from_line"]) for r in kept(sql, s, "operator")] == [("Acme Pipe Co.", True)]


def test_a_lines_operator_reaches_its_sections_and_a_move_swaps_it(api, sql):
    s, p, q = section(api["ann"]), new_line(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, p)
    fact(api["ann"], p, "operator", "Acme Pipe Co.")
    fact(api["ann"], q, "operator", "Delta Gas Co.")
    assert values(sql, s, "operator") == ["Acme Pipe Co."]
    old = sql.execute("SELECT id FROM store.feature_link WHERE from_feature_id = %s AND to_feature_id = %s",
                      (s, p)).fetchone()["id"]
    api["ann"].post("/bundles", {"reviews": [{"link": str(old), "verdict": "reject"}],
                                 "links": [{"from": s, "to": q, "relation": "part_of", "status": "confirmed"}]})
    assert values(sql, s, "operator") == ["Delta Gas Co."]


def test_a_tools_line_operator_reaches_no_section_until_accepted(api, sql):
    a, b, own, ln = section(api["ann"]), section(api["ann"]), section(api["ann"]), new_line(api["ann"])
    for s in (a, b, own):
        join(api["ann"], s, ln)
    fact(api["ann"], own, "operator", "Delta Gas Co.")
    k = fact(api["cite"], ln, "operator", "Acme Pipe Co.")
    assert values(sql, a, "operator") == [] and values(sql, b, "operator") == []
    api["ann"].post(f"/claims/{k}/reviews", {"verdict": "accept"})
    assert values(sql, a, "operator") == ["Acme Pipe Co."] == values(sql, b, "operator")
    assert values(sql, own, "operator") == ["Delta Gas Co."]


def test_moving_one_section_rewrites_only_its_rows(api, sql):
    stay, move, p, q = section(api["ann"]), section(api["ann"]), new_line(api["ann"]), new_line(api["ann"])
    join(api["ann"], stay, p)
    join(api["ann"], move, p)
    fact(api["ann"], p, "operator", "Acme Pipe Co.")

    def row_versions(s):
        return {r["ctid"] for r in sql.execute("SELECT ctid::text FROM store.section_attribute WHERE section_id = %s",
                                               (s,)).fetchall()}

    before = row_versions(stay)
    old = sql.execute("SELECT id FROM store.feature_link WHERE from_feature_id = %s AND to_feature_id = %s",
                      (move, p)).fetchone()["id"]
    api["ann"].post("/bundles", {"reviews": [{"link": str(old), "verdict": "reject"}],
                                 "links": [{"from": move, "to": q, "relation": "part_of", "status": "confirmed"}]})
    assert row_versions(stay) == before
    assert values(sql, move, "operator") == []


@pytest.mark.parametrize("keep", ["to", "from"])
def test_confirming_a_merge_moves_the_claims_to_the_one_kept(api, sql, keep):
    a, b = section(api["ann"]), section(api["ann"])
    fact(api["ann"], a, "operator", "Acme Pipe Co.")
    link = api["trace"].post("/bundles", {"links": [{"ref": "l", "from": a, "to": b, "relation": "same_as",
                                                     "score": 0.9}]})["ids"]["l"]
    api["ann"].post(f"/links/{link}/reviews", {"verdict": "confirm", "keep": keep})
    gone, kept_one = (a, b) if keep == "to" else (b, a)
    assert kept(sql, gone) == []
    assert values(sql, kept_one, "operator") == ["Acme Pipe Co."]
    assert {r["attribute_key"] for r in kept(sql, kept_one)} == {"operator", "status"}


def test_a_bundle_writing_the_size_before_the_route_keeps_the_size(api, sql):
    s37 = sheet(api["ann"], 1937, SHEET_1937)
    r = api["ann"].post("/bundles", {
        "citations": [{"ref": "c", "source": s37}],
        "features": [{"ref": "f", "kind": "section", "network": "gas"}],
        "claims": [
            {"feature": "f", "attribute": "diameter", "value_num": 8, "value_unit": "in",
             "citations": [{"citation": "c", "role": "states"}]},
            {"feature": "f", "attribute": "route", "value_geom": line(HOBBS, JAL),
             "citations": [{"citation": "c", "role": "map_shows"}]}]})
    assert values(sql, str(r["ids"]["f"]), "diameter") == ["8 in"]


def test_a_rejected_route_takes_every_row_and_a_new_one_brings_them_back(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 8, value_unit="in")
    route = sql.execute("SELECT id FROM store.claim WHERE feature_id = %s AND attribute_key = 'route'",
                        (s,)).fetchone()["id"]
    api["ann"].post(f"/claims/{route}/reviews", {"verdict": "reject"})
    assert kept(sql, s) == []
    cite = sql.execute("SELECT citation_id FROM store.claim_citation WHERE claim_id = %s", (route,)).fetchone()
    api["ann"].post("/bundles", {"claims": [{"feature": s, "attribute": "route", "value_geom": line(HOBBS, MID),
                                             "citations": [{"citation": str(cite["citation_id"]),
                                                            "role": "map_shows"}]}]})
    assert {r["attribute_key"] for r in kept(sql, s)} == {"diameter", "status"}


def test_a_line_traced_as_gone_written_claim_first_keeps_no_rows(api, sql):
    """The decommissioned claim is written, then the citation that makes it a removal."""
    s37, s60 = sheet(api["ann"], 1937, SHEET_1937), sheet(api["ann"], 1960, "1960")
    r = api["ann"].post("/bundles", {
        "citations": [{"ref": "c37", "source": s37}, {"ref": "c60", "source": s60}],
        "features": [{"ref": "rm", "kind": "section", "network": "gas"}],
        "claims": [
            {"feature": "rm", "attribute": "route", "value_geom": line(HOBBS, JAL),
             "citations": [{"citation": "c37", "role": "map_shows"}]},
            {"feature": "rm", "attribute": "status", "value_text": "decommissioned",
             "citations": [{"citation": "c60", "role": "map_omits"}]}]})
    assert kept(sql, str(r["ids"]["rm"])) == []


def test_a_status_set_straight_in_the_database_is_followed(api, sql):
    """As QGIS does: an UPDATE of a claim's status by a mapped role, not through the API."""
    s = section(api["ann"])
    k = fact(api["cite"], s, "operator", "Acme Pipe Co.")
    sql.execute("UPDATE store.claim SET status = 'accepted' WHERE id = %s", (k,))
    assert values(sql, s, "operator") == ["Acme Pipe Co."]


def test_a_claim_moved_to_another_section_moves_its_row(api, sql):
    a, b = section(api["ann"]), section(api["ann"])
    k = fact(api["ann"], a, "operator", "Acme Pipe Co.")
    sql.execute("UPDATE store.claim SET feature_id = %s WHERE id = %s", (b, k))
    assert values(sql, a, "operator") == [] and values(sql, b, "operator") == ["Acme Pipe Co."]


# When a value may have held, between its neighbours -----------------------------------------

def spans(sql, s, attribute):
    return {r["value"]: (r["from"], r["to"]) for r in kept(sql, s, attribute)}


def test_operators_in_turn_may_hold_until_the_next_was_seen(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], s, "operator", "Delta Gas Co.", by("1945"))
    assert spans(sql, s, "operator") == {"Acme Pipe Co.": (None, D(1945, 12, 31)),
                                         "Delta Gas Co.": (D(1937, 1, 1), None)}


def test_three_operators_cap_only_their_neighbours(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], s, "operator", "Delta Gas Co.", by("1945"))
    fact(api["ann"], s, "operator", "Example Gas Co.", by("1950"))
    assert spans(sql, s, "operator") == {"Acme Pipe Co.": (None, D(1945, 12, 31)),
                                         "Delta Gas Co.": (D(1937, 1, 1), D(1950, 12, 31)),
                                         "Example Gas Co.": (D(1945, 1, 1), None)}


def test_owners_and_sizes_are_not_capped(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "owner", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], s, "owner", "Delta Gas Co.", by("1945"))
    fact(api["ann"], s, "diameter", 6, by("1937"), value_unit="in")
    fact(api["ann"], s, "diameter", 8, by("1945"), value_unit="in")
    assert set(spans(sql, s, "owner").values()) == {(None, None)}
    assert set(spans(sql, s, "diameter").values()) == {(None, None)}


def test_an_undated_operator_neither_caps_nor_is_capped(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    undated(api["ann"], s, "operator", "Delta Gas Co.")
    assert spans(sql, s, "operator") == {"Acme Pipe Co.": (None, None), "Delta Gas Co.": (None, None)}


def test_a_lines_operators_cap_each_other_on_its_sections(api, sql):
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    fact(api["ann"], ln, "operator", "Acme Pipe Co.", by("1937"))
    fact(api["ann"], ln, "operator", "Delta Gas Co.", by("1945"))
    assert spans(sql, s, "operator") == {"Acme Pipe Co.": (None, D(1945, 12, 31)),
                                         "Delta Gas Co.": (D(1937, 1, 1), None)}


def test_rejecting_the_later_operator_widens_the_earlier_again(api, sql):
    s = section(api["ann"])
    fact(api["ann"], s, "operator", "Acme Pipe Co.", by("1937"))
    later = fact(api["ann"], s, "operator", "Delta Gas Co.", by("1945"))
    api["ann"].post(f"/claims/{later}/reviews", {"verdict": "reject"})
    assert spans(sql, s, "operator") == {"Acme Pipe Co.": (None, None)}
