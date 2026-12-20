from __future__ import annotations
import os, uuid, json, shutil, zipfile, mimetypes
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional

from fastapi import FastAPI, UploadFile, File, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv('GEOFORGE_DATA_DIR', ROOT / 'data')).resolve()
DATA.mkdir(parents=True, exist_ok=True)
DB = Path(os.getenv('GEOFORGE_DB', ROOT / 'catalog.sqlite3'))
ALLOWED = {'.tif','.tiff','.cog','.jp2','.img','.vrt','.shp','.gpkg','.geojson','.json','.kml','.gml','.zip','.csv','.fgb'}

import sqlite3

def connect():
    c=sqlite3.connect(DB)
    c.row_factory=sqlite3.Row
    return c

def init_db():
    with connect() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS datasets (
          id TEXT PRIMARY KEY, spatial_key INTEGER UNIQUE, name TEXT NOT NULL, filename TEXT NOT NULL, kind TEXT NOT NULL,
          format TEXT NOT NULL, path TEXT NOT NULL, size_bytes INTEGER NOT NULL,
          crs TEXT, geometry_type TEXT, feature_count INTEGER, bands INTEGER,
          width INTEGER, height INTEGER, resolution_x REAL, resolution_y REAL,
          minx REAL, miny REAL, maxx REAL, maxy REAL, nodata REAL,
          created_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'ready', metadata TEXT NOT NULL DEFAULT '{}'
        )''')
        # SQLite R*Tree: compact bounding-box index for rapid viewport and mobile queries.
        c.execute('CREATE VIRTUAL TABLE IF NOT EXISTS dataset_bounds USING rtree(id,minx,maxx,miny,maxy)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_datasets_kind ON datasets(kind)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_datasets_created ON datasets(created_at)')
        c.commit()

init_db()
app=FastAPI(title='GeoForge Spatial Data Hub + ClientCare', version='4.1.0', description='Geospatial workspace with client operations, QA monitoring and communications')

from . import clientcare
clientcare.init_clientcare()
app.include_router(clientcare.router)

@app.on_event('startup')
async def start_clientcare_scheduler():
    import asyncio
    app.state.clientcare_task = asyncio.create_task(clientcare.scheduled_checks_loop())

@app.on_event('shutdown')
async def stop_clientcare_scheduler():
    task = getattr(app.state, 'clientcare_task', None)
    if task:
        task.cancel()


def inspect_file(path: Path, suffix: str):
    info={'crs':None,'geometry_type':None,'feature_count':None,'bands':None,'width':None,'height':None,
          'resolution_x':None,'resolution_y':None,'minx':None,'miny':None,'maxx':None,'maxy':None,'nodata':None,'metadata':{}}
    kind='vector' if suffix in {'.shp','.gpkg','.geojson','.json','.kml','.gml','.fgb','.csv'} else 'raster'
    try:
        if kind=='raster':
            import rasterio
            with rasterio.open(path) as ds:
                info.update(crs=str(ds.crs) if ds.crs else None, bands=ds.count, width=ds.width, height=ds.height,
                    resolution_x=float(ds.res[0]), resolution_y=float(ds.res[1]),
                    minx=float(ds.bounds.left), miny=float(ds.bounds.bottom), maxx=float(ds.bounds.right), maxy=float(ds.bounds.top),
                    nodata=float(ds.nodata) if ds.nodata is not None else None,
                    metadata={'driver':ds.driver,'dtypes':list(ds.dtypes),'descriptions':list(ds.descriptions)})
        else:
            import geopandas as gpd
            # ZIP shapefile archives are inspected after extraction by selecting their .shp member.
            src=path
            if suffix=='.zip':
                candidates=list(path.parent.rglob('*.shp'))
                if not candidates: raise ValueError('ZIP does not contain a shapefile (.shp)')
                src=candidates[0]
            gdf=gpd.read_file(src, rows=1_000_000)
            bounds=gdf.total_bounds if len(gdf) else [None]*4
            geom_types=sorted(set(str(x) for x in gdf.geometry.geom_type.dropna())) if 'geometry' in gdf else []
            info.update(crs=str(gdf.crs) if gdf.crs else None, geometry_type=', '.join(geom_types) or None,
                feature_count=int(len(gdf)), minx=float(bounds[0]) if bounds[0] is not None else None,
                miny=float(bounds[1]) if bounds[1] is not None else None, maxx=float(bounds[2]) if bounds[2] is not None else None,
                maxy=float(bounds[3]) if bounds[3] is not None else None,
                metadata={'columns':[str(x) for x in gdf.columns if x!='geometry'][:100]})
    except ImportError as e:
        info['metadata']={'inspection_warning':f'Optional GIS dependency unavailable: {e}'}
    except Exception as e:
        info['metadata']={'inspection_warning':str(e)[:500]}
    return kind,info

@app.get('/api/health')
def health(): return {'status':'ok','version':'4.1.0','storage':str(DATA),'database':str(DB)}

@app.post('/api/datasets')
async def upload_dataset(file: UploadFile=File(...)):
    original=Path(file.filename or 'upload.bin').name
    suffix=Path(original).suffix.lower()
    if suffix not in ALLOWED: raise HTTPException(400, f'Unsupported format: {suffix}. Supported: {", ".join(sorted(ALLOWED))}')
    did=str(uuid.uuid4())
    folder=DATA/did; folder.mkdir(parents=True,exist_ok=True)
    target=folder/original
    size=0
    try:
        with target.open('wb') as out:
            while chunk:=await file.read(1024*1024):
                size+=len(chunk)
                if size>5*1024*1024*1024: raise HTTPException(413,'File exceeds 5 GB upload limit')
                out.write(chunk)
        if suffix=='.zip':
            # Safe extraction: reject traversal, symlinks and oversized archives.
            extract=folder/'extracted'; extract.mkdir()
            total=0
            with zipfile.ZipFile(target) as z:
                for member in z.infolist():
                    p=Path(member.filename)
                    if p.is_absolute() or '..' in p.parts or (member.external_attr >> 16) & 0o170000 == 0o120000:
                        raise HTTPException(400,'Unsafe ZIP member path')
                    total+=member.file_size
                    if total>10*1024*1024*1024: raise HTTPException(413,'Expanded archive exceeds 10 GB')
                z.extractall(extract)
        kind,meta=inspect_file(target,suffix)
        info={k:meta.get(k) for k in ['crs','geometry_type','feature_count','bands','width','height','resolution_x','resolution_y','minx','miny','maxx','maxy','nodata']}
        with connect() as c:
            c.execute('''INSERT INTO datasets(id,spatial_key,name,filename,kind,format,path,size_bytes,crs,geometry_type,feature_count,bands,width,height,resolution_x,resolution_y,minx,miny,maxx,maxy,nodata,created_at,metadata)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (did,int(did.replace('-','')[:12],16),Path(original).stem,original,kind,suffix[1:],str(target),size,info['crs'],info['geometry_type'],info['feature_count'],info['bands'],info['width'],info['height'],info['resolution_x'],info['resolution_y'],info['minx'],info['miny'],info['maxx'],info['maxy'],info['nodata'],datetime.now(timezone.utc).isoformat(),json.dumps(meta.get('metadata',{}))))
            if all(info[k] is not None for k in ['minx','miny','maxx','maxy']):
                c.execute('INSERT INTO dataset_bounds VALUES(?,?,?,?,?)',(int(did.replace('-','')[:12],16),info['minx'],info['maxx'],info['miny'],info['maxy']))
            c.commit()
        return {'id':did,'name':Path(original).stem,'kind':kind,'format':suffix[1:],'size_bytes':size,'inspection':meta}
    except Exception:
        shutil.rmtree(folder,ignore_errors=True)
        raise

@app.get('/api/datasets')
def list_datasets(q:Optional[str]=None,kind:Optional[str]=None,limit:int=200,offset:int=0):
    sql='SELECT * FROM datasets WHERE 1=1'; args=[]
    if q: sql+=' AND (name LIKE ? OR filename LIKE ?)'; args += [f'%{q}%',f'%{q}%']
    if kind in ('raster','vector'): sql+=' AND kind=?'; args.append(kind)
    sql+=' ORDER BY created_at DESC LIMIT ? OFFSET ?'; args += [min(max(limit,1),1000),max(offset,0)]
    with connect() as c: rows=[dict(r) for r in c.execute(sql,args)]
    for r in rows:
        r['metadata']=json.loads(r['metadata'] or '{}'); r.pop('path',None)
    return {'items':rows,'limit':limit,'offset':offset}

@app.get('/api/datasets/{dataset_id}')
def get_dataset(dataset_id:str):
    with connect() as c: r=c.execute('SELECT * FROM datasets WHERE id=?',(dataset_id,)).fetchone()
    if not r: raise HTTPException(404,'Dataset not found')
    d=dict(r); d['metadata']=json.loads(d['metadata'] or '{}'); d.pop('path',None); return d

@app.delete('/api/datasets/{dataset_id}')
def delete_dataset(dataset_id:str):
    with connect() as c:
        r=c.execute('SELECT path FROM datasets WHERE id=?',(dataset_id,)).fetchone()
        if not r: raise HTTPException(404,'Dataset not found')
        c.execute('DELETE FROM datasets WHERE id=?',(dataset_id,)); c.commit()
    shutil.rmtree(DATA/dataset_id,ignore_errors=True)
    return {'deleted':dataset_id}

@app.get('/api/viewport')
def viewport(minx:float,miny:float,maxx:float,maxy:float,limit:int=500):
    # RTree candidate search, followed by exact bbox intersection predicate.
    with connect() as c:
        rows=c.execute('''SELECT d.* FROM dataset_bounds b JOIN datasets d ON d.spatial_key=b.id
          WHERE b.maxx>=? AND b.minx<=? AND b.maxy>=? AND b.miny<=? LIMIT ?''',(minx,maxx,miny,maxy,min(limit,2000))).fetchall()
    out=[]
    for r in rows:
        d=dict(r); d.pop('path',None); d['metadata']=json.loads(d['metadata'] or '{}'); out.append(d)
    return {'items':out,'count':len(out)}

@app.get('/api/datasets/{dataset_id}/geojson')
def dataset_geojson(dataset_id:str,limit:int=10000):
    with connect() as c: r=c.execute('SELECT path,format,kind FROM datasets WHERE id=?',(dataset_id,)).fetchone()
    if not r: raise HTTPException(404,'Dataset not found')
    if r['kind']!='vector': raise HTTPException(400,'Dataset is not vector data')
    try:
        import geopandas as gpd
        path=Path(r['path'])
        if r['format']=='zip': path=next((DATA/dataset_id/'extracted').rglob('*.shp'))
        gdf=gpd.read_file(path,rows=min(max(limit,1),50000))
        if gdf.crs: gdf=gdf.to_crs(4326)
        return JSONResponse(json.loads(gdf.to_json(drop_id=True)))
    except Exception as e: raise HTTPException(422,f'Could not render vector data: {e}')

@app.get('/api/datasets/{dataset_id}/download')
def download_dataset(dataset_id:str):
    with connect() as c: r=c.execute('SELECT path,filename FROM datasets WHERE id=?',(dataset_id,)).fetchone()
    if not r: raise HTTPException(404,'Dataset not found')
    return FileResponse(r['path'],filename=r['filename'])

@app.get('/api/summary')
def summary():
    with connect() as c:
        total=c.execute('SELECT COUNT(*) FROM datasets').fetchone()[0]
        ras=c.execute("SELECT COUNT(*) FROM datasets WHERE kind='raster'").fetchone()[0]
        vec=c.execute("SELECT COUNT(*) FROM datasets WHERE kind='vector'").fetchone()[0]
        size=c.execute('SELECT COALESCE(SUM(size_bytes),0) FROM datasets').fetchone()[0]
    return {'total':total,'rasters':ras,'vectors':vec,'bytes':size}

@app.get('/clientcare', include_in_schema=False)
def clientcare_dashboard():
    return FileResponse(ROOT/'static'/'clientcare.html')

@app.get('/feedback', include_in_schema=False)
def client_feedback_page():
    return FileResponse(ROOT/'static'/'feedback.html')

app.mount('/',StaticFiles(directory=ROOT/'static',html=True),name='static')
