# GeoForge GIS 4.1 + ClientCare

A responsive, installable web GIS workspace with an integrated client success and project operations centre. for cataloguing raster and vector files, inspecting metadata, viewing vector layers and managing a local geospatial data library.

## ClientCare 1.0 features
- Client CRM with explicit email-consent tracking.
- Sold-project registry linked to existing GIS catalogue dataset IDs.
- Routine QA checks for missing files, catalogue size drift, missing CRS, invalid raster metadata and empty vector layers.
- Scheduled checks for due projects using a lightweight in-process worker.
- Client revision queue with approve-before-complete workflow and resolution history.
- Newsletter drafts and confirmed sends to opted-in clients via SMTP.
- Live activity stream and individual automation toggles.
- Client completion emails after operator marks an approved revision complete.
- Scheduled satisfaction follow-ups with a secure one-time feedback link and 1–5 rating capture.

## Features
- Responsive desktop/tablet/mobile dashboard and PWA shell.
- Upload and catalogue GeoTIFF/TIFF, JP2, IMG, VRT, Shapefile ZIP, GeoPackage, GeoJSON, KML, GML, CSV and FlatGeobuf.
- Metadata inspection using Rasterio and GeoPandas (CRS, extent, bands, dimensions, geometry type, feature count).
- SQLite metadata catalogue with an SQLite R*Tree bounding-box index for fast viewport candidates.
- Leaflet map explorer, vector GeoJSON preview, footprint overlays, dataset search/filter/download/delete.
- Safe ZIP path checks and upload size limits.
- Documented architecture for PostGIS GiST, H3, GeoPackage R-tree, COG range reads and vector/raster tile pyramids.

## Run locally
Python 3.10+ recommended. GDAL/PROJ system libraries may be required by Rasterio/GeoPandas depending on OS.

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Open http://localhost:8000. ClientCare: http://localhost:8000/clientcare. API docs: http://localhost:8000/docs.

## Docker
```bash
docker compose up --build
```

## Storage and database
- `app/data/` stores original uploaded assets by dataset UUID.
- `app/catalog.sqlite3` stores metadata and R*Tree footprint index.
- Set `GEOFORGE_DATA_DIR` and `GEOFORGE_DB` to move storage/database paths.
- Back up both the data directory and SQLite catalogue together.

## Fast geospatial data structures
| Structure | Best use | GeoForge role |
|---|---|---|
| SQLite R*Tree | Bounding-box candidate search | Active local dataset footprint index |
| PostGIS GiST | Exact spatial predicates and nearest-neighbour | Recommended multi-user server database |
| H3 | Hierarchical global aggregation and prefetch | Recommended analytics/mobile cache key |
| Quadtree / XYZ tile pyramid | Zoom-dependent map rendering | Recommended web map delivery |
| GeoPackage R-tree | Offline vector features on mobile | Recommended field package |
| COG internal overviews + HTTP range requests | Partial raster reads | Recommended cloud imagery format |
| PMTiles / MBTiles | Portable vector/raster tile archives | Recommended offline basemap/thematic tiles |
| DuckDB Spatial / Parquet | Columnar analytics and large attribute scans | Recommended analytical sidecar |

## API
- `GET /api/health`
- `GET /api/summary`
- `POST /api/datasets` multipart field `file`
- `GET /api/datasets?q=&kind=&limit=&offset=`
- `GET /api/datasets/{id}`
- `GET /api/datasets/{id}/geojson?limit=5000` (vector)
- `GET /api/datasets/{id}/download`
- `DELETE /api/datasets/{id}`
- `GET /api/viewport?minx=&miny=&maxx=&maxy=`

## Important production notes
This is a local-first starter, not yet a multi-user production GIS. Add authentication/authorization, tenant isolation, virus scanning, quotas, object storage, audit logs, background task workers, database migrations, backups and TLS before exposing it publicly. The current map previews vector data; it displays raster dataset footprints but does not yet render raster pixel tiles. Use a tile service (for example TiTiler) for COG/GeoTIFF rendering, and PostGIS plus OGC API Features for large shared vector services. Mobile PWA shell caching is enabled, but offline dataset sync and full offline basemaps need a dedicated sync queue and GeoPackage/PMTiles packaging workflow.

## Mobile and desktop strategy
- PWA responsive layout for browser-based desktop and mobile access.
- GeoPackage/SQLite for offline field projects and mobile feature editing.
- R-tree for local viewport filtering; GiST for server-side spatial queries; H3 for grid summaries/prefetch.
- COG + overviews for imagery; PMTiles/MBTiles for offline map tiles.
- Synchronize edits with stable feature IDs, revision numbers, conflict policy and audit history.


## ClientCare setup

The ClientCare dashboard is available at `/clientcare`. Register clients, then register sold projects and link datasets by their IDs from the GIS catalogue. Set the check interval in hours; the default is 168 hours (weekly).

Optional SMTP environment variables enable client completion emails and newsletters:

```bash
SMTP_HOST=smtp.example.com
SMTP_PORT=587
SMTP_USER=your-mailbox
SMTP_PASSWORD=your-app-password
SMTP_FROM=GeoForge <noreply@example.com>
PUBLIC_BASE_URL=https://your-geoforge-domain.example
```

Newsletter sends require the newsletter toggle to be enabled, a saved draft, an explicit send confirmation, and clients who have opted in. Do not commit SMTP credentials to source control.

### ClientCare API
- `GET /api/clientcare/overview`
- `GET/POST /api/clientcare/clients`
- `GET/POST /api/clientcare/projects`
- `POST /api/clientcare/projects/{id}/check`
- `GET /api/clientcare/projects/{id}/checks`
- `GET/POST /api/clientcare/requests`
- `POST /api/clientcare/requests/{id}/approve`
- `POST /api/clientcare/requests/{id}/resolve`
- `GET/PATCH /api/clientcare/settings`
- `GET/POST /api/clientcare/campaigns`
- `POST /api/clientcare/campaigns/{id}/send?confirm=true`
- `GET /api/clientcare/activity`
- `GET /api/clientcare/feedback/{token}` and `POST /api/clientcare/feedback`

### Important operational boundaries
The current QA engine checks file existence and selected metadata/catalogue invariants. It does not yet validate domain-specific analytical correctness, compare source satellite imagery over time, or automatically repair datasets. Revision approval records permission to proceed; a GIS analyst must perform and verify the actual spatial edit before marking it complete. The scheduler runs inside the FastAPI process, so production deployments should move it to a dedicated worker and use PostgreSQL/PostGIS, authentication, tenant isolation, HTTPS, backups and durable job queues before public multi-user deployment. The current starter has no authentication layer; keep it on localhost or behind a trusted private network until authentication and role-based access control are added.
