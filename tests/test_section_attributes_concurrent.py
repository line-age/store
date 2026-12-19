"""Two connections writing at once still leave store's kept section attributes as a rebuild
would. The first holds its upkeep open (`SET CONSTRAINTS ... IMMEDIATE` runs it before
commit, holding its locks); the second commits meanwhile, and must wait for the first and
then see its claims. All data here is made up (L-0009)."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import psycopg
import pytest
from psycopg.rows import dict_row
from test_section_attributes import fact, section, values

from lineage_store.db import STORE_AGENT

UPKEEP_NOW = "SET CONSTRAINTS store.section_attribute_upkeep IMMEDIATE"


@contextmanager
def connection(database_url):
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        conn.execute("SELECT set_config('lineage.agent_id', %s, false)", (str(STORE_AGENT),))
        conn.commit()
        yield conn


def citation(api):
    r = api.post("/bundles", {"sources": [{"ref": "j", "kind": "issue", "title": "made-up journal"}],
                              "citations": [{"ref": "c", "source": "j"}]})
    return str(r["ids"]["c"])


def size(conn, s, inches, cite):
    k = conn.execute("""INSERT INTO store.claim (feature_id, attribute_key, value_num, value_unit, status, asserted_by)
                        VALUES (%s, 'diameter', %s, 'in', 'accepted', %s) RETURNING id""",
                     (s, inches, STORE_AGENT)).fetchone()["id"]
    conn.execute("INSERT INTO store.claim_citation (claim_id, citation_id, role) VALUES (%s, %s, 'states')",
                 (k, cite))


def race(database_url, first, second):
    """`first` writes and runs its upkeep without committing; `second` writes and commits in
    another thread; then `first` commits. Both must end committed."""
    with connection(database_url) as one:
        first(one)
        one.execute(UPKEEP_NOW)
        done = threading.Event()

        def other():
            with connection(database_url) as two:
                second(two)
                two.commit()
            done.set()

        t = threading.Thread(target=other)
        t.start()
        time.sleep(0.5)
        assert not done.is_set(), "the second write did not wait for the first"
        one.commit()
        t.join(10)
        assert done.is_set()


def test_two_sizes_written_at_once_both_disagree(api, sql, database_url):
    s, cite = section(api["ann"]), citation(api["ann"])
    race(database_url, lambda c: size(c, s, 10, cite), lambda c: size(c, s, 12, cite))
    rows = sql.execute("SELECT conflict FROM store.section_attribute WHERE section_id = %s "
                       "AND attribute_key = 'diameter'", (s,)).fetchall()
    assert [r["conflict"] for r in rows] == [True, True]


def test_a_merge_and_a_size_on_the_merged_section_written_at_once(api, sql, database_url):
    merged, kept_one, cite = section(api["ann"]), section(api["ann"]), citation(api["ann"])

    def merge(conn):
        conn.execute("""INSERT INTO store.feature_link (from_feature_id, to_feature_id, relation, status, asserted_by)
                        VALUES (%s, %s, 'same_as', 'confirmed', %s)""", (merged, kept_one, STORE_AGENT))

    race(database_url, merge, lambda c: size(c, merged, 8, cite))
    assert values(sql, kept_one, "diameter") == ["8 in"]
    assert values(sql, merged, "diameter") == []


def test_a_full_rebuild_and_a_write_take_turns(api, sql, database_url):
    s = section(api["ann"])
    k = fact(api["ann"], s, "operator", "Acme Pipe Co.")
    race(database_url, lambda c: c.execute("SELECT store.section_attribute_rebuild(NULL)"),
         lambda c: c.execute("UPDATE store.claim SET status = 'rejected' WHERE id = %s", (k,)))
    assert values(sql, s, "operator") == []


def noted(conn):
    return conn.execute("SELECT count(*) AS n FROM store.section_attribute_rebuild_queue "
                        "WHERE txid = txid_current()").fetchone()["n"]


def test_a_candidate_is_not_noted_and_an_accepted_claim_is(api, database_url):
    s, cite = section(api["ann"]), citation(api["ann"])
    with connection(database_url) as conn:
        k = conn.execute("""INSERT INTO store.claim (feature_id, attribute_key, value_num, value_unit, status,
                                                     asserted_by)
                            VALUES (%s, 'diameter', 10, 'in', 'candidate', %s) RETURNING id""",
                         (s, STORE_AGENT)).fetchone()["id"]
        conn.execute("INSERT INTO store.claim_citation (claim_id, citation_id, role) VALUES (%s, %s, 'states')",
                     (k, cite))
        assert noted(conn) == 0
        conn.execute("UPDATE store.claim SET status = 'rejected' WHERE id = %s", (k,))
        assert noted(conn) == 0
        size(conn, s, 12, cite)
        assert noted(conn) == 1
        conn.commit()


def test_a_candidate_moved_to_another_section_is_noted(api, database_url):
    s, other, cite = section(api["ann"]), section(api["ann"]), citation(api["ann"])
    with connection(database_url) as conn:
        k = conn.execute("""INSERT INTO store.claim (feature_id, attribute_key, value_num, value_unit, status,
                                                     asserted_by)
                            VALUES (%s, 'diameter', 10, 'in', 'candidate', %s) RETURNING id""",
                         (s, STORE_AGENT)).fetchone()["id"]
        conn.execute("INSERT INTO store.claim_citation (claim_id, citation_id, role) VALUES (%s, %s, 'states')",
                     (k, cite))
        conn.execute("UPDATE store.claim SET feature_id = %s WHERE id = %s", (other, k))
        assert noted(conn) == 2
        conn.commit()


def test_a_citation_turned_into_a_maps_omission_makes_a_removal(api, sql):
    s = section(api["ann"])
    gone = fact(api["ann"], s, "status", "decommissioned")
    assert "decommissioned" in values(sql, s, "status")
    sql.execute("UPDATE store.claim_citation SET role = 'map_omits' WHERE claim_id = %s", (gone,))
    assert values(sql, s, None) == []
    sql.execute("UPDATE store.claim_citation SET role = 'states' WHERE claim_id = %s", (gone,))
    assert "decommissioned" in values(sql, s, "status")


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_a_write_on_one_snapshot_is_refused(api, sql, database_url, level):
    s, cite = section(api["ann"]), citation(api["ann"])
    with connection(database_url) as conn:
        conn.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
        size(conn, s, 10, cite)
        with pytest.raises(psycopg.errors.RaiseException, match="READ COMMITTED"):
            conn.commit()
    assert values(sql, s, "diameter") == []


def test_a_write_that_waits_too_long_for_its_turn_is_told_to_try_again(api, sql, database_url, monkeypatch):
    s = section(api["ann"])
    monkeypatch.setattr("lineage_store.db.WRITE_LOCK_WAIT", "200ms")
    with connection(database_url) as holder:
        holder.execute("SELECT store.section_attribute_turn()")
        r = api["ann"].c.post("/bundles", headers=api["ann"].h, json={
            "sources": [{"ref": "j", "kind": "issue", "title": "made-up journal"}],
            "citations": [{"ref": "c", "source": "j"}],
            "claims": [{"feature": s, "attribute": "owner", "value_text": "Waiting Gas Co.",
                        "citations": [{"citation": "c", "role": "states"}]}]})
        assert r.status_code == 503 and r.headers["retry-after"] == "5"
        holder.rollback()
    assert values(sql, s, "owner") == []
    fact(api["ann"], s, "owner", "Waiting Gas Co.")
    assert values(sql, s, "owner") == ["Waiting Gas Co."]


def test_a_direct_write_that_waits_too_long_for_its_turn_fails_and_does_not_hang(api, sql, database_url):
    s = section(api["ann"])
    cite = citation(api["ann"])
    with connection(database_url) as holder, connection(database_url) as writer:
        holder.execute("SELECT store.section_attribute_turn()")
        assert writer.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "0"
        writer.execute("SELECT set_config('lineage.section_attribute_wait', '200ms', true)")
        size(writer, s, 10, cite)
        with pytest.raises(psycopg.errors.LockNotAvailable):
            writer.commit()
        holder.rollback()
    assert values(sql, s, "diameter") == []


def test_taking_a_turn_leaves_the_callers_lock_wait_as_it_was(database_url):
    with connection(database_url) as conn:
        conn.execute("SELECT store.section_attribute_turn()")
        assert conn.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "0"
        conn.rollback()
        conn.execute("SELECT set_config('lock_timeout', '3s', true)")
        conn.execute("SELECT store.section_attribute_turn()")
        assert conn.execute("SHOW lock_timeout").fetchone()["lock_timeout"] == "3s"


def test_a_deleted_merge_gives_the_claims_back(api, sql):
    kept_one, merged = section(api["ann"]), section(api["ann"])
    fact(api["ann"], merged, "operator", "Acme Pipe Co.")
    sql.execute("""INSERT INTO store.feature_link (from_feature_id, to_feature_id, relation, status, asserted_by)
                   VALUES (%s, %s, 'same_as', 'confirmed', %s)""", (merged, kept_one, STORE_AGENT))
    assert values(sql, kept_one, "operator") == ["Acme Pipe Co."] and values(sql, merged, "operator") == []
    sql.execute("DELETE FROM store.feature_link WHERE from_feature_id = %s", (merged,))
    assert values(sql, kept_one, "operator") == [] and values(sql, merged, "operator") == ["Acme Pipe Co."]
