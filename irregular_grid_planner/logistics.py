"""Prioritize connected road corridors using the original ordered candidate IDs."""
from collections import defaultdict

import numpy as np
from scipy.spatial import cKDTree

from .engine import nearest


def corridors(runs):
    """Join adjacent road parts through degree-two endpoints, including cycles."""
    # A side road can also terminate at a sampled interior site of a trunk.
    junctions = {end for run in runs for end in (run[0], run[-1])}
    segments = []
    for run in runs:
        start = 0
        for k in range(1, len(run) - 1):
            if run[k] in junctions:
                segments.append(run[start:k + 1])
                start = k
        segments.append(run[start:])
    runs = segments
    adjacent = defaultdict(list)
    for i, run in enumerate(runs):
        for end in (run[0], run[-1]):
            adjacent[end].append(i)
    used = set()
    starts = [(end, i) for end, edges in adjacent.items() if len(edges) != 2 for i in edges]
    starts.extend((run[0], i) for i, run in enumerate(runs))
    for end, i in starts:
        if i in used:
            continue
        path = []
        while i not in used:
            used.add(i)
            run = runs[i] if runs[i][0] == end else runs[i][::-1]
            path.extend(run[1:] if path else run)
            end = run[-1]
            if len(adjacent[end]) != 2:
                break
            a, b = adjacent[end]
            i = b if i == a else a
        yield np.asarray(path, dtype=int)


def select(points, runs, old, min_new, min_old, cap, progress):
    paths = list(corridors(runs))
    active = nearest(points, old) >= min_old - 1e-7
    tree = cKDTree(points)
    adjacent = defaultdict(list)
    for i, path in enumerate(paths):
        adjacent[path[0]].append((i, False))
        adjacent[path[-1]].append((i, True))

    def direction(a, b):
        v = points[b] - points[a]
        return v / max(np.linalg.norm(v), 1e-12)

    # Rank the seed corridors by a spacing-aware estimate of eligible sites.
    capacity = []
    sparse = set()
    for i, path in enumerate(paths):
        if i % 64 == 0:
            progress('Ranking road corridors', i, len(paths))
        ends = [len(adjacent[end]) for end in (path[0], path[-1])]
        terminal = min(ends) == 1 and max(ends) >= 3
        junction = points[path[0] if ends[0] > ends[1] else path[-1]]
        last = None
        count = 0
        for idx in path[active[path]]:
            if terminal and np.linalg.norm(points[idx] - junction) < min_new - 1e-7:
                continue
            if last is None or np.linalg.norm(points[idx] - last) >= min_new - 1e-7:
                count += 1
                last = points[idx]
        capacity.append(count)
        if terminal and count <= 1:
            sparse.add(i)

    seeds = sorted(range(len(paths)), key=lambda i: (i in sparse, -capacity[i], i))
    visited = set()
    chosen = []
    for seed in seeds:
        if seed in visited:
            continue
        # Start from the less connected end to approach junctions along the road.
        path = paths[seed]
        reverse = len(adjacent[path[-1]]) < len(adjacent[path[0]])
        stack = [(seed, reverse)]
        while stack:
            i, reverse = stack.pop()
            if i in visited:
                continue
            visited.add(i)
            if len(visited) % 64 == 1:
                progress('Selecting connected corridors', len(visited), len(paths))
            path = paths[i][::-1] if reverse else paths[i]
            if i == seed or i not in sparse:
                for position, idx in enumerate(path):
                    if position and position % 4096 == 0:
                        progress('Selecting connected corridors', len(visited), len(paths))
                    if not active[idx]:
                        continue
                    chosen.append(idx)
                    if cap and len(chosen) >= cap:
                        return np.asarray(chosen, dtype=int)
                    near = np.asarray(tree.query_ball_point(points[idx], min_new), dtype=int)
                    dist = np.linalg.norm(points[near] - points[idx], axis=1)
                    active[near[dist < min_new - 1e-7]] = False
            # Stack the entry junction first so the exit continuation is visited next.
            for end, previous in ((path[0], path[min(1,len(path)-1)]),
                                  (path[-1], path[max(0,len(path)-2)])):
                incoming = direction(previous, end)
                options = []
                for j, backwards in adjacent[end]:
                    if j in visited:
                        continue
                    other = paths[j][::-1] if backwards else paths[j]
                    outgoing = direction(end, other[min(1,len(other)-1)])
                    options.append((j not in sparse, float(incoming @ outgoing), capacity[j], -j, backwards))
                for _, _, _, neg_j, backwards in sorted(options):
                    stack.append((-neg_j, backwards))
    return np.asarray(chosen, dtype=int)
