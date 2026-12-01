-- Pulls the release records the schema guides use as examples.
-- Run from the guides/examples folder:  duckdb < fetch-records.sql
--
-- The script asks the Overture STAC catalog for the latest release, then uses
-- that release's file index (collections.parquet) to read only the GeoParquet
-- files whose bounding box covers each record.
INSTALL spatial; LOAD spatial;
INSTALL httpfs; LOAD httpfs;
SET s3_region = 'us-west-2';

-- Latest release, for example '2026-11-18.0'
SET VARIABLE release = (
  SELECT latest FROM read_json('https://stac.overturemaps.org/catalog.json')
);

-- One row per GeoParquet file in the release: its type, bbox, and S3 path
CREATE TEMP TABLE release_files AS
  SELECT collection AS type, bbox, assets.aws.alternate.s3.href AS href
  FROM read_parquet(
    'https://stac.overturemaps.org/' || getvariable('release') || '/collections.parquet'
  );

-- Files of type t whose bbox overlaps the given bbox
CREATE TEMP MACRO files_for(t, xmin, ymin, xmax, ymax) AS (
  SELECT list(href) FROM release_files
  WHERE type = t
    AND bbox.xmin <= xmax AND bbox.xmax >= xmin
    AND bbox.ymin <= ymax AND bbox.ymax >= ymin
);

SET VARIABLE building_files = files_for('building', -73.990, 40.745, -73.982, 40.752);
SET VARIABLE segment_files  = files_for('segment',  -73.995, 40.744, -73.975, 40.754);
SET VARIABLE place_files    = files_for('place',    -73.986, 40.748, -73.984, 40.749);
SET VARIABLE division_files = files_for('division', -73.986, 40.757, -73.985, 40.758);

-- Empire State Building
COPY (
  SELECT * REPLACE (ST_AsText(geometry) AS geometry)
  FROM read_parquet(getvariable('building_files'), hive_partitioning = 1)
  WHERE bbox.xmin > -73.990 AND bbox.xmax < -73.982
    AND bbox.ymin > 40.745 AND bbox.ymax < 40.752
    AND id = '0e8abfe5-a7f3-4e8e-b6f0-db1fb0bb5b0c'
) TO 'raw/empire-state-building.json' (FORMAT JSON, ARRAY true);

-- West 34th Street, in front of the Empire State Building
COPY (
  SELECT * REPLACE (ST_AsText(geometry) AS geometry)
  FROM read_parquet(getvariable('segment_files'), hive_partitioning = 1)
  WHERE bbox.xmin > -73.995 AND bbox.xmax < -73.975
    AND bbox.ymin > 40.744 AND bbox.ymax < 40.754
    AND id = 'e0fe7f44-2ba6-44bf-ae1e-797e39a04485'
) TO 'raw/west-34th-street.json' (FORMAT JSON, ARRAY true);

-- Starbucks Reserve, in the Empire State Building
COPY (
  SELECT * REPLACE (ST_AsText(geometry) AS geometry)
  FROM read_parquet(getvariable('place_files'), hive_partitioning = 1)
  WHERE bbox.xmin > -73.986 AND bbox.xmax < -73.984
    AND bbox.ymin > 40.748 AND bbox.ymax < 40.749
    AND id = '3e5a04fb-d588-4266-95fe-658f2f324a9b'
) TO 'raw/starbucks-reserve-empire-state-building.json' (FORMAT JSON, ARRAY true);

-- Manhattan, the locality
COPY (
  SELECT * REPLACE (ST_AsText(geometry) AS geometry)
  FROM read_parquet(getvariable('division_files'), hive_partitioning = 1)
  WHERE bbox.xmin > -73.986 AND bbox.xmax < -73.985
    AND bbox.ymin > 40.757 AND bbox.ymax < 40.758
    AND id = '84d8a97e-4624-43a4-9c7f-5c853ac90703'
) TO 'raw/manhattan.json' (FORMAT JSON, ARRAY true);
