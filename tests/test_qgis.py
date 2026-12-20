"""The QGIS project and default style that `lineage-store qgis install` puts in the database."""

from __future__ import annotations

import io
import re
import zipfile

from lineage_model import by

from lineage_store import cli
from lineage_store.qgis import (
    DEV_CONNECTION,
    DEV_CONNECTION_NO_PASSWORD,
    PROJECT_NAME,
    connection_string,
    project_qgz,
)


def test_connection_string():
    assert connection_string("db.example", 5432, "lineage", None, None) == "dbname='lineage' host=db.example port=5432"
    assert connection_string("localhost", 47119, "lineage", "u", "p").endswith("user='u' password='p'")


def test_project_is_a_qgz_with_every_layer_connected():
    qgs = zipfile.ZipFile(io.BytesIO(project_qgz("dbname='x' host=h port=1"))).read(f"{PROJECT_NAME}.qgs").decode()
    assert "host=localhost" not in qgs
    for view in ("sections", "removals", "proposed_links", "counties", "claims"):
        assert re.search(rf"<datasource>dbname='x' host=h port=1 key='\w+' [^<]*table=\"qgis\".\"{view}\"", qgs), view
    assert 'startField="time_start"' in qgs and 'endField="time_end"' in qgs
    assert "setNavigationMode" in qgs                       # the open macro
    assert "password" not in qgs


def test_install_twice(database_url, sql, monkeypatch, capsys):
    monkeypatch.setenv("DATABASE_URL", database_url)
    for _ in range(2):
        cli.main(["qgis", "install", "--host", "db.example", "--port", "5432"])
    assert "installed" in capsys.readouterr().out
    [p] = sql.execute("SELECT name, content FROM qgis.qgis_projects").fetchall()
    assert p["name"] == PROJECT_NAME and zipfile.is_zipfile(io.BytesIO(p["content"]))
    styles = sql.execute("SELECT stylename, useasdefault, styleqml::text AS qml FROM public.layer_styles "
                         "WHERE f_table_schema = 'qgis' AND f_table_name = 'sections'").fetchall()
    assert [(s["stylename"], s["useasdefault"]) for s in styles] == [(PROJECT_NAME, True)]
    assert 'startField="time_start"' in styles[0]["qml"]


def test_the_repo_file_opens_on_the_compose_database():
    from importlib import resources
    qgs = resources.files("lineage_store.qgis").joinpath("lineage.qgs").read_text()
    assert qgs.count("<datasource>" + DEV_CONNECTION) == 5  # sections, removals, proposed links, counties, claims
    assert "host=" not in qgs.replace(DEV_CONNECTION, "").replace(DEV_CONNECTION_NO_PASSWORD, "")
    assert "<DefaultViewExtent" in qgs and "<mapcanvas" in qgs     # opens on the US, not on 0,0
    assert 'checked="Qt::Unchecked" expanded="1" id="Counties__' in qgs     # county lines start off
    assert 'checked="Qt::Checked" expanded="1" id="Removals__' in qgs                 # removals start on
    assert "&quot;qgis&quot;.&quot;counties&quot;" in qgs or '"qgis"."counties"' in qgs
    assert "tile.openstreetmap.org" in qgs
    assert 'name="Claims behind this section"' in qgs and 'name="Claims behind this removal"' in qgs


def test_counties_view_has_the_slider_fields(sql):
    sql.execute("""INSERT INTO reference.historical_county
                   (id_num, name, full_name, state_terr, start_date, end_date, geom)
                   VALUES (1, 'LA PAZ', 'LA PAZ', 'Arizona', '1983-04-27', '2000-12-31',
                           ST_Multi(ST_MakeEnvelope(-114.7, 33.4, -113.3, 34.3, 4326)))""")
    row = sql.execute("SELECT label, time_start, time_end FROM qgis.counties WHERE county_id = 1").fetchone()
    assert row["label"] == "La Paz, Arizona"
    assert (str(row["time_start"]), str(row["time_end"])) == ("1983-04-27", "2000-12-31")
    sql.execute("DELETE FROM reference.historical_county WHERE id_num = 1")


# Diameter on the sections layer -------------------------------------------------------------

LAYER_FIELDS = ["row_id", "section_id", "geom", "label", "network", "existed_from", "existed_to", "time_start",
                "time_end", "end_status", "date_conflict", "line_id", "diameter", "has_candidates",
                "diameter_unit", "diameter_conflict"]


def shown(sql, s):
    row = sql.execute("SELECT diameter, diameter_unit, diameter_conflict FROM qgis.sections WHERE row_id = %s",
                      (s,)).fetchone()
    return (float(row["diameter"]) if row["diameter"] is not None else None, row["diameter_unit"],
            row["diameter_conflict"])


def test_the_layer_has_its_fields_in_their_places(sql):
    cols = sql.execute("""SELECT column_name, data_type FROM information_schema.columns
                          WHERE table_schema = 'qgis' AND table_name = 'sections' ORDER BY ordinal_position""").fetchall()
    assert [c["column_name"] for c in cols] == LAYER_FIELDS
    types = {c["column_name"]: c["data_type"] for c in cols}
    assert (types["diameter"], types["diameter_unit"], types["diameter_conflict"]) == ("numeric", "text", "boolean")


def test_the_style_and_project_list_the_fields_at_their_indexes():
    from importlib import resources
    for name in ("sections.qml", "lineage.qgs"):
        text = resources.files("lineage_store.qgis").joinpath(name).read_text()
        start = text.rindex("<aliases>", 0, text.index('<alias field="has_candidates"'))   # the sections layer's
        aliases = re.findall(r'<alias field="(\w+)" index="(\d+)"', text[start:text.index("</aliases>", start)])
        assert [f for f, _ in aliases] == [f for f in LAYER_FIELDS if f != "geom"], name
        assert [int(i) for _, i in aliases] == list(range(len(aliases))), name


def test_one_size_shows_as_a_number_in_inches(api, sql):
    from test_section_attributes import fact, section
    s, mm, none = section(api["ann"]), section(api["ann"]), section(api["ann"])
    fact(api["ann"], s, "diameter", 16, value_unit="in")
    fact(api["ann"], mm, "diameter", 254, value_unit="mm")
    assert shown(sql, s) == (16, "in", False)
    assert shown(sql, mm) == (10, "in", False)
    assert shown(sql, none) == (None, None, False)


def test_sizes_that_disagree_show_blank_and_flagged_until_one_is_rejected(api, sql):
    from test_section_attributes import fact, section
    s = section(api["ann"])
    small = fact(api["ann"], s, "diameter", 6, by("1910"), value_unit="in")
    fact(api["ann"], s, "diameter", 20, by("1925"), value_unit="in")
    assert shown(sql, s) == (None, None, True)
    api["ann"].post(f"/claims/{small}/reviews", {"verdict": "reject"})
    assert shown(sql, s) == (20, "in", False)


def test_one_size_in_two_units_is_not_a_disagreement(api, sql):
    from test_section_attributes import fact, section
    s = section(api["ann"])
    fact(api["ann"], s, "diameter", 10, value_unit="in")
    fact(api["ann"], s, "diameter", 254, value_unit="mm")
    assert shown(sql, s) == (10, "in", False)


def test_the_survivor_of_a_merge_shows_the_merged_sections_size(api, sql):
    from test_section_attributes import fact, section
    merged, kept_one = section(api["ann"]), section(api["ann"])
    fact(api["ann"], merged, "diameter", 12, value_unit="in")
    api["ann"].post("/bundles", {"links": [{"from": merged, "to": kept_one, "relation": "same_as",
                                            "status": "confirmed"}]})
    assert shown(sql, kept_one) == (12, "in", False)


def test_the_layer_orders_and_filters_by_what_store_keeps(api, sql):
    from test_section_attributes import fact, section
    mm, big = section(api["ann"], network="refined"), section(api["ann"], network="refined")
    fact(api["ann"], mm, "diameter", 254, value_unit="mm")
    fact(api["ann"], big, "diameter", 20, value_unit="in")
    fact(api["ann"], big, "operator", "Layer Gas Co.")
    order = [str(r["section_id"]) for r in sql.execute(
        "SELECT section_id FROM qgis.sections WHERE section_id IN (%s, %s) ORDER BY diameter", (mm, big)).fetchall()]
    assert order == [mm, big]
    # a provider filter, as QGIS sends it
    narrowed = sql.execute("""SELECT section_id FROM qgis.sections WHERE network = 'refined' AND section_id IN (
                                  SELECT section_id FROM store.section_attribute
                                  WHERE attribute_key = 'operator' AND value_text = 'Layer Gas Co.'
                                    AND may_hold @> '1940-06-01'::date)""").fetchall()
    assert [str(r["section_id"]) for r in narrowed] == [big]


def test_the_sections_layer_builds_every_row_before_a_map_window_or_an_empty_line_is_dropped(sql):
    plan = [r["QUERY PLAN"].strip() for r in sql.execute(
        "EXPLAIN SELECT row_id FROM qgis.sections WHERE geom && ST_MakeEnvelope(-100, 30, -90, 40, 4326)")]
    scan = next(i for i, line in enumerate(plan) if line.startswith("->  CTE Scan on all_rows "))
    assert "CTE all_rows" in plan and plan[scan + 1].startswith("Filter: (geom &&")
    assert "CTE rows" in plan and any(line.startswith("->  CTE Scan on rows r") for line in plan)
