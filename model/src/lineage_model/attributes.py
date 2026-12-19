"""The attribute registry (docs/model.md, "Attributes"). The migrations seed the same rows;
a test checks the two agree."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Attribute:
    key: str
    value_type: str  # text | quantity | enum | geometry | feature
    cardinality: str  # one | many, at a single instant
    feature_kinds: tuple[str, ...]
    networks: tuple[str, ...] | None = None  # None: any
    enum_values: tuple[str, ...] | None = None
    # True when a section has one value for its whole life: a pipe relaid at a new size is a
    # new section. Two different values on one section then disagree whatever their dates.
    fixed_for_life: bool = False
    base_unit: str | None = None


ATTRIBUTES: dict[str, Attribute] = {a.key: a for a in [
    Attribute("name", "text", "one", ("line", "section", "station")),
    Attribute("owner", "text", "many", ("line", "section", "station")),
    Attribute("operator", "text", "one", ("line", "section", "station")),
    # No allowed values yet, so every commodity claim is refused. Values come when we agree what
    # it adds to `network` (natural vs manufactured gas, crude vs products); see docs/model.md.
    Attribute("commodity", "enum", "one", ("line", "section"), None, ()),
    Attribute("status", "enum", "one", ("line", "section", "station", "node", "edge"), None,
              ("proposed", "permitted", "under_construction", "operational", "maintenance", "decommissioned")),
    Attribute("route", "geometry", "one", ("section",)),
    Attribute("location", "geometry", "one", ("station", "node")),
    Attribute("diameter", "quantity", "one", ("section",), ("gas", "oil", "refined", "water"),
              fixed_for_life=True, base_unit="in"),
    Attribute("voltage", "quantity", "one", ("section",), ("electric",)),
    Attribute("gauge", "quantity", "one", ("section",), ("road",)),
    Attribute("lanes", "quantity", "one", ("section",), ("road",)),
    Attribute("station_kind", "enum", "one", ("station",), None,
              ("pump", "compressor", "substation", "terminal", "intake", "delivery")),
    Attribute("serves", "feature", "many", ("station",)),
    Attribute("flow_direction", "enum", "one", ("edge",), None, ("forward", "reverse", "both")),
]}

