"""Targeted release checks. Run with an installed QGIS python-qgis launcher."""
import csv
import os
import sys
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from qgis.core import QgsApplication, QgsProject, QgsVectorLayer, QgsFeature, QgsGeometry, QgsSettings, Qgis
from qgis.PyQt.QtCore import QT_VERSION_STR, QSettings
import numpy as np

root = Path(__file__).resolve().parents[1]
workspace = tempfile.TemporaryDirectory()
with ZipFile(root / 'dist/irregular_grid_planner-0.2.3.zip') as archive:
    assert archive.testzip() is None
    archive.extractall(workspace.name)
sys.path.insert(0, workspace.name)
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, workspace.name)
QgsApplication.setPrefixPath(os.environ['QGIS_PREFIX_PATH'], True)
app = QgsApplication([], True, workspace.name)
app.initQgis()
from irregular_grid_planner import engine, logistics, spatial
from irregular_grid_planner.guide import CURVES, METHODS
from irregular_grid_planner.i18n import tr
from irregular_grid_planner.plugin import PlannerDialog


class ReleaseChecks(unittest.TestCase):
    def test_corridors(self):
        # Main road runs west to east. A short northern spur terminates at its midpoint.
        main = [(x, 0) for x in range(0, 81, 10)]
        points = np.asarray(main + [(40, 10), (40, 20), (0, 100), (10, 100)], dtype=float)
        runs = [np.arange(9), [4, 9, 10], [11, 12]]
        old = [(0, 100)]
        def select(cap):
            return logistics.select(points, runs, old, 15, 15, cap, lambda *args: None)
        ids = select(0)
        self.assertEqual(list(ids), [0, 2, 4, 6, 8])
        self.assertEqual(list(select(3)), list(ids[:3]))
        self.assertTrue((engine.nearest(points[ids], old) >= 15).all())

        # Both continuations support multiple stations. Prefer straight ahead
        # even when the turning branch appears first in the input.
        points = np.array([(x, 0) for x in range(0, 81, 10)] + [(40, 20), (40, 40), (-20, 0)])
        ids = logistics.select(points, [[4, 9, 10], [11, *range(9)]], [], 15, 15, 5,
                               lambda *args: None)
        self.assertEqual(list(ids), [11, 0, 2, 4, 6])

    def test_curve_cutoff(self):
        def curve(areas):
            return [dict(stations=i, additional_area_km2=area) for i, area in enumerate(areas)]

        gains = curve([0, 1, 1.9, 2, 2])
        for percent, count in [(0, 0), (50, 1), (95, 2), (95.1, 3), (100, 3)]:
            self.assertEqual(engine.coverage_prefix(gains, percent), count)
        self.assertEqual(engine.coverage_prefix(curve([0, 0, 0]), 95), 0)
        self.assertEqual(engine.coverage_prefix(curve([0]), 100), 0)

    def test_reverse_greedy(self):
        cells = np.column_stack((np.arange(21) * 10, np.zeros(21)))
        before = np.full(21, np.inf)
        before[-1] = 0  # Cell already covered by a previous survey.
        sites = np.vstack([cells, [0.1, 0]])
        for percent, count in [(100, 20), (95, 19), (50, 10), (0, 0)]:
            reduced = engine.reduce_stations(sites, cells, before, 1, percent, lambda *args: None)
            self.assertEqual(len(reduced), count)
            actual = (before > 1) & (engine.nearest(cells, reduced) <= 1)
            self.assertEqual(actual.sum(), count)
        empty = engine.reduce_stations(sites, cells, np.zeros(21), 1, 95, lambda *args: None)
        self.assertEqual(len(empty), 0)

    def test_dialog_comparison_and_reports(self):
        class Host:
            def mainWindow(self): return None
        roads = QgsVectorLayer('LineString?crs=EPSG:32723', 'Roads', 'memory')
        for wkt in ['LINESTRING(500000 8000000, 520000 8000000)',
                    'LINESTRING(520000 8000000, 540000 8000000)',
                    'LINESTRING(520000 8000000, 520000 8005000)']:
            feature = QgsFeature()
            feature.setGeometry(QgsGeometry.fromWkt(wkt))
            roads.dataProvider().addFeatures([feature])
        roads.updateExtents()
        project = QgsProject.instance()
        project.addMapLayer(roads)
        try:
            for locale in ['en_US', 'pt_BR']:
                settings = QgsSettings()
                settings.setValue('locale/overrideFlag', True)
                settings.setValue('locale/userLocale', locale)
                dialog = PlannerDialog(Host())
                dialog.show()
                app.processEvents()
                dialog.roads.setLayer(roads)
                dialog.area.setLayer(None)
                dialog.folder.setText(workspace.name)
                self.assertEqual(dialog.method.currentData(), 'coverage')
                self.assertFalse(dialog.thin.isChecked())
                self.assertEqual(dialog.retention.value(), 95)
                self.assertFalse(dialog.retention.isEnabled())
                self.assertEqual(dialog.thin.text(), 'Otimizar número de estações' if locale == 'pt_BR'
                                 else 'Optimize station count')
                cfg = dialog.config()
                def read_curve(folder):
                    with (Path(folder) / 'coverage_curve.csv').open(encoding='utf-8-sig') as stream:
                        return list(csv.DictReader(stream))
                def positions(folder):
                    layer = QgsVectorLayer(str(Path(folder) / 'planned.gpkg'), 'planned', 'ogr')
                    self.assertTrue(layer.isValid())
                    return [f.geometry().asWkt() for f in sorted(layer.getFeatures(), key=lambda f: f['id'])]
                _, full_dir = spatial.execute(cfg, lambda *args: None)
                curve = read_curve(full_dir)
                dialog.thin.setChecked(True)
                self.assertTrue(dialog.retention.isEnabled())
                dialog.retention.setValue(50)
                report, reduced_dir = spatial.execute(dialog.config(), lambda *args: None)
                threshold = float(curve[-1]['additional_area_km2']) / 2
                count = next(i for i, row in enumerate(curve) if float(row['additional_area_km2']) >= threshold)
                self.assertGreater(count, 0)
                self.assertLess(count, len(curve) - 1)
                self.assertEqual(read_curve(reduced_dir), curve[:count + 1])
                self.assertEqual(positions(reduced_dir), positions(full_dir)[:count])
                self.assertIn(tr(METHODS['coverage']), report)
                dialog.thin.setChecked(False)
                dialog.retention.setValue(95)
                dialog.method.setCurrentIndex(dialog.method.findData('optimized'))
                self.assertFalse(dialog.retention.isEnabled())
                cfg = dialog.config()
                cfg.update(interval=1000)
                _, full_dir = spatial.execute(cfg, lambda *args: None)
                with (Path(full_dir) / 'coverage_curve.csv').open(encoding='utf-8-sig') as stream:
                    full = list(csv.DictReader(stream))[-1]
                dialog.method.setCurrentIndex(dialog.method.findData('compare'))
                dialog.thin.setChecked(True)
                cfg = dialog.config()
                cfg.update(interval=1000, equal_budget=True)
                report, folder = spatial.execute(cfg, lambda *args: None)
                folder = Path(folder)
                with (folder / 'comparison.csv').open(encoding='utf-8-sig') as stream:
                    rows = {row['method']: row for row in csv.DictReader(stream)}
                self.assertEqual(set(rows), set(METHODS) - {'compare'})
                reduced = rows['optimized']
                self.assertLessEqual(int(reduced['new_stations']), int(full['stations']))
                self.assertGreaterEqual(float(reduced['gain_km2']), .95 * float(full['additional_area_km2']))
                self.assertLessEqual(int(rows['logistics']['new_stations']), int(rows['sequential']['new_stations']))
                self.assertEqual(report.count(tr('Additional area retained')), 2)
                for name in ['coverage_curves.html', 'optimized/coverage_curves.html', 'coverage/coverage_curves.html']:
                    html = (folder / name).read_text('utf8')
                    self.assertIn(tr('Full → reduced (change)'), html)
                    self.assertIn(tr(CURVES), html)
                    self.assertIn(tr(METHODS['logistics']), html)
                dialog.close()
        finally:
            project.removeAllMapLayers()


if __name__ == '__main__':
    print(Qgis.QGIS_VERSION, QT_VERSION_STR, flush=True)
    result = unittest.main(exit=False, verbosity=2)
    sys.exit(not result.result.wasSuccessful())
