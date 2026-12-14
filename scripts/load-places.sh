#!/bin/sh
# Load towns and rivers into reference.place and reference.river, for "what is along this
# line" (GET /sections/{id}/places) and finding sections by place.
#
# Towns: USGS Geographic Names Information System, the national file of domestic names,
# feature class "Populated Place" (about 190,000). Public domain; USGS asks to be
# acknowledged. Names are today's: GNIS does not date them.
# Rivers: Natural Earth 1:10m rivers and lake centerlines, with its North American
# supplement, kept within North America. Public domain.
#
# Runs in the GDAL image (docker/counties.Dockerfile); PG_URL is a GDAL PostgreSQL
# connection ("PG:host=... dbname=..."). Does nothing if both tables already have rows,
# unless FORCE=1.
set -eu

GNIS_URL="${GNIS_URL:-https://prd-tnm.s3.amazonaws.com/StagedProducts/GeographicNames/DomesticNames/DomesticNames_National_Text.zip}"
NE_URL="${NE_URL:-https://naciscdn.org/naturalearth/10m/physical}"

count() {
    ogrinfo -ro -q -sql "SELECT COUNT(*) AS n FROM $1" "$PG_URL" | sed -n 's/.*n (Integer[0-9]*) = //p'
}

places=$(count reference.place)
rivers=$(count reference.river)
if [ "${FORCE:-0}" != 1 ] && [ "${places:-0}" -gt 0 ] && [ "${rivers:-0}" -gt 0 ]; then
    echo "reference.place has $places rows and reference.river $rivers; FORCE=1 reloads"
    exit 0
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# Towns. The file is pipe-separated with a byte-order mark; keep populated places with a
# position, as tab-separated text GDAL reads with a point per row.
curl -fsSL -o "$work/gnis.zip" "$GNIS_URL"
unzip -p "$work/gnis.zip" "Text/DomesticNames_National.txt" | awk -F'|' -v OFS='\t' '
    NR == 1 { print "gnis_id", "name", "state", "county", "lon", "lat"; next }
    $3 == "Populated Place" && $16 != "" && $17 != "" && ($16 + 0) != 0 { print $1, $2, $4, $6, $17, $16 }
' > "$work/places.tsv"
OGR_TRUNCATE=YES ogr2ogr -append -f PostgreSQL "$PG_URL" "$work/places.tsv" \
    -oo X_POSSIBLE_NAMES=lon -oo Y_POSSIBLE_NAMES=lat -oo AUTODETECT_TYPE=YES -a_srs EPSG:4326 \
    -nln reference.place -nlt POINT \
    -dialect SQLite -sql "SELECT CAST(gnis_id AS INTEGER) AS gnis_id, name, state, county, geometry FROM places"
echo "loaded $(count reference.place) towns"

# Rivers: both files, named lines only, within North America.
truncate=YES
for f in ne_10m_rivers_lake_centerlines ne_10m_rivers_north_america; do
    curl -fsSL -o "$work/$f.zip" "$NE_URL/$f.zip"
    unzip -qjo "$work/$f.zip" -d "$work/$f"
    OGR_TRUNCATE=$truncate ogr2ogr -append -f PostgreSQL "$PG_URL" "$work/$f/$f.shp" \
        -nln reference.river -nlt MULTILINESTRING -t_srs EPSG:4326 -spat -170 15 -50 75 \
        -dialect OGRSQL -sql "SELECT name FROM $f WHERE name IS NOT NULL AND name <> ''"
    truncate=NO
done
echo "loaded $(count reference.river) river lines"
