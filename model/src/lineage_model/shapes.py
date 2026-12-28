"""What the store API takes and returns.

Writes come as bundles: everything one source supports, in one transaction, so a claim
never exists without its citation (I-0002). Inside a bundle, rows refer to each other by a
local `ref` (any string); a row that already exists is referred to by its UUID. Any row can
carry an external key, which makes the write idempotent: a second bundle with the same key
reuses the existing row instead of creating another.
"""

from __future__ import annotations

import datetime as dt
import uuid
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from .attributes import ATTRIBUTES, Attribute

__all__ = [
    "AgentIn",
    "AttributeFilter",
    "Bundle",
    "BundleResult",
    "CitationIn",
    "CitationRequestDone",
    "CitationRequestIn",
    "CitationRole",
    "ClaimCitationIn",
    "ClaimIn",
    "ClaimReviewIn",
    "ClaimStatus",
    "ExternalKey",
    "FeatureIn",
    "FeatureKind",
    "LinkIn",
    "LinkRelation",
    "LinkReviewIn",
    "LinkStatus",
    "Network",
    "ReplacementIn",
    "SectionPatch",
    "SectionPatched",
    "SectionRow",
    "SectionSort",
    "SectionsPatch",
    "SectionsPatched",
    "SourceIn",
    "SourceKind",
]

FeatureKind = Literal["line", "section", "station", "node", "edge"]
Network = Literal["gas", "oil", "refined", "electric", "road", "water"]
SourceKind = Literal["periodical", "issue", "map_sheet", "filing", "dataset", "web"]
CitationRole = Literal["states", "map_shows", "map_omits", "confirms"]
ClaimStatus = Literal["candidate", "accepted", "rejected"]
LinkRelation = Literal["same_as", "overlaps", "split_into", "part_of", "parallel_to"]
LinkStatus = Literal["proposed", "confirmed", "rejected"]

# A reference to another row: a local ref from the same bundle, or an existing row's UUID.
Ref = str


class ExternalKey(BaseModel):
    system: str
    key: str


class _Row(BaseModel):
    ref: str | None = None
    external_key: ExternalKey | None = None


class SourceIn(_Row):
    kind: SourceKind
    title: str
    parent: Ref | None = None
    published_edtf: str | None = None
    as_of_edtf: str | None = None
    identifier: str | None = None
    annotation_uri: str | None = None
    lane: str | None = None


class CitationIn(_Row):
    source: Ref
    locator: str | None = None
    quote: str | None = None
    url: str | None = None
    archive_url: str | None = None


class FeatureIn(_Row):
    id: uuid.UUID | None = None  # keep an id the data already has (e.g. a ULID from a GeoPackage)
    kind: FeatureKind
    network: Network
    label: str | None = None


class ClaimCitationIn(BaseModel):
    citation: Ref
    role: CitationRole
    confidence: float | None = None


class ClaimIn(_Row):
    feature: Ref
    attribute: str
    value_text: str | None = None
    value_num: float | None = None
    value_unit: str | None = None
    value_geom: dict[str, Any] | None = None  # GeoJSON geometry, WGS 84
    value_feature: Ref | None = None
    valid_edtf: str | None = None
    start_earliest: dt.date | None = None
    start_latest: dt.date | None = None
    end_earliest: dt.date | None = None
    end_latest: dt.date | None = None
    citations: list[ClaimCitationIn] = Field(min_length=1)
    # Who said it. Defaults to the writer. Naming someone else needs a token allowed to.
    asserted_by: uuid.UUID | None = None
    # Defaults: accepted when a person asserts it, candidate when a pipeline does.
    status: ClaimStatus | None = None
    request_id: uuid.UUID | None = None


class LinkIn(_Row):
    from_: Ref = Field(alias="from")
    to: Ref
    relation: LinkRelation
    status: LinkStatus = "proposed"
    score: float | None = Field(default=None, ge=0, le=1)
    citation: Ref | None = None
    asserted_by: uuid.UUID | None = None

    model_config = {"populate_by_name": True}


class BundleReviewIn(BaseModel):
    """A person's decision on an existing `part_of` link, made in a bundle so that a move
    (reject the old membership, confirm the new) or a whole proposed line is one call."""

    link: uuid.UUID
    verdict: Literal["confirm", "reject"]
    note: str | None = None


class Bundle(BaseModel):
    sources: list[SourceIn] = []
    citations: list[CitationIn] = []
    features: list[FeatureIn] = []
    claims: list[ClaimIn] = []
    # Applied after the claims and before the links, in the same transaction; a person only.
    reviews: list[BundleReviewIn] = []
    links: list[LinkIn] = []


class BundleResult(BaseModel):
    ids: dict[str, uuid.UUID]          # ref -> id
    created: dict[str, bool]           # ref -> False when an external key matched an existing row


class AgentIn(BaseModel):
    kind: Literal["person", "pipeline"]
    name: str
    github_login: str | None = None
    email: str | None = None
    pipeline: str | None = None
    external_key: ExternalKey | None = None


class ReplacementIn(BaseModel):
    """The reviewer's own claim, for a `correct` verdict. Same feature and attribute as the
    claim corrected; citations default to the corrected claim's."""
    value_text: str | None = None
    value_num: float | None = None
    value_unit: str | None = None
    value_geom: dict[str, Any] | None = None
    value_feature: uuid.UUID | None = None
    valid_edtf: str | None = None
    start_earliest: dt.date | None = None
    start_latest: dt.date | None = None
    end_earliest: dt.date | None = None
    end_latest: dt.date | None = None
    citations: list[ClaimCitationIn] | None = None


class SectionPatch(BaseModel):
    """One section's new route. `replaces` is the route claim it was drawn over: when that is no
    longer the route drawn, someone else has changed the section since. `external_key` names the
    new claim, so the same edit sent twice is made once."""
    id: uuid.UUID
    route: dict[str, Any]              # GeoJSON
    replaces: uuid.UUID
    note: str | None = None
    external_key: ExternalKey | None = None

    @model_validator(mode="after")
    def _a_line(self) -> SectionPatch:
        points = self.route.get("coordinates")
        lines = {"LineString": [points], "MultiLineString": points}.get(self.route.get("type"))
        if not lines or not isinstance(lines, list) or any(not isinstance(x, list) or len(x) < 2 for x in lines):
            raise ValueError("a route is a LineString or a MultiLineString, each line with two points or more")
        return self


class SectionsPatch(BaseModel):
    sections: list[SectionPatch] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _each_once(self) -> SectionsPatch:
        if len({s.id for s in self.sections}) < len(self.sections):
            raise ValueError("a section is given once")
        return self


class SectionPatched(BaseModel):
    id: uuid.UUID
    route_claim: uuid.UUID             # the accepted claim that holds the new route
    created: bool                      # False when the external key matched an edit already made


class SectionsPatched(BaseModel):
    sections: list[SectionPatched]


class ClaimReviewIn(BaseModel):
    verdict: Literal["accept", "reject", "correct"]
    note: str | None = None
    replacement: ReplacementIn | None = None

    @model_validator(mode="after")
    def _replacement_iff_correct(self):
        if (self.verdict == "correct") != (self.replacement is not None):
            raise ValueError("a replacement comes with a correct verdict, and only then")
        return self


class LinkReviewIn(BaseModel):
    verdict: Literal["confirm", "reject"]
    note: str | None = None
    # same_as: which trace's route is kept (scenarios, case 5). Default: the link's `to`.
    keep: Literal["from", "to"] = "to"
    # overlaps: the part of the section that ended, as GeoJSON (scenarios, case 4). Default:
    # the part within 1 km of the removal, as the stitch script measured it.
    cut: dict[str, Any] | None = None


class CitationRequestIn(BaseModel):
    feature_id: uuid.UUID
    attribute_keys: list[str] = []  # empty: anything
    priority: Literal["interactive", "background"] = "background"


class CitationRequestDone(BaseModel):
    status: Literal["done", "failed"]
    run: dict[str, Any] | None = None
    error: str | None = None


# Reads ------------------------------------------------------------------------------------


def _filterable(key: str) -> Attribute:
    a = ATTRIBUTES.get(key)
    if a is None or "section" not in a.feature_kinds:
        raise ValueError(f"no attribute {key} on a section")
    if a.value_type == "geometry":
        raise ValueError(f"{key} cannot be filtered or sorted by")
    return a


class AttributeFilter(BaseModel):
    """`/sections?has=attribute:value`: sections with that value, from store's kept rows. A
    quantity is a number in its attribute's base unit (diameter in inches), so
    `diameter:10` also finds 254 mm. With `at`, only values that may have held then."""
    attribute: str
    text: str | None = None
    number: Decimal | None = None

    @model_validator(mode="after")
    def _one_value_of_the_attributes_kind(self) -> AttributeFilter:
        a = _filterable(self.attribute)
        if (self.number is None) == (self.text is None):
            raise ValueError("a filter has a text or a number, not both and not neither")
        if (a.value_type == "quantity") != (self.number is not None):
            raise ValueError(f"{self.attribute} is {'a number' if a.value_type == 'quantity' else 'text'}")
        if a.value_type == "enum" and self.text not in (a.enum_values or ()):
            raise ValueError(f"{self.text} is not a value of {self.attribute} ({', '.join(a.enum_values or ())})")
        return self

    @classmethod
    def parse(cls, given: str) -> AttributeFilter:
        key, sep, value = given.partition(":")
        if not sep or not value:
            raise ValueError(f"a filter is attribute:value, not {given!r}")
        a = _filterable(key)
        if a.value_type != "quantity":
            return cls(attribute=key, text=value)
        try:
            number = Decimal(value)
        except InvalidOperation:
            number = None
        if number is None or not number.is_finite():
            unit = f", in {a.base_unit} and without the unit" if a.base_unit else ""
            raise ValueError(f"{key} is a number{unit}, not {value!r}")
        return cls(attribute=key, number=number)


class SectionSort(BaseModel):
    """`/sections?sort=attribute`, or `-attribute` for largest first: by the section's
    lowest value (in its base unit for a quantity); a section whose values disagree, or
    that has none, comes last either way."""
    attribute: str
    descending: bool = False

    @model_validator(mode="after")
    def _an_attribute_of_a_section(self) -> SectionSort:
        _filterable(self.attribute)
        return self

    @property
    def numeric(self) -> bool:
        return ATTRIBUTES[self.attribute].value_type == "quantity"

    @classmethod
    def parse(cls, given: str) -> SectionSort:
        return cls(attribute=given.removeprefix("-"), descending=given.startswith("-"))


class SectionRow(BaseModel):
    """The properties of one `/sections` feature, as `qgis.sections` has them."""
    row_id: uuid.UUID
    section_id: uuid.UUID
    label: str | None
    network: str
    existed_from: str | None
    existed_to: str | None
    time_start: dt.date | None
    time_end: dt.date | None
    end_status: Literal["confirmed", "proposed"] | None
    date_conflict: bool
    line_id: uuid.UUID | None
    diameter: float | None           # inches, whatever unit the sources gave; None when they disagree
    diameter_unit: str | None        # the unit `diameter` is in
    diameter_conflict: bool          # two accepted sizes disagree
    has_candidates: bool
