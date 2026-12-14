"""What a person writes from the Studio Agent: a fact a pipeline found and the person accepts
(one write, `found_by`), a source added to a claim already in store (`claim_citations`), and
what came of both, read back as history. The line and its sources are made up."""

from __future__ import annotations

from lineage_model import by
from test_scenarios import HOBBS, JAL, SHEET_1937, line, sheet, trace, valid


def page(ref="j", title="Gas Journal (made up)"):
    return {"ref": ref, "kind": "issue", "title": title}


def found(api, section, value="Example Gas Co.", found_by="cite", expect=200, **kw):
    """The bundle Studio sends when a person presses Accept on a source card."""
    return api.post("/bundles", {
        "sources": [page()],
        "citations": [{"ref": "c", "source": "j", "locator": "p. 12", "quote": f"{value} laid the line"}],
        "claims": [{"ref": "k", "feature": section, "attribute": "owner", "value_text": value,
                    **valid(by("1937")), "citations": [{"citation": "c", "role": "states", "confidence": 0.85}],
                    "found_by": found_by, **kw}]}, expect=expect)


def a_section(api):
    s = sheet(api["ann"], 1937, SHEET_1937)
    section, _ = trace(api["ann"], s, line(HOBBS, JAL), as_of=SHEET_1937)
    return section


# found_by -----------------------------------------------------------------------------------

def test_found_by_a_pipeline_accepted_by_the_person_in_one_write(api, sql):
    section = a_section(api)
    claim = str(found(api["ann"], section)["ids"]["k"])
    [c] = [c for c in api["ann"].get(f"/features/{section}")["claims"] if c["id"] == claim]
    assert (c["status"], c["asserted_by_name"], c["asserted_by_kind"]) == ("accepted", "cite", "pipeline")
    [r] = c["reviews"]
    assert (r["verdict"], r["reviewer_name"]) == ("accept", "Ann Example")
    # the write itself is the person's: the audit trail names them, not the pipeline
    who = sql.execute("SELECT a.name FROM audit.history h JOIN store.agent a ON a.id = h.agent_id "
                      "WHERE h.table_name = 'claim' AND h.new_row->>'id' = %s", (claim,)).fetchone()
    assert who["name"] == "Ann Example"


def test_found_claim_counts_as_accepted_in_the_list(api):
    section = a_section(api)
    found(api["ann"], section, value="Found Owner Co.")
    rows = api["ann"].get("/sections", include="summary", limit=10000)["features"]
    [row] = [f["properties"] for f in rows if f["properties"]["section_id"] == section]
    assert [o["value_text"] for o in row["accepted"]["owner"]] == ["Found Owner Co."]


def test_only_a_person_writes_found_by(api):
    section = a_section(api)
    r = found(api["trace"], section, expect=403)
    assert "person" in r["detail"]


def test_found_by_names_a_known_pipeline(api):
    section = a_section(api)
    assert "no pipeline" in found(api["ann"], section, found_by="nobody", expect=422)["detail"]
    # a person is not a pipeline
    assert "no pipeline" in found(api["ann"], section, found_by="Bob Example", expect=422)["detail"]


def test_found_by_is_accepted_and_asserted_by_the_finder_only(api):
    section = a_section(api)
    r = found(api["ann"], section, status="candidate", expect=422)
    assert "accepted" in r["detail"]
    bob = api["bob"].get("/me")["agent_id"]
    r = found(api["ann"], section, asserted_by=bob, expect=422)
    assert "asserted_by" in r["detail"]


def test_undo_rejects_the_found_claim(api):
    section = a_section(api)
    claim = str(found(api["ann"], section)["ids"]["k"])
    api["ann"].post(f"/claims/{claim}/reviews", {"verdict": "reject", "note": "undone"})
    [c] = [c for c in api["ann"].get(f"/features/{section}")["claims"] if c["id"] == claim]
    assert c["status"] == "rejected"
    assert [r["verdict"] for r in c["reviews"]] == ["accept", "reject"]


# claim_citations ----------------------------------------------------------------------------

def owner_claim(api, section, value="Example Gas Co."):
    r = api.post("/bundles", {
        "sources": [page("j0", "An older page (made up)")],
        "citations": [{"ref": "c0", "source": "j0"}],
        "claims": [{"ref": "k", "feature": section, "attribute": "owner", "value_text": value,
                    "citations": [{"citation": "c0", "role": "states"}]}]})
    return str(r["ids"]["k"])


def test_a_person_adds_a_source_to_a_claim_already_in_store(api):
    section = a_section(api)
    claim = owner_claim(api["ann"], section)
    api["bob"].post("/bundles", {
        "sources": [page()],
        "citations": [{"ref": "c", "source": "j", "locator": "p. 3", "quote": "Example Gas Co. owns it"}],
        "claim_citations": [{"claim": claim, "citation": "c", "role": "confirms", "confidence": 0.9}]})
    [c] = [c for c in api["ann"].get(f"/features/{section}")["claims"] if c["id"] == claim]
    assert sorted(x["role"] for x in c["citations"]) == ["confirms", "states"]
    assert c["status"] == "accepted"                     # adding a source decides nothing


def test_only_a_person_adds_a_source(api):
    section = a_section(api)
    claim = owner_claim(api["ann"], section)
    r = api["cite"].post("/bundles", {"sources": [page()], "citations": [{"ref": "c", "source": "j"}],
                                      "claim_citations": [{"claim": claim, "citation": "c", "role": "confirms"}]},
                         expect=403)
    assert "person" in r["detail"]


def test_a_rejected_claim_takes_no_new_source(api):
    section = a_section(api)
    claim = owner_claim(api["ann"], section)
    api["ann"].post(f"/claims/{claim}/reviews", {"verdict": "reject"})
    r = api["ann"].post("/bundles", {"sources": [page()], "citations": [{"ref": "c", "source": "j"}],
                                     "claim_citations": [{"claim": claim, "citation": "c", "role": "confirms"}]},
                        expect=409)
    assert "rejected" in r["detail"]


def test_adding_a_source_to_no_claim_is_refused(api):
    r = api["ann"].post("/bundles", {"sources": [page()], "citations": [{"ref": "c", "source": "j"}],
                                     "claim_citations": [{"claim": "00000000-0000-0000-0000-00000000dead",
                                                          "citation": "c", "role": "confirms"}]}, expect=404)
    assert "claim" in r["detail"]


def test_the_same_source_twice_is_refused(api):
    section = a_section(api)
    claim = owner_claim(api["ann"], section)
    cit = api["ann"].post("/bundles", {"sources": [page()], "citations": [{"ref": "c", "source": "j"}]})["ids"]["c"]
    body = {"claim_citations": [{"claim": claim, "citation": str(cit), "role": "confirms"}]}
    api["ann"].post("/bundles", body)
    api["ann"].post("/bundles", body, expect=422)


# history ------------------------------------------------------------------------------------

def test_history_of_one_fact(api):
    section = a_section(api)
    claim = owner_claim(api["ann"], section, "First Owner Co.")
    found_claim = str(found(api["bob"], section, value="Second Owner Co.")["ids"]["k"])
    api["ann"].post("/bundles", {"sources": [page()], "citations": [{"ref": "c", "source": "j", "locator": "p. 9"}],
                                 "claim_citations": [{"claim": claim, "citation": "c", "role": "confirms"}]})
    api["ann"].post(f"/claims/{found_claim}/reviews", {"verdict": "reject", "note": "undone"})

    events = api["ann"].get("/history", feature_id=section, attribute="owner")
    # newest first
    assert [(e["kind"], e.get("verdict"), e["actor"]["name"]) for e in events] == [
        ("review", "reject", "Ann Example"),
        ("citation", None, "Ann Example"),
        ("review", "accept", "Bob Example"),
        ("claim", None, "cite"),
        ("claim", None, "Ann Example"),
    ]
    first, second = events[-1], events[-2]
    assert (first["value_text"], first["status"]) == ("First Owner Co.", "accepted")
    assert (second["value_text"], second["status"], second["actor"]["kind"]) == ("Second Owner Co.", "rejected",
                                                                                  "pipeline")
    assert events[0]["note"] == "undone"
    assert events[1]["source"] == {"title": "Gas Journal (made up)", "kind": "issue", "locator": "p. 9"}
    assert all(e["feature_id"] == section and e["attribute"] == "owner" for e in events)


def test_history_filters(api):
    section = a_section(api)
    owner_claim(api["ann"], section)
    everything = api["ann"].get("/history", feature_id=section)
    assert {e["attribute"] for e in everything} == {"route", "status", "owner"}
    assert all(e["network"] == "gas" for e in everything)
    route = [e for e in everything if e["attribute"] == "route"]
    assert route and all(e["value_text"] is None for e in route)          # no geometry in history
    newest = everything[0]["at"]
    since = api["ann"].get("/history", feature_id=section, since=newest)
    assert everything[0] in since and all(e["at"] == newest for e in since)
    assert api["ann"].get("/history", feature_id=section, until="2000-01-01T00:00:00Z") == []
    assert api["ann"].get("/history", feature_id=section, network="electric") == []
    assert len(api["ann"].get("/history", feature_id=section, limit=1)) == 1


def test_history_needs_a_sign_in(client):
    assert client.get("/history").status_code == 401
