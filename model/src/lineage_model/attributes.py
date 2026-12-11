"""The attribute registry (docs/model.md, "Attributes"). The migrations seed the same rows;
a test checks the two agree.

It is also the one set of rules for what a claim's value may be, shared with every client:
`contract()` writes it as JSON (`python -m lineage_model.attributes`), which Studio and its
Agent vendor and check their own writes against. Store enforces the same rules in the
database (`store.claim_fits_attribute`), so a client is never looser than store."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Attribute:
    key: str
    value_type: str  # text | quantity | enum | geometry | feature
    cardinality: str  # one | many, at a single instant
    feature_kinds: tuple[str, ...]
    networks: tuple[str, ...] | None = None  # None: any
    enum_values: tuple[str, ...] | None = None
    units: tuple[str, ...] | None = None  # quantity only; None: any unit, or none
    min_value: float | None = None  # quantity only; the value must be above it
    # True when a section has one value for its whole life: a pipe relaid at a new size is a
    # new section. Two different values on one section then disagree whatever their dates.
    fixed_for_life: bool = False
    # Quantity only: the unit values are compared and sorted in, and for each allowed unit how
    # many of it make one base unit. None: values are not converted.
    base_unit: str | None = None
    unit_factors: tuple[tuple[str, float], ...] | None = None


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
    # A bare number is refused: inches and millimetres both appear in the sources.
    Attribute("diameter", "quantity", "one", ("section",), ("gas", "oil", "refined", "water"),
              units=("in", "mm"), min_value=0, fixed_for_life=True,
              base_unit="in", unit_factors=(("in", 1), ("mm", 25.4))),
    # Units left open until there is electricity data to decide them from.
    Attribute("voltage", "quantity", "one", ("section",), ("electric",), min_value=0),
    Attribute("gauge", "quantity", "one", ("section",), ("road",), min_value=0),
    Attribute("lanes", "quantity", "one", ("section",), ("road",), min_value=0),
    Attribute("station_kind", "enum", "one", ("station",), None,
              ("pump", "compressor", "substation", "terminal", "intake", "delivery")),
    Attribute("serves", "feature", "many", ("station",)),
    Attribute("flow_direction", "enum", "one", ("edge",), None, ("forward", "reverse", "both")),
]}


def contract() -> dict[str, Any]:
    """The registry as clients read it: one entry per attribute, keys in registry order."""
    return {
        "attributes": [
            {
                "key": a.key,
                "value_type": a.value_type,
                "cardinality": a.cardinality,
                "feature_kinds": list(a.feature_kinds),
                "networks": list(a.networks) if a.networks is not None else None,
                "enum_values": list(a.enum_values) if a.enum_values is not None else None,
                "units": list(a.units) if a.units is not None else None,
                "min_value": a.min_value,
                "fixed_for_life": a.fixed_for_life,
                "base_unit": a.base_unit,
                "unit_factors": dict(a.unit_factors) if a.unit_factors is not None else None,
            }
            for a in ATTRIBUTES.values()
        ]
    }


# Sizes are compared to a thousandth of the base unit, so 254 mm and 10 in are one size.
BASE_UNIT_PLACES = 3


def in_base_unit(key: str, value: float, unit: str | None) -> float | None:
    """`value` given in `unit`, in the attribute's base unit; None when the attribute is not
    converted or the unit is not one it converts (a value written before units existed)."""
    a = ATTRIBUTES[key]
    factors = dict(a.unit_factors or ())
    if unit not in factors:
        return None
    return round(value / factors[unit], BASE_UNIT_PLACES)


if __name__ == "__main__":
    print(json.dumps(contract(), indent=2))
