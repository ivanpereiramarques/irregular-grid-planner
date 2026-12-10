"""Pure numerical planning engine. Coordinates and distances in metres."""
import math
import heapq
import numpy as np
from scipy.spatial import cKDTree


def xy(a):
    return np.asarray(a, dtype=float).reshape(-1, 2)


def nearest(points, stations):
    points, stations = xy(points), xy(stations)
    if not len(stations):
        return np.full(len(points), np.inf)
    return cKDTree(stations).query(points, k=1)[0]


def plan(candidates, cells, existing, target, min_new, min_old, method='coverage',
         max_count=0, anchors=None, progress=lambda *args: None,
         min_gain_km3=0., cell_area_m2=1.):
    """Greedy capped-distance coverage, regular-grid snapping, or sequential selection.

    Coverage score = sum(max(0, min(D, target) - distance(candidate, cell))).
    Stop coverage selection when the best remaining gain is zero or below the configured threshold.
    Inputs should be deduplicated and sorted x/y for deterministic tie-breaking.
    """
    cand, cells, old = xy(candidates), xy(cells), xy(existing)
    if min_gain_km3 < 0 or cell_area_m2 <= 0:
        raise ValueError('Invalid marginal gain or cell area.')
    if min(target, min_new, min_old) <= 0:
        raise ValueError('Distances must be positive.')
    active = nearest(cand, old) >= min_old - 1e-7
    accepted, gains = [], []
    if not np.any(active):
        return np.empty(0, dtype=int), np.empty(0)
    ct = cKDTree(cand)
    def choose(i, gain=0.):
        accepted.append(i); gains.append(gain)
        neighbors = np.asarray(ct.query_ball_point(cand[i], min_new), dtype=int)
        dd = np.linalg.norm(cand[neighbors] - cand[i], axis=1)
        active[neighbors[dd < min_new - 1e-7]] = False
        active[i] = False
    def done():
        return max_count > 0 and len(accepted) >= max_count
    if method == 'sequential':
        for j in range(len(cand)):
            if j % 256 == 0: progress('Sequential selection', j, len(cand))
            if active[j]: choose(j)
            if done(): break
    elif method == 'grid':
        anchors = xy(anchors if anchors is not None else [])
        # One station per nominal grid node, within half the cell diagonal.
        if len(old): anchors = anchors[nearest(anchors, old) > target / np.sqrt(2)]
        for j, a in enumerate(anchors):
            if j % 64 == 0: progress('Regular grid selection', j, len(anchors))
            ids = np.asarray(ct.query_ball_point(a, target / np.sqrt(2)), dtype=int)
            ids = ids[active[ids]]
            if len(ids):
                ds = np.sum((cand[ids] - a)**2, axis=1)
                i = ids[np.lexsort((ids, ds))[0]]
                choose(int(i))
            if done(): break
    elif method == 'coverage':
        if not len(cells): raise ValueError('No coverage grid cells.')
        tree = cKDTree(cells)
        d = np.minimum(nearest(cells, old), target)
        def score(i):
            ids = np.asarray(tree.query_ball_point(cand[i], target), dtype=int)
            if not len(ids): return 0., ids, np.empty(0)
            dist = np.linalg.norm(cells[ids] - cand[i], axis=1)
            return float(np.maximum(d[ids] - dist, 0).sum()), ids, dist
        heap = []
        ids = np.flatnonzero(active)
        for j,i in enumerate(ids):
            if j % 128 == 0: progress('Evaluating coverage gains', j, len(ids))
            s, _, _ = score(i)
            heap.append((-s, int(i)))
        heapq.heapify(heap)
        loops = 0
        # Lazy greedy: previous gains are valid upper bounds as d only decreases.
        while heap and not done():
            loops += 1
            if loops % 128 == 0: progress('Optimizing station locations', len(ids)-int(active.sum()), len(ids))
            bound, i = heapq.heappop(heap)
            if not active[i]: continue
            s, ix, dist = score(i)
            if heap and -s > heap[0][0] + 1e-9:
                heapq.heappush(heap, (-s, i)); continue
            if s <= 1e-9 or s * cell_area_m2 / 1e9 < min_gain_km3:
                break
            choose(i, s)
            d[ix] = np.minimum(d[ix], dist)
    else:
        raise ValueError('Unknown planning method')
    progress('Selection complete', 1, 1)
    return np.asarray(accepted, dtype=int), np.asarray(gains, dtype=float)


def stats(dist, target):
    d = np.asarray(dist, dtype=float)
    if not len(d): return {}
    finite = np.isfinite(d).all()
    return {'mean_km': float(d.mean()/1000) if finite else None,
            'median_km': float(np.median(d)/1000) if finite else None,
            'p95_km': float(np.percentile(d,95)/1000) if finite else None,
            'max_km': float(d.max()/1000) if finite else None,
            'within_half_pct': float(np.mean(d <= target/2)*100),
            'within_target_pct': float(np.mean(d <= target)*100)}


def efficiency(before, after, target, cell_area_m2, count):
    """Area estimates use the same cell centres as the coverage percentages."""
    before, after = np.asarray(before), np.asarray(after)
    gain = int(np.count_nonzero((before > target) & (after <= target))) * cell_area_m2 / 1e6
    half_gain = int(np.count_nonzero((before > target/2) & (after <= target/2))) * cell_area_m2 / 1e6
    objective = float((np.minimum(before, target) - np.minimum(after, target)).sum() * cell_area_m2 / 1e9)
    return {'gain_km2': gain, 'half_gain_km2': half_gain,
            'gain_per_station_km2': gain / count if count else None,
            'capped_gain_km3': objective,
            'capped_gain_per_station_km3': objective / count if count else None}


def optimize_sequential(candidates, baseline, cells, existing, target, min_new, min_old,
                        before=None, progress=lambda *args: None, passes=2):
    """Relocate baseline sites on roads within target/2 of original sites.

    Accept a move only if the number of covered cell centres (at target)
    and capped-distance integral do not worsen, and at least one improves.
    Preserve number of sites, input order and both exclusion distances.
    Coordinates in candidates must include baseline (or baseline is retained).
    """
    cand, original, cells, old = map(xy,(candidates,baseline,cells,existing))
    new=original.copy()
    if not len(new) or not len(cand) or not len(cells): return new, 0
    if before is None: before=nearest(cells,old)
    before=np.asarray(before,dtype=float)
    eligible=cand[nearest(cand,old)>=min_old-1e-7]
    if not len(eligible): return new,0
    ct,gt=cKDTree(eligible),cKDTree(cells)
    radius=target/2
    moves=0
    for sweep in range(passes):
        changed=0
        for i,origin in enumerate(original):
            if i%8==0: progress('Relocating sequential stations',sweep*len(new)+i,passes*len(new))
            ids=np.asarray(ct.query_ball_point(origin,radius),dtype=int)
            if not len(ids): continue
            options=eligible[ids]
            others=np.delete(new,i,axis=0)
            if len(others):
                ot=cKDTree(others)
                options=options[ot.query(options)[0]>=min_new-1e-7]
            if not len(options): continue
            # All changed contributions lie in this fixed local neighbourhood.
            ix=np.asarray(gt.query_ball_point(origin,target+radius+1e-7),dtype=int)
            if not len(ix): continue
            local=cells[ix]
            rest=before[ix].copy()
            if len(others): rest=np.minimum(rest,ot.query(local)[0])
            cur=np.minimum(rest,np.linalg.norm(local-new[i],axis=1))
            n0=int(np.count_nonzero(cur<=target)); s0=float(np.minimum(cur,target).sum())
            best=None; bestkey=None
            # Batches bound temporary arrays for dense roads and grids.
            batch=max(1,min(256,1000000//len(local)))
            for start in range(0,len(options),batch):
                block=options[start:start+batch]
                dd=np.hypot(block[:,None,0]-local[None,:,0],block[:,None,1]-local[None,:,1])
                dd=np.minimum(dd,rest[None,:])
                ns=np.count_nonzero(dd<=target,axis=1)
                ss=np.minimum(dd,target).sum(axis=1)
                for j in np.flatnonzero((ns>=n0)&(ss<=s0+1e-8)&((ns>n0)|(ss<s0-1e-8))):
                    p=block[j]; key=(-int(ns[j]),float(ss[j]),float(np.linalg.norm(p-origin)),float(p[0]),float(p[1]))
                    if bestkey is None or key<bestkey: bestkey=key; best=p.copy()
            if best is not None:
                new[i]=best; changed+=1; moves+=1
        if not changed: break
    # Independent full-grid audit before returning the relocated plan.
    initial=np.minimum(before,nearest(cells,original))
    final=np.minimum(before,nearest(cells,new))
    if (np.count_nonzero(final<=target)<np.count_nonzero(initial<=target) or
            np.minimum(final,target).sum()>np.minimum(initial,target).sum()+1e-6):
        new=original.copy(); moves=0
    progress('Relocation complete',1,1)
    return new,moves


def coverage_curve(stations,cells,before,target,cell_area_m2,progress=lambda *args:None):
    """Exact cumulative scores on the evaluation grid in the exported site order."""
    stations,cells=xy(stations),xy(cells)
    d=np.minimum(np.asarray(before,dtype=float),target).copy()
    covered=np.asarray(before)<=target
    half=np.asarray(before)<=target/2
    n0=int(covered.sum()); h0=int(half.sum()); n=n0; h=h0; cumulative=0.
    scale=cell_area_m2/1e6; integral_scale=cell_area_m2/1e9
    rows=[dict(stations=0,coverage_pct=100*n/len(cells),half_pct=100*h/len(cells),additional_area_km2=0.,marginal_area_km2=0.,capped_gain_km3=0.,marginal_gain_km3=0.)]
    tree=cKDTree(cells)
    for i,p in enumerate(stations):
        if i%128==0: progress('Calculating coverage curve',i,len(stations))
        ix=np.asarray(tree.query_ball_point(p,target+1e-7),dtype=int)
        dist=np.linalg.norm(cells[ix]-p,axis=1)
        newly=(~covered[ix])&(dist<=target); half_new=(~half[ix])&(dist<=target/2)
        nn=int(newly.sum()); n+=nn; h+=int(half_new.sum())
        covered[ix]|=dist<=target; half[ix]|=dist<=target/2
        delta=float(np.maximum(d[ix]-dist,0).sum())*integral_scale; cumulative+=delta
        d[ix]=np.minimum(d[ix],dist)
        rows.append(dict(stations=i+1,coverage_pct=100*n/len(cells),half_pct=100*h/len(cells),additional_area_km2=(n-n0)*scale,marginal_area_km2=nn*scale,capped_gain_km3=cumulative,marginal_gain_km3=delta))
    return rows

def coverage_prefix(curve, percent):
    """First station count meeting the requested share of final additional area."""
    if not 0 <= percent <= 100:
        raise ValueError('Retention must be between 0 and 100 percent.')
    threshold = curve[-1]['additional_area_km2'] * (percent / 100)
    for row in curve:
        area = row['additional_area_km2']
        if area >= threshold or math.isclose(area, threshold, rel_tol=1e-14):
            return row['stations']


def reduce_stations(stations, cells, before, target, percent, progress):
    """Reverse greedy deletion by exclusive newly covered cell count."""
    if not 0 <= percent <= 100:
        raise ValueError('Retention must be between 0 and 100 percent.')
    sites = xy(stations)
    available = xy(cells)[np.asarray(before) > target]
    kept = np.arange(len(sites))
    full_gain = np.count_nonzero(nearest(available, sites) <= target)
    if not full_gain:
        return sites[:0]
    while len(kept):
        progress('Reducing optimized stations', len(sites) - len(kept), len(sites))
        distances, owners = cKDTree(sites[kept]).query(available, k=2)
        covered = distances[:, 0] <= target
        exclusive = covered & (distances[:, 1] > target)
        loss = np.bincount(owners[exclusive, 0], minlength=len(kept))
        remove = int(np.argmin(loss))
        if (np.count_nonzero(covered) - loss[remove]) * 100 < full_gain * percent:
            break
        kept = np.delete(kept, remove)
    return sites[kept]
