"""QGIS spatial IO for the road-constrained planning engine."""
import math
import csv
import os
import tempfile
import numpy as np
from osgeo import gdal, ogr, osr
from .compat import INT, DOUBLE, STRING, POINT, LINE, POLYGON, WKB, LINEAR
from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsProject, QgsVectorLayer, QgsRasterLayer, QgsFeature, QgsField,
    QgsGeometry, QgsPointXY, QgsRectangle, QgsCoordinateReferenceSystem, QgsCoordinateTransform,
    QgsWkbTypes, QgsFeatureRequest, QgsVectorFileWriter, QgsMarkerSymbol, QgsRasterShader,
    QgsColorRampShader, QgsSingleBandPseudoColorRenderer)
from . import engine, logistics
from .guide import METHODS, CURVES
from .i18n import tr, method_name

MAX_CELLS=250000
MAX_CANDIDATES=1000000


def spatial_reference(crs):
    """Import a QGIS CRS using authority first, then explicit definitions."""
    if not crs.isValid():
        raise ValueError(tr('Invalid coordinate reference system.'))
    auth=(crs.authid() or '').strip()
    attempts=[]
    errors=[]
    if auth.upper().startswith('EPSG:') and auth[5:].isdigit():
        attempts.append(('EPSG', 'ImportFromEPSG', int(auth[5:])))
    if auth and not auth.upper().startswith(('USER:', 'CUSTOM:')):
        attempts.append((tr('authority'), 'SetFromUserInput', auth))
    for name,method,getter in [('WKT','ImportFromWkt',crs.toWkt),('PROJ','ImportFromProj4',crs.toProj)]:
        try:
            definition=getter()
            if definition and definition.strip(): attempts.append((name,method,definition))
        except Exception as exc:
            errors.append(name + ": " + str(exc))
    for name,method,definition in attempts:
        try:
            ref=osr.SpatialReference()
            result=getattr(ref,method)(definition)
            if result not in (0,None) or not ref.ExportToWkt():
                raise ValueError(tr('import returned ')+str(result))
            if bool(ref.IsGeographic()) != bool(crs.isGeographic()):
                raise ValueError(tr('imported CRS has different coordinate type'))
            ref.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
            return ref
        except Exception as exc:
            errors.append(name+': '+str(exc))
    raise ValueError(tr('Cannot read CRS: ')+(auth or crs.description())+'\n'+'; '.join(errors or [tr('No usable CRS definition')]))


def coordinate_operation(source, destination):
    """Use GDAL/PROJ independently of project-specific QGIS datum operations."""
    if not source.isValid() or not destination.isValid():
        raise ValueError(tr('Invalid coordinate reference system.'))
    if source == destination and source.isGeographic()==destination.isGeographic():
        return None
    refs=[spatial_reference(source),spatial_reference(destination)]
    op=osr.CoordinateTransformation(*refs)
    if op is None:
        raise ValueError(tr('Cannot construct coordinate transformation: ')+source.authid()+' -> '+destination.authid())
    return op


def transform_geometry(g,op,label):
    if op is None: return g
    # WKB roundtrip also invalidates cached geometry extents.
    og=ogr.CreateGeometryFromWkb(bytes(g.asWkb()))
    if og is None: raise ValueError(tr('Cannot read geometry: ')+label)
    if og.Transform(op) not in (0,None): raise ValueError(tr('Coordinate transformation failed: ')+label)
    out=QgsGeometry()
    exporter=getattr(og,'ExportToIsoWkb',og.ExportToWkb)
    loaded=out.fromWkb(bytes(exporter()))
    if loaded is False or out.isEmpty():
        raise ValueError(tr('Cannot read transformed geometry: ')+label)
    box=out.boundingBox()
    if not all(math.isfinite(v) for v in (box.xMinimum(),box.yMinimum(),box.xMaximum(),box.yMaximum())):
        raise ValueError(tr('Non-finite transformed coordinates: ')+label)
    return out


def transformed_bounds(bounds,op):
    if op is None: return QgsRectangle(bounds)
    # Densify each edge before projection instead of transforming only corners.
    samples=[]
    for t in np.linspace(0.,1.,33):
        x=bounds.xMinimum()+t*bounds.width(); y=bounds.yMinimum()+t*bounds.height()
        samples.extend([(x,bounds.yMinimum()),(x,bounds.yMaximum()),(bounds.xMinimum(),y),(bounds.xMaximum(),y)])
    xy=op.TransformPoints(samples)
    if not xy or not all(math.isfinite(p[0]) and math.isfinite(p[1]) for p in xy):
        raise ValueError(tr('Cannot transform input extent.'))
    return QgsRectangle(min(p[0] for p in xy),min(p[1] for p in xy),max(p[0] for p in xy),max(p[1] for p in xy))


def metric_crs(layer):
    if not layer.crs().isValid(): raise ValueError(tr('Input layer has no valid CRS: ')+layer.name())
    wgs=QgsCoordinateReferenceSystem('EPSG:4326')
    bounds=transformed_bounds(layer.extent(),coordinate_operation(layer.crs(),wgs))
    lon,lat=bounds.center().x(),bounds.center().y()
    if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError(tr('Cannot determine a metric projection from input extent.'))
    zone=max(1,min(60,int((lon+180)//6)+1))
    if -80<=lat<=84 and bounds.width()<=6 and bounds.height()<=8:
        return QgsCoordinateReferenceSystem('EPSG:'+str((32600 if lat>=0 else 32700)+zone))
    crs=QgsCoordinateReferenceSystem()
    crs.createFromProj('+proj=aeqd +lat_0={} +lon_0={} +datum=WGS84 +units=m +no_defs'.format(lat,lon))
    if not crs.isValid(): raise ValueError(tr('Could not construct local metric CRS.'))
    return crs


def geoms(layer,crs,tick,filter_rect=None):
    if not layer.crs().isValid(): raise ValueError(tr('Invalid CRS: ')+layer.name())
    op=coordinate_operation(layer.crs(),crs)
    request=QgsFeatureRequest().setNoAttributes()
    if filter_rect is not None: request.setFilterRect(filter_rect)
    total=max(1,layer.featureCount()) if filter_rect is None else 0
    for i,f in enumerate(layer.getFeatures(request)):
        if i%256==0: tick(tr('Reading ')+layer.name(),i,total)
        if not f.hasGeometry(): continue
        g=QgsGeometry(f.geometry())
        if g.isEmpty(): continue
        out=transform_geometry(g,op,layer.name())
        if op is not None and layer.crs().isGeographic()!=crs.isGeographic():
            old=g.boundingBox(); new=out.boundingBox()
            # A geographic/projected conversion may not silently return identical coordinates.
            if all(abs(a-b)<1e-8 for a,b in zip((old.xMinimum(),old.yMinimum(),old.xMaximum(),old.yMaximum()),(new.xMinimum(),new.yMinimum(),new.xMaximum(),new.yMaximum()))):
                raise ValueError(tr('CRS conversion returned unchanged coordinates: ')+layer.name())
        yield out


def parts(g, kind):
    if g.isEmpty(): return
    if not g.isMultipart() and QgsWkbTypes.flatType(g.wkbType()) != WKB.GeometryCollection:
        if QgsWkbTypes.geometryType(g.wkbType()) == kind: yield g
        return
    for p in g.asGeometryCollection():
        if not p.isEmpty(): yield from parts(p,kind)


def unique(points):
    a=engine.xy(points)
    if not len(a): return a
    # Preserve actual road coordinates; deduplicate within a 1 mm rounding bin.
    _,ix=np.unique(np.round(a,3),axis=0,return_index=True)
    a=a[ix]; return a[np.lexsort((a[:,1],a[:,0]))]


def intersecting_roads(layer, boundary, crs, area, tick):
    """Use QGIS native spatial extraction, with an unfiltered exact fallback.

    Native extraction uses a temporary boundary in the road layer CRS,
    constructed with the same independent coordinate transformation. The full scan is independent of provider bbox indexes. In both
    paths candidate containment is enforced in the metric survey geometry.
    """
    import processing
    from qgis.core import QgsProcessingContext, QgsProcessingFeedback
    if not layer.crs().isValid(): raise ValueError(tr('Invalid CRS: ')+layer.name())
    def describe(input_layer):
        return tr('{0} | {1} | extent {2}').format(input_layer.name(), input_layer.crs().authid() or input_layer.crs().description(), input_layer.extent().toString())
    details=[tr('Road input: {0}').format(describe(layer)),tr('Boundary input: {0}').format(describe(boundary)),
             tr('Working CRS: {0}').format(crs.authid() or crs.description() or crs.toProj()),
             tr('Coordinate operation: GDAL/PROJ, traditional GIS axis order'),
             tr('Working boundary extent: {0}').format(area.boundingBox().toString())]
    eng=QgsGeometry.createGeometryEngine(area.constGet()); eng.prepareGeometry()
    bb=area.boundingBox()
    def collect(source):
        lines=[]; read=0; ext=None
        for g in geoms(source,crs,tick):
            read+=1
            if read%256==0: tick(tr('Checking road intersections'),read,0)
            gb=g.boundingBox()
            if ext is None: ext=QgsRectangle(gb)
            else: ext.combineExtentWith(gb)
            if not gb.intersects(bb): continue
            for line in parts(g,LINE):
                if line.boundingBox().intersects(bb) and eng.intersects(line.constGet()): lines.append(line)
        return lines,read,ext
    tick(tr('Extracting intersecting roads (QGIS native)'))
    extracted=None
    try:
        # Native processing receives both layers in the same CRS; it cannot
        # accidentally apply a project-specific geographic/projected operation.
        road_area=transform_geometry(QgsGeometry(area),coordinate_operation(crs,layer.crs()),tr('survey boundary in road CRS'))
        road_area.convertToMultiType()
        local_boundary=vector(tr('Survey boundary for extraction'),'MultiPolygon',layer.crs(),[])
        feat=QgsFeature(local_boundary.fields()); feat.setGeometry(road_area)
        if not local_boundary.dataProvider().addFeatures([feat])[0]:
            raise ValueError(tr('Cannot create temporary boundary.'))
        local_boundary.updateExtents()
        details.append(tr('Boundary in road CRS: ')+local_boundary.extent().toString())
        context=QgsProcessingContext(); context.setProject(QgsProject.instance())
        context.setTransformContext(QgsProject.instance().transformContext())
        feedback=QgsProcessingFeedback()
        extracted=processing.run('native:extractbylocation', {
            'INPUT':layer,'PREDICATE':[0],'INTERSECT':local_boundary,'OUTPUT':'memory:'
        },context=context,feedback=feedback)['OUTPUT']
        if isinstance(extracted,str): extracted=context.getMapLayer(extracted)
        if extracted is None or not extracted.isValid():
            details.append(tr('Native extraction did not return a valid layer.')); extracted=None
    except Exception as exc:
        details.append(tr('Native extraction failed: {0}').format(exc))
    tick(tr('Checking native extraction result'))
    if extracted is not None:
        roads,read,ext=collect(extracted)
        details.append(tr('Native extract: {0} features read; {1} intersecting line parts.').format(read, len(roads)))
        if ext is not None: details.append(tr('Extracted roads in working CRS: ')+ext.toString())
        if roads: return roads,read,'\n'.join(details)
    tick(tr('Native extraction empty; scanning original roads without spatial prefilter'))
    roads,read,ext=collect(layer)
    details.append(tr('Unfiltered scan: {0} features read; {1} intersecting line parts.').format(read, len(roads)))
    if ext is not None: details.append(tr('Roads in working CRS: ')+ext.toString())
    return roads,read,'\n'.join(details)


def sample(roads,area,interval,tick,restrict=True,runs=None):
    pts=[]; tested=0
    bb=area.boundingBox()
    eng=None
    if restrict:
        eng=QgsGeometry.createGeometryEngine(area.constGet()); eng.prepareGeometry()
    for i,g in enumerate(roads):
        if i%64==0: tick(tr('Generating road candidates'),i,len(roads))
        for line in parts(g,LINE):
            length=line.length()
            if length<=0: continue
            count=int(length//interval)+1
            endpoint=length-(count-1)*interval>1e-6
            run = []
            for k in range(count+int(endpoint)):
                tested+=1
                if tested%4096==0: tick(tr('Testing road candidates against survey boundary'),i,len(roads))
                d=length if k==count else k*interval
                point=line.interpolate(float(d))
                if point.isEmpty(): continue
                q=point.asPoint()
                # Intersects includes points exactly on the polygon boundary;
                # polygon holes and exterior points are excluded.
                if restrict and (not bb.contains(QgsPointXY(q.x(),q.y())) or not eng.intersects(point.constGet())):
                    if runs is not None and run:
                        runs.append(run)
                        run = []
                    continue
                if len(pts)>=MAX_CANDIDATES: raise ValueError(tr('Too many in-area road candidates. Increase candidate interval or reduce the area.'))
                if runs is not None:
                    run.append(len(pts))
                pts.append((q.x(),q.y()))
            if runs is not None and run:
                runs.append(run)
    if runs is None or not pts:
        return unique(pts)
    # Same representative and X/Y sorting as unique(), plus road membership.
    raw = engine.xy(pts)
    _, first, inverse = np.unique(np.round(raw, 3), axis=0, return_index=True, return_inverse=True)
    sites = raw[first]
    order = np.lexsort((sites[:,1], sites[:,0]))
    index = np.argsort(order)[inverse.reshape(-1)]
    runs[:] = [index[run] for run in runs]
    return sites[order]


def make_grid(area,requested,tick,allow_coarsen=True):
    b=area.boundingBox(); w,h=b.width(),b.height()
    res=max(float(requested),1.)
    if w<=0 or h<=0: raise ValueError(tr('The reference area has no positive extent.'))
    def dimensions(r): return max(1,math.ceil(w/r)),max(1,math.ceil(h/r))
    nx,ny=dimensions(res)
    if not allow_coarsen and nx*ny>MAX_CELLS: raise ValueError(tr('Too many nominal grid nodes. Increase target spacing or reduce area.'))
    while nx*ny>MAX_CELLS:
        res*=max(1.05,math.sqrt(nx*ny/MAX_CELLS)); nx,ny=dimensions(res)
    # Square cells aligned around the bounding rectangle centre, not a fixed origin.
    for attempt in range(4):
        x0=b.center().x()-nx*res/2; y0=b.center().y()+ny*res/2
        eng=QgsGeometry.createGeometryEngine(area.constGet()); eng.prepareGeometry()
        indices=[]; points=[]
        for j in range(ny):
            if j%16==0: tick(tr('Building area evaluation grid'),j,ny)
            yy=y0-(j+.5)*res
            for i in range(nx):
                xx=x0+(i+.5)*res
                p=QgsGeometry.fromPointXY(QgsPointXY(xx,yy))
                if eng.intersects(p.constGet()): indices.append(j*nx+i); points.append((xx,yy))
        if points: return engine.xy(points),np.asarray(indices,dtype=int),(x0,res,0,y0,0,-res),nx,ny
        if not allow_coarsen: break
        res/=2; nx,ny=dimensions(res)
        if nx*ny>MAX_CELLS: break
    raise ValueError(tr('No grid cell centres inside the area. Try a finer coverage resolution or a less fragmented area.'))


def vector(name,geom,crs,fields):
    layer=QgsVectorLayer(geom,name,'memory'); layer.setCrs(crs)
    layer.dataProvider().addAttributes([QgsField(n,t) for n,t in fields]); layer.updateFields()
    return layer


def add_points(layer,points,attrs):
    fs=[]
    for p,a in zip(points,attrs):
        f=QgsFeature(layer.fields()); f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(float(p[0]),float(p[1])))); f.setAttributes(list(a)); fs.append(f)
        if len(fs)==5000: layer.dataProvider().addFeatures(fs); fs=[]
    if fs: layer.dataProvider().addFeatures(fs)
    layer.updateExtents()


def write_vector(layer,folder,stem,fmt):
    path=os.path.join(folder,stem+('.gpkg' if fmt=='GPKG' else '.shp'))
    opts=QgsVectorFileWriter.SaveVectorOptions(); opts.driverName=fmt; opts.fileEncoding='UTF-8'; opts.layerName=stem
    result=QgsVectorFileWriter.writeAsVectorFormatV3(layer,path,QgsProject.instance().transformContext(),opts)
    if result[0]!=QgsVectorFileWriter.WriterError.NoError: raise RuntimeError(tr('Cannot write ')+path+': '+str(result[1]))
    out=QgsVectorLayer(path,layer.name(),'ogr')
    if not out.isValid(): raise RuntimeError(tr('Cannot open ')+path)
    return out


def raster_file(path,values,idx,gt,nx,ny,crs):
    nodata=-9999.; a=np.full(nx*ny,nodata,dtype=np.float32); finite=np.isfinite(values); a[idx[finite]]=values[finite]/1000
    ds=gdal.GetDriverByName('GTiff').Create(path,nx,ny,1,gdal.GDT_Float32,options=['COMPRESS=LZW'])
    if ds is None: raise RuntimeError(tr('Cannot create raster ')+path)
    ds.SetGeoTransform(gt); ds.SetProjection(spatial_reference(crs).ExportToWkt()); band=ds.GetRasterBand(1); band.SetNoDataValue(nodata); band.WriteArray(a.reshape(ny,nx)); band.FlushCache(); ds.FlushCache(); band=None; ds=None


def color_raster(layer,target):
    shader=QgsColorRampShader(); shader.setColorRampType(LINEAR)
    k=target/1000
    shader.setColorRampItemList([QgsColorRampShader.ColorRampItem(v,QColor(c),str(round(v,3))+' km') for v,c in [(0,'#15803d'),(k/2,'#a3d635'),(k,'#facc15'),(k*1.5,'#f97316'),(k*3,'#b91c1c')]])
    shader.setMinimumValue(0); shader.setMaximumValue(k*3); shader.setClip(False); rs=QgsRasterShader(0,k*3); rs.setRasterShaderFunction(shader); layer.setRenderer(QgsSingleBandPseudoColorRenderer(layer.dataProvider(),1,rs))


def gaps_layer(area,dist,idx,gt,nx,ny,crs,target):
    layer=vector(tr('Uncovered areas'),'MultiPolygon',crs,[('id',INT),('area_km2',DOUBLE)])
    a=np.zeros(nx*ny,dtype=np.uint8); a[idx[dist>target]]=1
    ds=gdal.GetDriverByName('MEM').Create('',nx,ny,1,gdal.GDT_Byte); ds.SetGeoTransform(gt); ds.SetProjection(spatial_reference(crs).ExportToWkt()); band=ds.GetRasterBand(1); band.WriteArray(a.reshape(ny,nx))
    driver = 'MEM' if int(gdal.VersionInfo('VERSION_NUM')) >= 3110000 else 'Memory'
    mem=ogr.GetDriverByName(driver).CreateDataSource(''); sr=spatial_reference(crs); ol=mem.CreateLayer('gaps',sr,ogr.wkbPolygon)
    gdal.Polygonize(band,band,ol,-1,[],callback=None)
    fs=[]
    for of in ol:
        g=QgsGeometry(); g.fromWkb(bytes(of.GetGeometryRef().ExportToWkb())); g=g.intersection(area)
        for part in parts(g,POLYGON):
            part.convertToMultiType(); f=QgsFeature(layer.fields()); f.setGeometry(part); f.setAttributes([len(fs)+1,part.area()/1e6]); fs.append(f)
    layer.dataProvider().addFeatures(fs); layer.updateExtents(); return layer


def execute(c,tick):
    crs=metric_crs(c['area'] if c['area'] is not None else c['roads'])
    target=c['target']; tick(tr('Preparing projected inputs'))
    if c['area'] is not None:
        polys=[]
        for g in geoms(c['area'],crs,tick):
            if not g.isGeosValid(): g=g.makeValid()
            polys.extend(parts(g,POLYGON))
        if not polys: raise ValueError(tr('No valid survey boundary polygons.'))
        area=QgsGeometry.unaryUnion(polys)
        if area.isEmpty() or area.area()<=0: raise ValueError(tr('Survey boundary union is empty.'))
        if not area.isGeosValid(): area=area.makeValid()
        valid_parts=list(parts(area,POLYGON))
        if not valid_parts: raise ValueError(tr('No polygonal geometry in repaired survey boundary.'))
        area=QgsGeometry.unaryUnion(valid_parts)
        # Validate the dissolved geometry against the already projected parts.
        expected=QgsRectangle(valid_parts[0].boundingBox())
        for part in valid_parts[1:]: expected.combineExtentWith(part.boundingBox())
        actual=area.boundingBox()
        if not all(abs(a-b)<=1e-5 for a,b in zip((expected.xMinimum(),expected.yMinimum(),expected.xMaximum(),expected.yMaximum()),(actual.xMinimum(),actual.yMinimum(),actual.xMaximum(),actual.yMaximum()))):
            raise ValueError(tr('Survey boundary extent changed unexpectedly during union.'))
        if area.isEmpty() or area.area()<=0 or not area.isGeosValid(): raise ValueError(tr('Could not construct a valid survey boundary.'))
        tick(tr('Selecting intersecting roads'))
        roads,read,diagnostic=intersecting_roads(c['roads'],c['area'],crs,area,tick)
        area_note=tr('Supplied boundary: ')+c['area'].name()+'\n'+diagnostic+tr('\nOriginal road geometries retained; only in-boundary candidates accepted.')
        if not roads: raise ValueError(tr('No road lines intersect the survey boundary, even after an unfiltered scan.\n')+diagnostic)
    else:
        roads=list(geoms(c['roads'],crs,tick))
        if not roads: raise ValueError(tr('Road network is empty.'))
        b=QgsRectangle(roads[0].boundingBox())
        for g in roads[1:]: b.combineExtentWith(g.boundingBox())
        # For a single nearly straight road, avoid a zero-width analysis domain.
        px=max(0.,target-b.width())/2; py=max(0.,target-b.height())/2
        b=QgsRectangle(b.xMinimum()-px,b.yMinimum()-py,b.xMaximum()+px,b.yMaximum()+py)
        area=QgsGeometry.fromRect(b); area_note=tr('Automatic road bounding rectangle (minimum width/height = target spacing); coverage is relative to this assumed area.')
    if area.isEmpty() or area.area()<=0: raise ValueError(tr('Survey area is empty.'))
    oldpts=[]; old_counts=[]
    for layer in c['old']:
        if layer is None or not layer.isValid(): raise ValueError(tr('A checked previous survey is unavailable.'))
        start=len(oldpts)
        for g in geoms(layer,crs,tick):
            for p in parts(g,POINT):
                q=p.asPoint()
                if not (math.isfinite(q.x()) and math.isfinite(q.y())): raise ValueError(tr('Non-finite previous station coordinates: ')+layer.name())
                oldpts.append((q.x(),q.y()))
        count=len(oldpts)-start
        if count==0: raise ValueError(tr('Checked previous survey has no usable point geometries: ')+layer.name())
        old_counts.append((layer.name(),count))
    old=unique(oldpts)
    cells,idx,gt,nx,ny=make_grid(area,c['res'] or target/5,tick)
    before=engine.nearest(cells,old)
    methods=['sequential','optimized','coverage','grid','logistics'] if c['method']=='compare' else [c['method']]
    cache={}; results=[]; baseline_count=None; baseline=None
    runs = []
    def get_candidates(interval):
        if interval not in cache:
            cand=sample(roads,area,interval,tick,restrict=c['area'] is not None,
                        runs=runs if 'logistics' in methods and interval == c['interval'] else None)
            if not len(cand): raise ValueError(tr('{0} intersecting road lines found, but no sampled candidates inside the survey area at {1:g} m. Try a finer candidate interval (target spacing for sequential) or check the boundary.').format(len(roads), interval))
            excluded=int(np.count_nonzero(engine.nearest(cand,old)<c['min_old']-1e-7))
            cache[interval]=(cand,excluded)
        return cache[interval]
    def record_full_plan(cfg, sites):
        full_dist = np.minimum(before, engine.nearest(cells, sites))
        cfg['full_count'] = len(sites)
        cfg['full_metrics'] = {**engine.stats(full_dist, target),
                               **engine.efficiency(before, full_dist, target, gt[1]**2, len(sites))}

    for method in methods:
        cfg=dict(c,method=method)
        base_interval=c['interval'] if c['method']=='compare' and c['common_interval'] else target
        if method=='sequential': cfg['interval']=base_interval
        cand,excluded=get_candidates(cfg['interval'])
        anchors=None
        if method=='grid': anchors,*_=make_grid(area,target,tick,allow_coarsen=False)
        if method in ('coverage','grid','logistics') and c['method']=='compare' and c['equal_budget']:
            cfg['cap']=baseline_count
            cfg['zero_budget']=baseline_count==0
        def method_tick(label,n=0,total=0): tick(method_name(method)+': '+tr(label),n,total)
        if method=='optimized':
            if baseline is None:
                base_cand,_=get_candidates(base_interval)
                base_ids,_=engine.plan(base_cand,cells,old,target,c['min_new'],c['min_old'],'sequential',c['cap'],progress=method_tick)
                baseline=base_cand[base_ids]
            new,moves=engine.optimize_sequential(cand,baseline,cells,old,target,c['min_new'],c['min_old'],before,method_tick)
            cfg['full_count'] = len(new)
            cfg['relocated'] = int(np.count_nonzero(np.any(new != baseline, axis=1)))
            if c.get('thin', False):
                record_full_plan(cfg, new)
                new = engine.reduce_stations(new, cells, before, target, c.get('retention', 95), method_tick)
            # Include exact baseline sites in the diagnostic candidate pool, even
            # if the fine interval does not coincide with the original interval.
            cand,inverse=np.unique(np.concatenate((cand,baseline,new),axis=0),axis=0,return_inverse=True)
            ids=inverse.reshape(-1)[-len(new):] if len(new) else np.empty(0,dtype=int)
            gains=np.zeros(len(ids)); excluded=int(np.count_nonzero(engine.nearest(cand,old)<c['min_old']-1e-7))
            cfg['moves']=moves
            cfg['base_interval']=base_interval
        elif method!='sequential' and c['method']=='compare' and c['equal_budget'] and baseline_count==0:
            ids,gains=np.empty(0,dtype=int),np.empty(0)
        elif method == 'logistics':
            ids = logistics.select(cand, runs, old, c['min_new'], c['min_old'], cfg['cap'], method_tick)
            gains = np.zeros(len(ids))
        else:
            ids,gains=engine.plan(cand,cells,old,target,c['min_new'],c['min_old'],method,cfg['cap'],anchors,method_tick,min_gain_km3=c['min_gain_km3'],cell_area_m2=gt[1]**2)
        if method == 'coverage' and c.get('thin', False):
            sites = cand[ids]
            record_full_plan(cfg, sites)
            curve = engine.coverage_curve(sites, cells, before, target, gt[1]**2, method_tick)
            count = engine.coverage_prefix(curve, c.get('retention', 95))
            ids, gains = ids[:count], gains[:count]
            cfg['retained_curve'] = curve[:count + 1]
        if method=='sequential': baseline_count=len(ids); baseline=cand[ids]
        results.append((cfg,cand,excluded,ids,gains))
    folder=tempfile.mkdtemp(prefix='irregular_grid_plan_',dir=c['folder'] or None)
    reports=[]; summaries=[]; layer_groups=[]; curves={}
    for cfg,cand,excluded,ids,gains in results:
        subfolder=folder
        if len(results)>1:
            subfolder=os.path.join(folder,cfg['method']); os.makedirs(subfolder)
        report,metrics,outputs,curve=write_results(cfg,tick,crs,area,area_note,old,old_counts,cand,excluded,cells,idx,gt,nx,ny,ids,gains,before,subfolder)
        reports.append(report); summaries.append(metrics); layer_groups.append((cfg['method'],outputs)); curves[cfg['method']]=curve
    if len(results)>1:
        fields=list(summaries[0])
        with open(os.path.join(folder,'comparison.csv'),'w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(summaries)
        cols=[('new_stations',tr('New stations')),('interval_m',tr('Candidate interval (m)')),('mean_km',tr('Mean distance (km)')),('median_km',tr('Median distance (km)')),('p95_km',tr('P95 distance (km)')),('max_km',tr('Maximum distance (km)')),('within_half_pct',tr('Area within half target (%)')),('within_target_pct',tr('Area within target (%)')),('gain_km2',tr('Additional covered area (km2)')),('gain_per_station_km2',tr('Additional area / station (km2)')),('capped_gain_km3',tr('Capped distance gain (km3)'))]
        def fmt(v): return tr('N/A') if v is None else (str(v) if isinstance(v,int) else f'{v:.2f}')
        lines=[tr('Irregular Grid Planner 0.2.2 — comparison'),area_note,tr('Previous unique stations: ')+str(len(old)),tr('Evaluation grid: {0:.2f} m; {1} cells').format(gt[1], len(cells)), tr('Budget: ')+(tr('Coverage, grid and logistics limited to {0} sequential stations (may return fewer)').format(baseline_count) if c['equal_budget'] else tr('User station cap or unrestricted')), tr('Candidate intervals: ')+(tr('identical across all methods') if c['common_interval'] else tr('sequential uses target; optimized uses sequential baseline and fine candidates; others use fine candidates')), '',f'{tr("Metric"):<37}{tr("Sequential"):>15}{tr("Optimized"):>15}{tr("Coverage"):>15}{tr("Grid"):>15}{tr("Logistics"):>15}']
        for key,label in cols: lines.append(f'{label:<37}'+''.join(f'{fmt(row[key]):>15}' for row in summaries))
        lines.extend(['',tr('Coverage area is estimated from grid cell centres. No global optimum is guaranteed.'), tr(METHODS['coverage']), tr(METHODS['optimized']), tr('Comparison CSV, coverage curves and individual method reports saved in:'),folder,'',tr('Only sequential layers are visible initially; toggle alternative groups to inspect.')])
        reduction = []
        for (cfg, *_), metrics in zip(results, summaries):
            if 'full_metrics' in cfg:
                reduction.extend(reduction_report(cfg, metrics, metrics['new_stations']))
        lines.extend(reduction)
        report='\n'.join(lines)
        with open(os.path.join(folder,'report.txt'),'w',encoding='utf-8') as f: f.write(report)
    else: report=reports[0]
    if len(results)>1: write_curve_chart(os.path.join(folder,'coverage_curves.html'),curves,reduction)
    tick(tr('Adding output layers'),1,1)
    project=QgsProject.instance(); group=project.layerTreeRoot().insertGroup(0,'Irregular Grid Planner — '+os.path.basename(folder))
    for method,outputs in layer_groups:
        parent=group.addGroup(method_name(method)) if len(results)>1 else group
        for layer in outputs:
            project.addMapLayer(layer,False); node=parent.addLayer(layer)
            if not layer.customProperty('irregular_grid_planner/initially_visible', False): node.setItemVisibilityChecked(False)
        if len(results)>1 and method!='sequential': parent.setItemVisibilityChecked(False)
    return report,folder


def write_results(c,tick,crs,area,area_note,old,old_counts,cand,excluded,cells,idx,gt,nx,ny,ids,gains,before,folder):
    target=c['target']
    new=cand[ids]
    if c['area'] is not None:
        eng=QgsGeometry.createGeometryEngine(area.constGet()); eng.prepareGeometry()
        for x,y in new:
            point=QgsGeometry.fromPointXY(QgsPointXY(float(x),float(y)))
            if not eng.intersects(point.constGet()): raise RuntimeError(tr('Validation failed: planned station outside survey boundary. No results written for this method.'))
    dist_old=engine.nearest(new,old)
    if len(new) and np.any(dist_old<c['min_old']-1e-7): raise RuntimeError(tr('Validation failed: new station too close to a previous station. No results written.'))
    if len(new)>1:
        from scipy.spatial import cKDTree
        dist_new=cKDTree(new).query(new,k=2)[0][:,1]
        if np.any(dist_new<c['min_new']-1e-7): raise RuntimeError(tr('Validation failed: new stations too close together. No results written.'))
    else: dist_new=np.full(len(new),np.inf)
    allpts=np.concatenate((old,new),axis=0)
    after=engine.nearest(cells,allpts)
    curve = c.get('retained_curve')
    if curve is None:
        curve = engine.coverage_curve(new, cells, before, target, gt[1]**2, tick)
    with open(os.path.join(folder,'coverage_curve.csv'),'w',encoding='utf-8-sig',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(curve[0])); writer.writeheader(); writer.writerows(curve)
    tick(tr('Writing outputs'))
    fmt=c['fmt']; outputs=[]
    fields=[('id',INT),('gain_km3',DOUBLE),('old_km',DOUBLE),('new_km',DOUBLE)]
    planned=vector(tr('Planned stations'),'Point',crs,fields)
    add_points(planned,new,((i+1,float(curve[i+1]['marginal_gain_km3']),float(dist_old[i]/1000) if np.isfinite(dist_old[i]) else None,float(dist_new[i]/1000) if np.isfinite(dist_new[i]) else None) for i,g in enumerate(gains)))
    p=write_vector(planned,folder,'planned',fmt); p.renderer().setSymbol(QgsMarkerSymbol.createSimple({'name':'circle','color':'30,150,80','size':'2.8','outline_color':'255,255,255'})); p.setCustomProperty('irregular_grid_planner/initially_visible', True); outputs.append(p)
    if c['combined']:
        # Keep old stations near the boundary, while all old stations inform distances.
        nearby=[]
        bb=area.boundingBox(); bb.grow(max(target,c['min_old']))
        for x,y in old:
            if bb.contains(QgsPointXY(float(x),float(y))):
                point=QgsGeometry.fromPointXY(QgsPointXY(float(x),float(y)))
                if area.distance(point)<=max(target,c['min_old']): nearby.append((x,y))
        comb=vector(tr('Combined stations'),'Point',crs,[('id',INT),('status',STRING)])
        pts=np.concatenate((engine.xy(nearby),new),axis=0)
        add_points(comb,pts,((i+1,'previous' if i<len(nearby) else 'planned') for i in range(len(pts))))
        outputs.append(write_vector(comb,folder,'combined',fmt))
    if c['candidates']:
        diag=vector(tr('Road candidates'),'Point',crs,[('id',INT),('eligible',INT),('selected',INT)])
        eligible=engine.nearest(cand,old)>=c['min_old']-1e-7; chosen=set(ids.tolist())
        add_points(diag,cand,((i+1,int(eligible[i]),int(i in chosen)) for i in range(len(cand))))
        outputs.append(write_vector(diag,folder,'candidates',fmt))
    if c['maps']:
        for label,dist,stem in [(tr('Distance after planning (km)'),after,'distance_after'),(tr('Distance before planning (km)'),before,'distance_before')]:
            if not np.isfinite(dist).any(): continue
            path=os.path.join(folder,stem+'.tif'); raster_file(path,dist,idx,gt,nx,ny,crs); r=QgsRasterLayer(path,label)
            if not r.isValid(): raise RuntimeError(tr('Cannot open output raster ')+path)
            color_raster(r,target); r.setCustomProperty('irregular_grid_planner/initially_visible', stem=='distance_after'); outputs.append(r)
    if c['gaps']:
        outputs.append(write_vector(gaps_layer(area,after,idx,gt,nx,ny,crs,target),folder,'uncovered',fmt))
    if c['reference']:
        ref=vector(tr('Survey reference area'),'MultiPolygon',crs,[('id',INT)])
        for i,g in enumerate(parts(area,POLYGON)):
            g.convertToMultiType(); f=QgsFeature(ref.fields()); f.setGeometry(g); f.setAttributes([i+1]); ref.dataProvider().addFeatures([f])
        ref.updateExtents(); outputs.append(write_vector(ref,folder,'reference_area',fmt))
    a,b=engine.stats(before,target),engine.stats(after,target)
    def val(x): return tr('N/A') if x is None else f'{x:.2f}'
    lines=['Irregular Grid Planner 0.2.2',area_note,tr('Metric CRS: ')+(crs.description() or crs.authid() or crs.toProj()),tr('Area: {0:.2f} km²').format(area.area() / 1000000.0),tr('Method: {0}').format(method_name(c['method'])),tr('Target: {0:g} km | Min new: {1:g} km | Min old: {2:g} km').format(target / 1000, c['min_new'] / 1000, c['min_old'] / 1000),tr('Candidate interval: {0:g} m | Coverage cell: {1:.2f} m').format(c['interval'], gt[1]),tr('Coverage cells: {0} | Candidates: {1}').format(len(cells), len(cand)),tr('Previous unique stations (all supplied): {0}').format(len(old)),tr('Candidates excluded by previous surveys: {0} / {1}').format(excluded, len(cand)), tr('New stations: {0}').format(len(new)),tr('Closest new-to-previous distance (km): {0:.6f}').format(dist_old.min() / 1000) if len(new) and len(old) else tr('Closest new-to-previous distance: N/A'),tr('Closest new-to-new distance (km): {0:.6f}').format(dist_new.min() / 1000) if len(new)>1 else tr('Closest new-to-new distance: N/A'),tr('Previous layers read:')]
    lines.extend(tr('  {0}: {1} point geometries').format(name, count) for name,count in old_counts)
    if len(old) and excluded==0: lines.append(tr('WARNING: no candidate fell within the previous station exclusion radius. Check input CRS, location and spacing if unexpected.'))
    lines.extend(['',tr('Coverage statistics (before → after):')])
    for key,label in [('mean_km',tr('Mean distance (km)')),('median_km',tr('Median distance (km)')),('p95_km',tr('P95 distance (km)')),('max_km',tr('Maximum distance (km)')),('within_half_pct',tr('Area within half target (%)')),('within_target_pct',tr('Area within target (%)'))]: lines.append(f'{label}: {val(a[key])} → {val(b[key])}')
    eff=engine.efficiency(before,after,target,gt[1]**2,len(new))
    lines.extend(['',tr('Additional area within target (km²): {0}').format(val(eff['gain_km2'])),tr('Additional area within half target (km²): {0}').format(val(eff['half_gain_km2'])),tr('Additional covered area per new station (km²/station): {0}').format(val(eff['gain_per_station_km2'])),tr('Capped-distance integral improvement (km³): {0}').format(val(eff['capped_gain_km3'])),tr('Capped-distance improvement per station (km³/station): {0}').format(val(eff['capped_gain_per_station_km3'])),tr('Minimum marginal gain for coverage method (km³): {0:g}').format(c['min_gain_km3']),tr('Station cap: {0}').format(c['cap'] if c['cap'] or c.get('zero_budget') else tr('Unlimited'))])
    if c['method']=='optimized':
        lines.extend([tr('Original sequential interval (m): {0:g}').format(c['base_interval']),tr('Stations relocated: {0} / {1}').format(c['relocated'], c['full_count']),tr('Accepted relocation steps: {0}').format(c['moves']),tr('Maximum relocation from original station (km): {0:g}').format(target / 2000)])
    lines.append(tr(METHODS[c['method']]))
    reduction = []
    if 'full_metrics' in c:
        reduction = reduction_report(c, {**b, **eff}, len(new))
        lines.extend(reduction)
    write_curve_chart(os.path.join(folder, 'coverage_curves.html'), {c['method']: curve}, reduction)
    if not len(old): lines.append(tr('No previous stations: before distance raster omitted (undefined distances).'))
    lines.append(tr('Coverage curve: coverage_curve.csv and coverage_curves.html. For optimized sequential, marginal gains follow final exported station order, not relocation steps.'))
    lines.extend(['',tr('Coverage percentages are approximations using equally weighted grid cell centres.'),tr('Coverage objective is greedy and capped at target distance; it is not a globally optimal solution.'),tr('All distances are projected horizontal distances. Candidate endpoints included.'),tr('Output folder: ')+folder])
    report='\n'.join(lines)
    with open(os.path.join(folder,'report.txt'),'w',encoding='utf-8') as f: f.write(report)
    metrics=dict(method=c['method'],new_stations=len(new),interval_m=c['interval'],**b,**eff,**{'before_'+key:value for key,value in a.items()})
    return report,metrics,outputs,curve


def reduction_report(config, final, count):
    full = config['full_metrics']
    gain = full['gain_km2']
    lines = ['', method_name(config['method']), tr('Full → reduced (change)'),
             f"{tr('New stations')}: {config['full_count']} → {count}",
             f"{tr('Stations removed')}: {config['full_count'] - count}",
             f"{tr('Required retention')}: {config.get('retention', 95):g}%"]
    if gain:
        lines.append(f"{tr('Additional area retained')}: {100 * final['gain_km2'] / gain:.2f}%")
    else:
        lines.append(tr('No additional area in the full solution; retention percentage is undefined.'))
    labels = {'mean_km': 'Mean distance (km)', 'median_km': 'Median distance (km)',
              'p95_km': 'P95 distance (km)', 'max_km': 'Maximum distance (km)',
              'within_target_pct': 'Coverage within target (percentage points)',
              'within_half_pct': 'Coverage within half target (percentage points)',
              'gain_km2': 'Additional covered area (km²)', 'half_gain_km2': 'Additional area at half target (km²)',
              'gain_per_station_km2': 'Additional area / station (km2)', 'capped_gain_km3': 'Capped distance gain (km3)',
              'capped_gain_per_station_km3': 'Capped gain per station (km³/station)'}
    for key, label in labels.items():
        a, b = full[key], final[key]
        values = [tr('N/A') if v is None else f'{v:.3f}' for v in (a, b)]
        delta = tr('N/A') if a is None or b is None else f'{b-a:+.3f}'
        lines.append(f'{tr(label)}: {values[0]} → {values[1]} ({delta})')
    return lines


def write_curve_chart(path,curves,reduction=()):
    """Standalone offline SVG plots embedded in HTML; no extra dependencies."""
    import html
    colors={'sequential':'#1769aa','optimized':'#16834b','coverage':'#c15a12','grid':'#7651a5','logistics':'#9b345a'}
    
    xmax=max(1,max(len(rows)-1 for rows in curves.values()))
    panels=[('additional_area_km2',tr('Additional covered area (km²)')),('marginal_area_km2',tr('Newly covered area per station (km²)')),('capped_gain_km3',tr('Cumulative capped-distance gain (km³)')),('marginal_gain_km3',tr('Capped-distance gain per station (km³)'))]
    body=[tr('<!doctype html><html lang="en"><meta charset="utf-8"><title>Irregular Grid Planner | Coverage curves</title>'), '<style>body{font:15px system-ui,sans-serif;max-width:1120px;margin:32px auto;padding:0 18px;color:#203040;background:#fff}h1{font-size:25px}svg{width:100%;height:auto;border:1px solid #dde3e8;margin:8px 0}p{line-height:1.5}.legend{display:flex;gap:22px;flex-wrap:wrap}</style>', tr('<h1>Irregular Grid Planner — Coverage curves</h1><p>Actual evaluation-grid gains relative to previous surveys, by exported station order. Optimized sequential uses its final relocated stations in the original sequential order, not the relocation history. Marginal values may fluctuate; these curves are not a guarantee of monotonic marginal returns for every method.</p>'), '<div class="legend">']
    for method in curves: body.append(f'<span style="color:{colors[method]}">● {html.escape(method_name(method))}</span>')
    body.append('</div>')
    body.append('<p>' + html.escape(tr(CURVES)) + '</p>')
    for method in METHODS:
        if method != 'compare':
            body.append(f'<p><strong>{html.escape(method_name(method))}</strong> — {html.escape(tr(METHODS[method]))}</p>')
    if reduction:
        body.append('<pre>' + html.escape('\n'.join(reduction)) + '</pre>')
    for key,label in panels:
        ymax=max(1.,max(float(row[key]) for rows in curves.values() for row in rows))*1.06
        def x(v):
            return 90 + v / xmax * 870

        def y(v):
            return 238 - v / ymax * 188

        body.append(f'<svg viewBox="0 0 1000 285" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{html.escape(label)}"><text x="90" y="25" font-size="16" font-weight="bold">{html.escape(label)}</text>')
        for i in range(5):
            value=i*ymax/4; yy=y(value)
            body.append(f'<path d="M90 {yy:.2f} H960" stroke="#e2e7eb"/><text x="82" y="{yy+4:.2f}" text-anchor="end" font-size="11">{value:,.1f}</text>')
        for j in sorted(set(round(i*xmax/5) for i in range(6))):
            xx=x(j); body.append(f'<path d="M{xx:.2f} 50 V238" stroke="#edf0f2"/><text x="{xx:.2f}" y="255" text-anchor="middle" font-size="11">{j}</text>')
        body.append(tr('<path d="M90 50 V238 H960" stroke="#687785" fill="none"/><text x="525" y="276" text-anchor="middle" font-size="12">New stations</text>'))
        for method,rows in curves.items():
            vals=rows[1:] if key.startswith('marginal') else rows
            if not vals: continue
            points=' '.join(f'{x(r["stations"]):.2f},{y(r[key]):.2f}' for r in vals)
            end=vals[-1]; body.append(f'<polyline points="{points}" stroke="{colors[method]}" stroke-width="1.5" fill="none"/><circle cx="{x(end["stations"]):.2f}" cy="{y(end[key]):.2f}" r="2.5" fill="{colors[method]}"/>')
        body.append('</svg>')
    body.append(tr('<p>Area estimates use cell centres and the reported metric projection. See coverage_curve.csv in each method folder for exact values.</p></html>'))
    with open(path,'w',encoding='utf-8') as f: f.write('\n'.join(body))

