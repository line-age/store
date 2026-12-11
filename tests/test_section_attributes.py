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


def kept(sql, s, attribute=None):
    """What store keeps for a section, by value, with its ranges as first and last day."""
    out = sql.execute(
        """SELECT attribute_key, coalesce(value_text, trim_scale(value_num)::text || coalesce(' ' || value_unit, ''))
                  AS value, trim_scale(value_norm) AS norm,
                  lower(seen) AS seen_from, upper(seen) - 1 AS seen_to,
                  lower(may_hold) AS from, upper(may_hold) - 1 AS to, isempty(may_hold) AS never,
                  conflict, claim_id, inherited, from_line
           FROM store.section_attribute_rows(ARRAY[%s::uuid])
           WHERE %s::text IS NULL OR attribute_key = %s
           ORDER BY attribute_key, value, seen_from NULLS FIRST""", (s, attribute, attribute)).fetchall()
    for r in out:
        r["claim_id"] = str(r["claim_id"])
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


def test_a_size_without_a_unit_is_not_compared(api, sql):
    """Written before units were required: it has no size in inches and disagrees with nothing."""
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 12, value_unit="in")
    old = sql.execute("SELECT id FROM store.claim WHERE feature_id = %s AND attribute_key = 'diameter'",
                      (s,)).fetchone()["id"]
    sql.execute("ALTER TABLE store.claim DISABLE TRIGGER claim_fits_attribute")
    try:
        with sql.transaction():
            sql.execute("""INSERT INTO store.claim (feature_id, attribute_key, value_num, status, asserted_by)
                           SELECT feature_id, attribute_key, 10, status, asserted_by FROM store.claim
                           WHERE id = %s""", (old,))
            sql.execute("""INSERT INTO store.claim_citation (claim_id, citation_id, role)
                           SELECT c.id, cc.citation_id, cc.role FROM store.claim c, store.claim_citation cc
                           WHERE c.feature_id = %s AND c.value_unit IS NULL AND c.attribute_key = 'diameter'
                             AND cc.claim_id = %s""", (s, old))
    finally:
        sql.execute("ALTER TABLE store.claim ENABLE TRIGGER claim_fits_attribute")
    assert [(r["value"], r["norm"], r["conflict"]) for r in kept(sql, s, "diameter")] == [
        ("10", None, False), ("12 in", 12, False)]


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


def test_the_rows_are_kept_and_rebuilt_by_command(database_url, sql, monkeypatch, capsys):
    from lineage_store import cli
    monkeypatch.setenv("DATABASE_URL", database_url)
    for _ in range(2):
        cli.main(["attributes", "rebuild"])
        assert "rebuilt" in capsys.readouterr().out
        assert sql.execute(
            """SELECT count(*) AS n FROM (
                   (SELECT * FROM store.section_attribute EXCEPT ALL SELECT * FROM store.section_attribute_rows(NULL))
                   UNION ALL
                   (SELECT * FROM store.section_attribute_rows(NULL) EXCEPT ALL SELECT * FROM store.section_attribute)
               ) d""").fetchone()["n"] == 0


@pytest.mark.parametrize("statement", [
    "INSERT INTO store.section_attribute SELECT * FROM store.section_attribute LIMIT 1",
    "UPDATE store.section_attribute SET conflict = NOT conflict",
    "DELETE FROM store.section_attribute",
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
