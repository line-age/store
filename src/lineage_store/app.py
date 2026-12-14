"""The store API, v0 (docs/plan.md, "The API, v0"). Small and boring on purpose."""


import datetime as dt
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response
from lineage_model import (
    AgentIn,
    AttributeFilter,
    Bundle,
    BundleResult,
    CitationRequestDone,
    CitationRequestIn,
    ClaimReviewIn,
    FeatureKind,
    LinkReviewIn,
    SectionSort,
)

from . import reads, writes
from .auth import Authenticator, Principal
from .config import Settings
from .db import Database

MAX_FEATURES = 200   # full features in one answer


def _bbox(text: str | None) -> tuple[float, float, float, float] | None:
    if not text:
        return None
    try:
        minx, miny, maxx, maxy = (float(x) for x in text.split(","))
    except ValueError:
        raise HTTPException(422, "bbox is minx,miny,maxx,maxy in WGS 84") from None
    return minx, miny, maxx, maxy


def _near(text: str | None) -> tuple[float, float, float] | None:
    if not text:
        return None
    try:
        lon, lat, km = (float(x) for x in text.split(","))
    except ValueError:
        raise HTTPException(422, "near is lon,lat,km in WGS 84") from None
    return lon, lat, km


def _ids(text: str) -> list[uuid.UUID]:
    try:
        ids = [uuid.UUID(x.strip()) for x in text.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(422, "ids are feature ids, comma-separated") from None
    if not 1 <= len(ids) <= MAX_FEATURES:
        raise HTTPException(422, f"ask for 1 to {MAX_FEATURES} features at once")
    return ids


def _parsed(parse, given):
    try:
        return parse(given)
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


def create_app(settings: Settings | None = None, authenticator: Authenticator | None = None) -> FastAPI:
    settings = settings or Settings()
    state: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = Database(settings.database_url)
        state["db"] = db
        state["auth"] = authenticator or Authenticator(db, settings.github_teams, settings.github_api,
                                                       settings.auth_cache_seconds)
        if authenticator is not None:
            authenticator.db = db
        yield
        db.close()

    app = FastAPI(title="Lineage store", version="0.1.0", lifespan=lifespan)
    # A network's list is several megabytes of JSON; compressed it is a fraction of that.
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=4)

    def db() -> Database:
        return state["db"]

    def who(request: Request) -> Principal:
        return state["auth"](request)

    Who = Annotated[Principal, Depends(who)]
    Db = Annotated[Database, Depends(db)]

    @app.exception_handler(psycopg.errors.RaiseException)
    async def _rule(_, exc):  # a rule the database enforces (triggers)
        return JSONResponse(status_code=422, content={"detail": exc.diag.message_primary})

    @app.exception_handler(psycopg.errors.UniqueViolation)
    async def _unique(_, exc):
        if exc.diag.constraint_name == "feature_link_one_line":
            return JSONResponse(status_code=409, content={"detail": "that section is already in a pipeline"})
        return JSONResponse(status_code=422, content={"detail": exc.diag.message_primary})

    @app.exception_handler(psycopg.errors.IntegrityError)
    async def _integrity(_, exc):
        return JSONResponse(status_code=422, content={"detail": exc.diag.message_primary})

    @app.get("/healthz")
    def healthz(d: Db):
        with d.read() as conn:
            conn.execute("SELECT 1")
        return {"ok": True}

    @app.get("/me")
    def me(w: Who):
        return w

    # Writes -----------------------------------------------------------------------------

    @app.post("/bundles", response_model=BundleResult)
    def post_bundle(b: Bundle, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            return writes.apply_bundle(conn, w, b)

    @app.post("/agents")
    def post_agent(a: AgentIn, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            aid, created = writes.upsert_agent(conn, w, a)
        return {"id": aid, "created": created}

    @app.post("/claims/{claim_id}/reviews")
    def post_claim_review(claim_id: uuid.UUID, r: ClaimReviewIn, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            return writes.review_claim(conn, w, claim_id, r)

    @app.post("/links/{link_id}/reviews")
    def post_link_review(link_id: uuid.UUID, r: LinkReviewIn, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            return writes.review_link(conn, w, link_id, r)

    @app.post("/citation-requests")
    def post_request(r: CitationRequestIn, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            return writes.create_request(conn, w, r)

    @app.post("/citation-requests/next")
    def next_request(w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            req = writes.take_request(conn, w)
            if req is None:
                return Response(status_code=204)
            return reads.request_context(conn, req)

    @app.post("/citation-requests/{request_id}/complete")
    def complete_request(request_id: uuid.UUID, r: CitationRequestDone, w: Who, d: Db):
        with d.write(w.agent_id) as conn:
            return writes.finish_request(conn, request_id, r)

    # Reads ------------------------------------------------------------------------------

    @app.get("/sections")
    def get_sections(w: Who, d: Db, bbox: str | None = None, at: dt.date | None = None,
                     network: str | None = None, limit: int = Query(1000, le=10000),
                     include: Annotated[Literal["summary"] | None, Query(
                         description="`summary`: each row also carries its section's accepted claims, "
                                     "waiting candidates and the years it is shown")] = None,
                     near: Annotated[str | None, Query(description="lon,lat,km: within km of that point")] = None,
                     county: Annotated[str | None, Query(description="in that county, as counties stood "
                                                                     "at the section's first date")] = None,
                     state: Annotated[str | None, Query(description="in that state, the same way")] = None,
                     crosses_river: Annotated[str | None, Query(description="crosses the river of that name")] = None,
                     has: Annotated[list[str] | None, Query(
                         description="`attribute:value`, repeatable; every one must hold. A quantity is a "
                                     "number in its base unit (diameter in inches). With `at`, only values "
                                     "that may have held then; without, any value the section ever had")] = None,
                     sort: Annotated[str | None, Query(
                         description="an attribute, or `-attribute` for largest first: by the section's lowest "
                                     "value; sections whose values disagree, or with none, come last")] = None):
        place = reads.PlaceFilter(_near(near), county, state, crosses_river)
        filters = [_parsed(AttributeFilter.parse, h) for h in has or ()]
        order = _parsed(SectionSort.parse, sort) if sort else None
        with d.read() as conn:
            return reads.sections(conn, _bbox(bbox), at, network, limit, summary=include == "summary",
                                  filters=filters, sort=order, place=place)

    @app.get("/sections/{section_id}/places")
    def get_places(section_id: uuid.UUID, w: Who, d: Db,
                   within_km: Annotated[float, Query(gt=0, le=100, description="towns up to this far from "
                                                                              "the line")] = 25):
        """What is along a section: counties and states as they stood at its date, towns near
        it with their distance, rivers it crosses. The caller decides what is close."""
        with d.read() as conn:
            found = reads.places(conn, section_id, within_km)
        if found is None:
            raise HTTPException(404, "store draws no such section")
        return found

    @app.get("/places")
    def get_places_named(q: str, w: Who, d: Db, state: str | None = None, limit: int = Query(20, ge=1, le=200)):
        """Towns of that name, with where they are."""
        with d.read() as conn:
            return reads.places_named(conn, q, state, limit)

    @app.get("/features")
    def get_features(w: Who, d: Db,
                     ids: Annotated[str | None, Query(description="Comma-separated feature ids, 1 to 200; "
                                                                  "answered in that order")] = None,
                     network: str | None = None, kind: FeatureKind | None = None,
                     limit: int = Query(50, ge=1, le=MAX_FEATURES)):
        """Features in full. By `ids`, or the features of a network or a kind in id order."""
        with d.read() as conn:
            wanted = _ids(ids) if ids is not None else reads.feature_ids(conn, network, kind, limit)
            return reads.features(conn, wanted)

    @app.get("/features/{feature_id}")
    def get_feature(feature_id: uuid.UUID, w: Who, d: Db):
        with d.read() as conn:
            found = reads.features(conn, [feature_id])
        if not found:
            raise HTTPException(404, "no such feature")
        return found[0]

    @app.get("/missing")
    def get_missing(attribute: str, w: Who, d: Db, network: str | None = None,
                    limit: int = Query(1000, le=10000)):
        with d.read() as conn:
            return reads.missing(conn, attribute, network, limit)

    @app.get("/history")
    def get_history(w: Who, d: Db, network: str | None = None, feature_id: uuid.UUID | None = None,
                    attribute: str | None = None,
                    since: Annotated[dt.datetime | None, Query(description="from this time, inclusive")] = None,
                    until: Annotated[dt.datetime | None, Query(description="before this time")] = None,
                    limit: int = Query(500, ge=1, le=5000)):
        """What happened to claims, newest first: asserted, reviewed, a source added. Each
        event names who did it and what kind of agent that is."""
        with d.read() as conn:
            return reads.history(conn, network, feature_id, attribute, since, until, limit)

    @app.get("/links")
    def get_links(w: Who, d: Db, status: Literal["proposed", "confirmed", "rejected"] | None = None,
                  relation: str | None = None, network: str | None = None,
                  limit: int = Query(1000, le=10000)):
        with d.read() as conn:
            return reads.links(conn, status, relation, network, limit)

    @app.get("/citation-requests")
    def get_requests(w: Who, d: Db, status: str | None = None, limit: int = Query(100, le=1000)):
        with d.read() as conn:
            return reads.requests(conn, status, limit)

    return app
