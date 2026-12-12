"""Two connections writing at once still leave store's kept section attributes as a rebuild
would. The first holds its upkeep open (`SET CONSTRAINTS ... IMMEDIATE` runs it before
commit, holding its locks); the second commits meanwhile, and must wait for the first and
then see its claims. All data here is made up (L-0009)."""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from test_section_attributes import fact, join, new_line, section, values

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


def test_a_membership_and_its_lines_operator_written_at_once(api, sql, database_url):
    s, ln = section(api["ann"]), new_line(api["ann"])
    k = fact(api["cite"], ln, "operator", "Acme Pipe Co.")            # waits as a candidate

    def confirm(conn):
        conn.execute("""INSERT INTO store.feature_link (from_feature_id, to_feature_id, relation, status, asserted_by)
                        VALUES (%s, %s, 'part_of', 'confirmed', %s)""", (s, ln, STORE_AGENT))

    race(database_url, confirm, lambda c: c.execute("UPDATE store.claim SET status = 'accepted' WHERE id = %s", (k,)))
    assert values(sql, s, "operator") == ["Acme Pipe Co."]


def test_a_merge_and_a_size_on_the_merged_section_written_at_once(api, sql, database_url):
    merged, kept_one, cite = section(api["ann"]), section(api["ann"]), citation(api["ann"])

    def merge(conn):
        conn.execute("""INSERT INTO store.feature_link (from_feature_id, to_feature_id, relation, status, asserted_by)
                        VALUES (%s, %s, 'same_as', 'confirmed', %s)""", (merged, kept_one, STORE_AGENT))

    race(database_url, merge, lambda c: size(c, merged, 8, cite))
    assert values(sql, kept_one, "diameter") == ["8 in"]
    assert values(sql, merged, "diameter") == []


def test_two_operators_on_a_line_and_its_member_at_once(api, sql, database_url):
    """A line-wide write and one section's own write, either order."""
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    on_line = fact(api["cite"], ln, "operator", "Acme Pipe Co.")
    own = fact(api["cite"], s, "operator", "Delta Gas Co.")

    def accept(k):
        return lambda c: c.execute("UPDATE store.claim SET status = 'accepted' WHERE id = %s", (k,))

    race(database_url, accept(on_line), accept(own))
    assert values(sql, s, "operator") == ["Delta Gas Co."]


def test_a_section_write_does_not_wait_on_a_write_open_on_its_line(api, sql, database_url):
    """One connection names the line (which updates the line's label, holding its row)
    and stays open; a write on a member section commits meanwhile. Waiting on the line
    here, while the line's own upkeep later needs the section, was a deadlock."""
    s, ln = section(api["ann"]), new_line(api["ann"])
    join(api["ann"], s, ln)
    named = fact(api["cite"], ln, "name", "Example line")
    own = fact(api["cite"], s, "operator", "Delta Gas Co.")
    with connection(database_url) as line_writer:
        line_writer.execute("UPDATE store.claim SET status = 'accepted' WHERE id = %s", (named,))
        done = threading.Event()

        def section_writer():
            with connection(database_url) as conn:
                conn.execute("UPDATE store.claim SET status = 'accepted' WHERE id = %s", (own,))
                conn.commit()
            done.set()

        t = threading.Thread(target=section_writer)
        t.start()
        t.join(5)
        assert done.is_set(), "the section's write waited on the line's open write"
        line_writer.commit()
    assert values(sql, s, "operator") == ["Delta Gas Co."]
    assert values(sql, s, "name") == ["Example line"]


def test_a_full_rebuild_and_a_write_take_turns(api, sql, database_url):
    s = section(api["ann"])
    k = fact(api["ann"], s, "operator", "Acme Pipe Co.")
    race(database_url, lambda c: c.execute("SELECT store.section_attribute_rebuild(NULL)"),
         lambda c: c.execute("UPDATE store.claim SET status = 'rejected' WHERE id = %s", (k,)))
    assert values(sql, s, "operator") == []
