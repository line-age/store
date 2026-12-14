-- migrate:up

-- Reference data for "what is along this line": towns and rivers. Like the counties, we draw
-- and search with them and never make claims about them. Both are present-day: a town or a
-- river carries today's name, which a client says (only the counties are dated).
-- Loaded by scripts/load-places.sh.

-- Populated places from the USGS Geographic Names Information System (public domain).
CREATE TABLE reference.place (
    fid     serial PRIMARY KEY,
    gnis_id integer NOT NULL UNIQUE,
    name    text NOT NULL,
    state   text,
    county  text,
    geom    geometry(Point, 4326) NOT NULL
);
CREATE INDEX place_geom ON reference.place USING gist (geom);
CREATE INDEX place_name ON reference.place (lower(name));

-- Rivers from Natural Earth's 1:10m rivers and lake centerlines and its North American
-- supplement (public domain).
CREATE TABLE reference.river (
    fid  serial PRIMARY KEY,
    name text NOT NULL,
    geom geometry(MultiLineString, 4326) NOT NULL
);
CREATE INDEX river_geom ON reference.river USING gist (geom);
CREATE INDEX river_name ON reference.river (lower(name));

-- migrate:down

DROP TABLE reference.river;
DROP TABLE reference.place;
