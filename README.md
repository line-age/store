# store

Lineage network + evidence model, PostGIS database, and audited CRUD API.

Part of [Lineage](https://github.com/line-age/controlplane). What this component takes in,
what it puts out, and what it depends on are described in the controlplane's
[components.md](https://github.com/line-age/controlplane/blob/main/components.md#store).

Work is tracked in the [Store](https://github.com/orgs/line-age/projects/4) project. The
team lead is [@nickmarden](https://github.com/nickmarden). If that changes, the
[controlplane's table](https://github.com/line-age/controlplane#projects-and-leads) is updated first.

## What's here

| Path | What |
| --- | --- |
| [docs/model.md](docs/model.md) | the model: features, claims, citations, sources, agents, reviews, links |
| [docs/scenarios.md](docs/scenarios.md) | worked cases, from one section up; the tests follow them |
| [docs/plan.md](docs/plan.md) | the build-out plan and its decisions |
| `db/migrations/` | the schema, in plain SQL for [dbmate](https://github.com/amacneil/dbmate) |
| `model/` | `lineage-model`, the package other repos depend on: attribute registry, date helpers, API shapes |
| `src/lineage_store/` | the API (FastAPI, psycopg 3) and the `lineage-store` admin command |
| `tests/` | the scenarios and rules, against a real PostGIS |

Other repos depend on `lineage-model` or the API, never on the migrations (controlplane
L-0002).

## Running it

Everything runs as a container; the same images are what a Kubernetes deployment runs
(the `deploy` repo packages them).

```sh
docker compose up -d --build       # PostGIS on :47119, migrations, the QGIS project, the API on :47110
```

The host ports are Lineage's fixed local ports ([controlplane ports.md](https://github.com/line-age/controlplane/blob/main/ports.md));
`LINEAGE_API_PORT` and `LINEAGE_DB_PORT` move them. Admin commands run inside the API
container, which already has the database URL:

```sh
docker compose exec api lineage-store token create backport --pipeline backport@<sha> --assert-for-others
```

For working on the code itself, `uv run lineage-store serve` against the Compose database
also works.

## Images

CI publishes two public images for amd64 and arm64, from `main` (tags `main` and
`sha-<commit>`) and from `v*` git tags (`1.2.3` and `1.2`):

| Image | What it runs |
| --- | --- |
| `ghcr.io/line-age/store` | the API (default command), `lineage-store` admin commands, and the migrations: `dbmate up` |
| `ghcr.io/line-age/store-counties` | `load-counties`, the historical county lines for the QGIS project; `load-places`, the towns and rivers |

Both take the database from the environment: `DATABASE_URL` for `store`, `PG_URL` (GDAL
form) for `store-counties`. The API also reads `LINEAGE_GITHUB_TEAMS`,
`LINEAGE_GITHUB_API` and `LINEAGE_AUTH_CACHE_SECONDS`. The database must have PostGIS
available: the first migration runs `CREATE EXTENSION postgis`, so its user needs the
right to, or the extension must already be there. The `deploy` repo's Helm chart runs
these images; Compose here still runs migrations from the stock dbmate image against
`db/migrations`.

## Who can write

Every write names an agent, or the database refuses it.

- **Pipelines** use a token: `docker compose exec api lineage-store token create backport
  --pipeline backport@<sha> --assert-for-others`. The token is printed once. `--assert-for-others` lets an importer
  write claims asserted by the people whose work it carries.
- **People** send a GitHub token. They must be in one of `LINEAGE_GITHUB_TEAMS`
  (`org/team-slug`, comma-separated); their agent is created on first sight, matched by
  GitHub login. To add someone before they sign in, or fix their name or email:
  `docker compose exec api lineage-store agent add --github <login> --name "<name>" --email <email>`.
- **QGIS against PostGIS directly**: give each person a database role, and
  `docker compose exec api lineage-store role map <role> --github <login>`.

## The API

| | |
| --- | --- |
| `POST /bundles` | sources, citations, features, claims, `reviews` (a person's decisions on existing `part_of` links) and links in one transaction, with local refs and optional external keys. A person may write a claim with `found_by: <pipeline name>`: asserted by that pipeline, accepted by the person, in one write (scenarios, case 11), and add a source to a claim already in store with `claim_citations` |
| `POST /agents` | find or create an agent (importers) |
| `POST /claims/{id}/reviews` | accept, reject, or correct with a replacement claim |
| `POST /links/{id}/reviews` | confirm or reject; confirming `overlaps` splits the section; a confirmed `part_of` may be rejected (a correction) |
| `POST /citation-requests`, `POST /citation-requests/next`, `POST /citation-requests/{id}/complete` | Ask AI and bulk requests, and `cite`'s queue |
| `GET /sections` | GeoJSON from `qgis.sections`, by bbox, date and network, and by place: `near=lon,lat,km`, `county`, `state` (counties as they stood at the section's first date) and `crosses_river`. With `include=summary` each row also carries the section's accepted claims (raw, newest first, its own and those through confirmed links), cited candidates per attribute, the years of the sheets that show it, once confirmed the year of the sheet that leaves it out, and `traced_by`: the person who asserted its current route (id and name; null for a tool). `has=attribute:value` (repeatable) keeps the sections with that value in what store keeps of them: a quantity in its base unit (`has=diameter:10` also finds 254 mm), with `at` only a value that may have held then, without it any value the section ever had. `sort=attribute`, or `sort=-attribute` for largest first, orders by each section's lowest value, sections whose values disagree or with none last |
| `GET /sections/{id}/places` | what is along a section as drawn: counties and states as they stood at its date (km of line in each), towns within `within_km` (default 25, at most 100) with their distance from the line and how far along it they sit, rivers it crosses. Towns and rivers carry today's names. The caller decides what is close |
| `GET /places?q=` | towns of that name (any case), with where they are, `state` to narrow |
| `GET /features` | features in full: by `ids=a,b` (up to 200, in that order, an unknown id left out), or the features of a `network` or `kind` in id order |
| `GET /features/{id}` | one feature with its claims, citations, reviews, links and dates; `inherited_claims` are the claims it has through confirmed links, each with `inherited_from` |
| `GET /missing?attribute=diameter` | drawn sections with no accepted claim for an attribute, counting their line's name, owner and operator |
| `GET /history` | what happened to claims, newest first: asserted, reviewed, a source added; each with who did it (name and kind), by `network`, `feature_id`, `attribute`, `since` and `until` |
| `GET /links?status=proposed` | links waiting for a person; `network=` keeps those touching that network; each names who asserted it and their kind |

OpenAPI docs are at `/docs` while it runs.

## QGIS

No setup: in QGIS, **Project → Open From → PostgreSQL**, pick the connection, schema
`qgis`, project **Lineage**. It opens with the sections on a time slider (1929 to 1998, a
year a step) over OpenStreetMap. Removals still waiting for review are thick magenta lines,
from the earliest date each could have happened; once a reviewer confirms which section a
removal ended, it disappears, and that section ends instead. Proposed links and county
lines are layers you can switch on. Click a section or removal with **Identify** to see the claims behind
it: what was said, by whom, when it was valid, and the source and place it came from
(the **Claims and sources** table, related to both layers). The county lines follow the slider: each year shows the counties as they
stood then, so they match the old maps. Proposed
ends are dashed; sections whose sources disagree on dates are purple. Allow the project's
macro when QGIS asks: it puts the Temporal Controller in animated mode, which QGIS doesn't
save in projects. Without it, click the animated button in the Temporal Controller.

The county lines come from the Newberry Library's [Atlas of Historical County
Boundaries](https://digital.newberry.org/ahcb/) (free to reuse), simplified to about
100 m. Compose's `counties` service loads them into `reference.historical_county` the
first time (a ~50 MB download); `docker compose run --rm -e FORCE=1 counties` reloads.

Towns and rivers, for what is along a line, come from the USGS [Geographic Names
Information System](https://www.usgs.gov/tools/geographic-names-information-system-gnis)
(populated places, public domain; acknowledgement of the U.S. Geological Survey requested)
and [Natural Earth](https://www.naturalearthdata.com/) 1:10m rivers (public domain). Neither
is dated: they carry today's names. Compose's `places` service loads them into
`reference.place` and `reference.river` the first time (a ~50 MB download); `docker compose
run --rm -e FORCE=1 places` reloads. They are not drawn in QGIS.

The connection is the database Compose runs: host `localhost`, port `47119`, database
`lineage`, user and password `lineage`.

Adding `qgis.sections` by hand also picks up the default style (symbology, and the time
fields), though QGIS leaves the Temporal tab's *Dynamic Temporal Control* box for you to
tick.

`docker compose up` installs the project and the style. Elsewhere, run
`lineage-store qgis install --host <db host as QGIS users reach it> --port <port>`; it
leaves the user and password out unless given, so each person's own credentials apply.
The project is made in QGIS 4.2 and kept in `src/lineage_store/qgis/lineage.qgs`. That file
connects to the Compose database, so you can open it straight from the repo, change it in
QGIS and save it; `install` swaps in the real connection.

The views, if you want them directly: `qgis.sections` (time fields `time_start` and
`time_end`, key `row_id`; `diameter` in inches whatever unit the sources gave, with
`diameter_unit`, and blank with `diameter_conflict` set when two accepted sizes disagree), `qgis.removals`, `qgis.claims`, `qgis.proposed_links`, `qgis.lines`,
`qgis.rejected_traces`.

## What store keeps of each section

`store.section_attribute` has one row per accepted claim that describes a drawn section:
its own, those it takes through confirmed `same_as` and `split_into`, and its line's name,
owner and operator (a line's name or operator only when the section has none of its own).
Each row has the value, the value in its attribute's base unit (`value_norm`: diameter in
inches), when the source saw it (`seen`), when it may have held (`may_hold`), and whether
another row disagrees (`conflict`). Store keeps it as claims and links change, and refuses
any other write. QGIS filters a layer by it with a provider filter, for example:

```sql
section_id IN (SELECT section_id FROM store.section_attribute
               WHERE attribute_key = 'operator' AND value_text = 'Example Gas Co.'
                 AND may_hold @> '1925-06-01'::date)
```

`lineage-store attributes rebuild` works every row out again from the claims and links;
running it twice changes nothing, and it can run while others write: rebuilds, the one at
each commit included, take turns.

## Tests

```sh
docker compose up -d db
uv run pytest
```

Each run makes a fresh database on the server at `LINEAGE_TEST_ADMIN_URL` (default: the
Compose database) and drops it afterwards. All test data is made up (L-0009).
