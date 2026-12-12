# Irregular Grid Planner 0.2.3

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.25071984.svg)](https://doi.org/10.5281/zenodo.25071984)

Spatial sampling network optimization along roads and linear features for gravity surveys, geochemical sampling and environmental monitoring.

Originally developed for ground gravity surveys, Irregular Grid Planner also supports geological fieldwork and soil sampling where stations must lie along roads, tracks or other linear features. Its five planning methods account for existing stations, minimum spacing and study area boundaries. Comparative statistics and coverage curves show how sampling density and spatial coverage change with the number of stations.

The plugin runs locally. It uses PyQGIS, Qt through `qgis.PyQt`, NumPy, SciPy (cKDTree), GDAL/OGR with PROJ, and QGIS native Processing for boundary-based road selection.

## Demonstration

Compare five road-based sampling plans in QGIS, inspect their coverage curves and view the planned stations on the map.

[![Planned sampling stations in Roraima, Brazil, displayed in QGIS](docs/media/irregular-grid-planner.jpg)][demo-video]

[Watch the demonstration (57 seconds, no audio)][demo-video]

[demo-video]: https://cdn.jsdelivr.net/gh/ivanpereiramarques/irregular-grid-planner@f78d649/docs/media/irregular-grid-planner.mp4

## Install and run locally

Download [irregular_grid_planner-0.2.3.zip](https://github.com/ivanpereiramarques/irregular-grid-planner/releases/download/v0.2.3/irregular_grid_planner-0.2.3.zip) from the [stable release](https://github.com/ivanpereiramarques/irregular-grid-planner/releases/tag/v0.2.3). Irregular Grid Planner is awaiting approval in the [official QGIS Plugin Repository](https://plugins.qgis.org/plugins/irregular_grid_planner/) (Plugin ID 7422).

From a source checkout, run `python scripts/package.py` to build the ZIP in `dist/`.

In QGIS 3.44 (Qt 5) or QGIS 4 (Qt 6), choose **Plugins → Manage and Install Plugins → Install from ZIP**, select `irregular_grid_planner-0.2.3.zip` and enable **Irregular Grid Planner**. Open the plugin from the Plugins menu or toolbar. The interface, reports and offline charts use Brazilian Portuguese for the QGIS pt_BR interface language and English otherwise.

1. Select a line road network. Optionally select a polygon survey boundary and check any previous point surveys. Vector files can also be loaded from the dialog. Confirm the previous surveys when prompted.
2. Choose the method and spacing. The default is Maximum Coverage, with a 5 km target, 5 km between new stations and 5 km from previous stations. Exclusions use straight-line horizontal distances, including distances to previous stations outside the boundary.
3. Expand **Advanced parameters** for the candidate interval (250 m), evaluation grid (automatic, target / 5), station cap (unlimited), marginal gain threshold (zero) and comparison settings. Expand **Output options** to choose a permanent directory, format or extra layers.
4. Select **Run**. Each run writes a separate directory. A blank output directory uses temporary storage. The results dialog opens the output folder or coverage curves.

## Methods

| Method | Use and limitations |
| --- | --- |
| Sequential | Samples roads at target spacing and accepts sites in X/Y order. This gives a reproducible baseline, but the coordinate order can favor one side when the station budget is small. |
| Optimized sequential | Relocates sequential sites within half the target spacing to maintain or improve target coverage and capped distance. This improves a baseline locally. Optional thinning then removes the least costly site one at a time, protecting only the selected share of additional target-radius area. Other metrics may worsen. |
| Maximum Coverage (default) | Chooses the greatest remaining reduction in capped distance over evaluation cells. This targets poorly served areas, but can scatter sites across roads and does not guarantee a global optimum. |
| Regular grid approximation | Snaps nominal grid nodes to eligible road sites within half a cell diagonal. This approximates regular spacing, but inaccessible or already represented nodes may be skipped. |
| Logistics Priority | Starts on a productive road corridor and favors straight continuations at connected junctions. It skips side trips onto dead ends with at most one estimated extra stop beyond the junction spacing. This concentrates fieldwork but can leave gaps. Split roads at real junctions for reliable connectivity. Access rules, travel times and driving routes are outside the model. |

**Compare all five methods.** Compare five layouts on the same evaluation grid. The optional sequential budget caps coverage, grid and logistics. A common candidate interval makes the sampling density comparable. Both comparison controls start unchecked. Sequential normally samples at target spacing. Alternatives use the candidate interval.

In **Advanced parameters**, **Optimize station count** starts unchecked. Enable it to set the percentage of additional covered area to preserve (initially 95%). The reference is the full solution for the selected method and its current settings, excluding cells already covered by previous surveys.

- **Maximum Coverage** keeps the shortest prefix of the greedy selection whose cumulative additional area reaches the threshold. A late plateau can therefore be dropped even at 100%.
- **Optimized Sequential** removes the station with the smallest exclusive area and recalculates contributions after every removal. Surviving stations keep their relative order.
- **Compare all five methods** applies these rules separately to those two methods. Reports show full and retained station counts, actual area retained and metric changes. A zero target or zero additional area yields zero retained stations. When the full additional area is zero, the retained percentage is undefined.

## Coordinates and interpretation

The plugin uses GDAL/PROJ with traditional GIS X/Y axis order. It tries the CRS authority first, then the available WKT and PROJ definitions. Compact regional areas use local UTM where applicable. Larger extents use a local azimuthal equidistant projection and may have appreciable distortion.

A supplied boundary is repaired and dissolved. Native spatial extraction in the road CRS has a full-scan fallback. Sampling retains the road geometry and its original sampling origin. Candidates on the boundary are included, and candidates inside holes are excluded. A short crossing can yield no in-area candidate at a coarse interval. Without a boundary, coverage is evaluated inside the projected road bounding rectangle, expanded to at least the target spacing in each dimension.

Coverage percentages use evaluation cell centres. The evaluation grid coarsens as needed to respect a 250,000-cell limit. Candidate generation has a one-million-point limit. Gains describe estimated changes in covered area (km²) and capped-distance integral (km³). The optimization is local and does not guarantee a global optimum or minimum field cost.

## Reading coverage curves

The horizontal axis counts new stations in export order, starting with previous surveys at zero. Selection order need not match collection order. Cumulative area (km²) measures newly covered cells within the target radius. Marginal area (km²) is the increment from one station. Capped-distance gain (km³) integrates distance reduction times cell area, cumulatively or per station. Compare curves at the same count: a flat area curve can still show shorter distances within covered areas. Neither measure predicts travel time.

## Results

Each method writes planned stations (GeoPackage by default, or Shapefile), `report.txt`, `coverage_curve.csv` and an offline `coverage_curves.html`. The planned layer includes `id`, `gain_km3`, `old_km` and `new_km`. Undefined nearest-neighbour distances are NULL. Curves start with previous stations at row zero and follow exported station order.

Optional layers include combined stations, candidate diagnostics, before/after distance GeoTIFFs in km, uncovered polygons and the reference area. Combined output includes previous stations within the greater of the target and previous-station exclusion distances from the area. A distance raster requires at least one station for the corresponding stage. Comparison adds method subdirectories, a combined chart, a summary report and `comparison.csv`. Initially only the sequential group is visible. Within a visible group the planned stations and optional after-distance map are shown.

## Citation

Marques, I. P. (2026). *Irregular Grid Planner* (Version 0.2.3) [Computer software]. Zenodo. [https://doi.org/10.5281/zenodo.25109579](https://doi.org/10.5281/zenodo.25109579)

The [project DOI](https://doi.org/10.5281/zenodo.25071984) covers all versions. For reproducible research, cite the specific version you used. The [0.2.2 archive](https://doi.org/10.5281/zenodo.25071985) remains available.

## Authorship and license

Independent development by Ivan Pereira Marques (ivanpereiramarques@gmail.com), ORCID 0000-0001-7817-3831. Licensed under GPL-3.0-only. See [LICENSE](LICENSE) and [CITATION.cff](CITATION.cff).

