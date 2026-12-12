import os
import traceback

from qgis.PyQt.QtCore import Qt, QUrl
from qgis.PyQt.QtGui import QIcon, QDesktopServices, QFontDatabase
from qgis.PyQt.QtWidgets import (QDialog, QVBoxLayout, QFormLayout, QHBoxLayout,
    QLabel, QPushButton, QComboBox, QListWidget, QListWidgetItem, QDoubleSpinBox,
    QSpinBox, QCheckBox, QLineEdit, QFileDialog, QDialogButtonBox, QMessageBox,
    QProgressDialog, QApplication, QGroupBox, QTextBrowser, QAbstractItemView, QScrollArea, QWidget)
from qgis.core import QgsProject, QgsVectorLayer
from .guide import METHODS, CURVES
from .i18n import tr
from .compat import QAction, LAYER_FILTER, POINT, LINE, POLYGON
from qgis.gui import QgsMapLayerComboBox

ROOT = os.path.dirname(__file__)


class Cancelled(Exception):
    pass


class PlannerDialog(QDialog):
    def __init__(self, iface):
        super().__init__(iface.mainWindow())
        self.iface = iface
        self.setWindowTitle('Irregular Grid Planner 0.2.3')
        self.resize(960, 650)
        outer = QVBoxLayout(self)
        scroll=QScrollArea(); scroll.setWidgetResizable(True)
        content=QWidget(); v=QVBoxLayout(content); scroll.setWidget(content); outer.addWidget(scroll,1)
        desc = QLabel(tr('Plan sampling stations along roads. All distances are horizontal, in a metric projection.'))
        desc.setWordWrap(True); v.addWidget(desc)
        inputs = QGroupBox(tr('Input layers')); f = QFormLayout(inputs)
        self.roads = QgsMapLayerComboBox(); self.roads.setFilters(LAYER_FILTER.LineLayer)
        self.area = QgsMapLayerComboBox(); self.area.setFilters(LAYER_FILTER.PolygonLayer)
        self.roads.setAllowEmptyLayer(True); self.area.setAllowEmptyLayer(True)
        self.area.setLayer(None); self.area.setToolTip(tr('Optional. If omitted, use the road network bounding rectangle as the analysis area.'))
        self.old = QListWidget(); self.old.setFixedHeight(54)
        self.old.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.old_status=QLabel(); self.old_status.setWordWrap(True)
        self.old.itemChanged.connect(self.update_old_status)
        f.addRow(tr('Road network (line)'), self.roads); f.addRow(tr('Survey boundary (optional)'), self.area)
        f.addRow(tr('Previous surveys (tick boxes)'), self.old)
        f.addRow(self.old_status)
        b = QPushButton(tr('Load vector files…')); b.clicked.connect(self.load_files); f.addRow(b)
        v.addWidget(inputs); self.refresh_old()
        pars = QGroupBox(tr('Planning parameters')); p = QFormLayout(pars)
        p.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.method = QComboBox()
        self.method.addItem(tr('Maximum Coverage (default)'), 'coverage')
        self.method.addItem(tr('Sequential'), 'sequential')
        self.method.addItem(tr('Optimized sequential'), 'optimized')
        self.method.addItem(tr('Regular grid approximation'), 'grid')
        self.method.addItem(tr('Logistics Priority'), 'logistics')
        self.method.addItem(tr('Compare all five methods'), 'compare')
        p.addRow(tr('Optimization method'), self.method)
        self.target = self.decimal(5, .01, 1000, ' km', 2)
        self.minnew = self.decimal(5, .01, 1000, ' km', 2)
        self.minold = self.decimal(5, .01, 1000, ' km', 2)
        self.interval = QSpinBox(); self.interval.setRange(1, 1000000); self.interval.setValue(250); self.interval.setSuffix(' m')
        self.res = QSpinBox(); self.res.setRange(0, 1000000); self.res.setSpecialValueText(tr('Automatic (target / 5)')); self.res.setSuffix(' m'); self.res.setValue(0)
        self.cap = QSpinBox(); self.cap.setRange(0, 1000000); self.cap.setSpecialValueText(tr('Unlimited')); self.cap.setValue(0)
        self.equal_budget=QCheckBox(tr('Limit alternatives to sequential station count')); self.equal_budget.setChecked(False)
        self.common_interval=QCheckBox(tr('Use same candidate interval for all methods')); self.common_interval.setChecked(False)
        self.gain=self.decimal(0,0,1000000,' km³',3)
        self.gain.setToolTip(tr('Coverage only: minimum improvement in the area integral of capped distance per new station. Zero stops at zero gain. Larger values can reduce field effort.'))
        self.target.setToolTip(tr('Coverage: radius of the capped-distance objective. Grid: node spacing. Sequential: road sampling interval.'))
        self.minnew.setToolTip(tr('Hard exclusion distance between new stations, measured in a straight line.'))
        self.minold.setToolTip(tr('Hard exclusion distance from every supplied previous station, including outside the boundary.'))
        self.interval.setToolTip(tr('Sampling interval for possible station sites along roads. Not the final station spacing.'))
        self.res.setToolTip(tr('Coverage analysis cell size. Auto uses target / 5 and coarsens if needed to limit the raster size.'))
        p.addRow(tr('Target spacing'), self.target)
        p.addRow(tr('Minimum spacing between new stations'), self.minnew)
        p.addRow(tr('Minimum distance from previous stations'), self.minold)
        v.addWidget(pars)
        advanced = self.section(v, tr('Advanced parameters'))
        advanced.addRow(tr('Candidate interval'), self.interval)
        advanced.addRow(tr('Coverage grid resolution'), self.res)
        advanced.addRow(tr('Maximum new stations'), self.cap)
        advanced.addRow(tr('Minimum marginal gain (coverage)'), self.gain)
        self.thin = QCheckBox(tr('Optimize station count'))
        self.retention = self.decimal(95, 0, 100, ' %', 1)
        self.retention_label = QLabel(tr('Additional coverage to retain'))
        advanced.addRow(self.thin)
        advanced.addRow(self.retention_label, self.retention)
        self.thin.toggled.connect(self.update_method)
        advanced.addRow(self.equal_budget)
        advanced.addRow(self.common_interval)
        self.method_info = QLabel()
        self.method_info.setWordWrap(True)
        advanced.addRow(self.method_info)
        self.method.currentIndexChanged.connect(self.update_method)
        self.update_method()
        o = self.section(v, tr('Output options'))
        self.combined=QCheckBox(tr('Combined stations (new + previous near survey)'))
        self.maps=QCheckBox(tr('Before and after distance rasters (km)'))
        self.gaps=QCheckBox(tr('Uncovered areas (distance > target)'))
        self.candidates=QCheckBox(tr('Candidate points (diagnostic)'))
        self.reference=QCheckBox(tr('Survey reference area'))
        for w in (self.combined,self.maps,self.gaps,self.candidates,self.reference): o.addRow(w)
        self.format=QComboBox(); self.format.addItem('GeoPackage (.gpkg)','GPKG'); self.format.addItem('ESRI Shapefile (.shp)','ESRI Shapefile')
        o.addRow(tr('Vector format'),self.format)
        self.folder=QLineEdit(); self.folder.setPlaceholderText(tr('Optional: temporary directory if blank'))
        browse=QPushButton(tr('Browse…')); browse.clicked.connect(self.browse)
        h=QHBoxLayout(); h.addWidget(self.folder); h.addWidget(browse); o.addRow(tr('Output folder'),h)
        v.addStretch()
        buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        run=buttons.addButton(tr('Run'),QDialogButtonBox.ButtonRole.AcceptRole); run.clicked.connect(self.accept)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(tr('Close'))
        buttons.rejected.connect(self.reject); outer.addWidget(buttons)

    @staticmethod
    def section(layout, title):
        toggle = QCheckBox(title)
        panel = QWidget()
        form = QFormLayout(panel)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        layout.addWidget(toggle)
        layout.addWidget(panel)
        panel.hide()
        toggle.toggled.connect(panel.setVisible)
        return form

    @staticmethod
    def decimal(value, lo, hi, suffix, decimals):
        s=QDoubleSpinBox(); s.setDecimals(decimals); s.setRange(lo,hi); s.setValue(value); s.setSuffix(suffix); return s

    def update_method(self):
        m=self.method.currentData(); self.interval.setEnabled(m!='sequential')
        self.equal_budget.setVisible(m=='compare'); self.common_interval.setVisible(m=='compare')
        self.gain.setEnabled(m in ('coverage','compare'))
        can_reduce = m in ('optimized', 'coverage', 'compare')
        self.thin.setVisible(can_reduce)
        self.retention.setVisible(can_reduce)
        self.retention.setEnabled(can_reduce and self.thin.isChecked())
        self.retention_label.setVisible(can_reduce)
        self.retention_label.setEnabled(self.retention.isEnabled())
        self.method_info.setText(tr(METHODS[m]) + '\n\n' + tr(CURVES))


    def update_old_status(self, *args):
        n=sum(self.old.item(i).checkState()==Qt.CheckState.Checked for i in range(self.old.count()))
        self.old_status.setText(tr('{0} previous layer(s) checked. Only checked layers are used for exclusion.').format(n))

    def refresh_old(self):
        checked={self.old.item(i).data(Qt.ItemDataRole.UserRole) for i in range(self.old.count()) if self.old.item(i).checkState()==Qt.CheckState.Checked}
        self.old.clear()
        for layer in sorted(QgsProject.instance().mapLayers().values(),key=lambda x:x.name().lower()):
            if isinstance(layer,QgsVectorLayer) and layer.geometryType()==POINT:
                item=QListWidgetItem(layer.name()); item.setData(Qt.ItemDataRole.UserRole,layer.id()); item.setFlags(item.flags()|Qt.ItemFlag.ItemIsUserCheckable); item.setCheckState(Qt.CheckState.Checked if layer.id() in checked else Qt.CheckState.Unchecked); self.old.addItem(item)
        self.update_old_status()

    def load_files(self):
        paths,_=QFileDialog.getOpenFileNames(self,tr('Load input vector files'),'',tr('Vector files (*.shp *.gpkg *.geojson *.json);;All files (*.*)'))
        loaded_points=set()
        for path in paths:
            layer=self.iface.addVectorLayer(path,os.path.splitext(os.path.basename(path))[0],'ogr')
            if layer and layer.isValid():
                if layer.geometryType()==LINE: self.roads.setLayer(layer)
                elif layer.geometryType()==POLYGON: self.area.setLayer(layer)
                elif layer.geometryType()==POINT: loaded_points.add(layer.id())
        self.refresh_old()
        for i in range(self.old.count()):
            item=self.old.item(i)
            if item.data(Qt.ItemDataRole.UserRole) in loaded_points: item.setCheckState(Qt.CheckState.Checked)
        self.update_old_status()

    def browse(self):
        path=QFileDialog.getExistingDirectory(self,tr('Select output folder'),self.folder.text())
        if path: self.folder.setText(path)

    def config(self):
        roads,area=self.roads.currentLayer(),self.area.currentLayer()
        if not roads: raise ValueError(tr('Select a road network layer.'))
        old=[QgsProject.instance().mapLayer(self.old.item(i).data(Qt.ItemDataRole.UserRole)) for i in range(self.old.count()) if self.old.item(i).checkState()==Qt.CheckState.Checked]
        if any(layer is None or not layer.isValid() for layer in old): raise ValueError(tr('A checked previous survey is missing or invalid.'))
        target=self.target.value()*1000
        method=self.method.currentData()
        interval=target if method=='sequential' else self.interval.value()
        if self.folder.text().strip() and not os.path.isdir(self.folder.text().strip()): raise ValueError(tr('Output folder does not exist.'))
        return dict(roads=roads,area=area,old=old,target=target,min_new=self.minnew.value()*1000,min_old=self.minold.value()*1000,interval=interval,res=self.res.value(),cap=self.cap.value(),method=method,thin=self.thin.isChecked(),retention=self.retention.value(),equal_budget=self.equal_budget.isChecked(),common_interval=self.common_interval.isChecked(),min_gain_km3=self.gain.value(),combined=self.combined.isChecked(),maps=self.maps.isChecked(),gaps=self.gaps.isChecked(),candidates=self.candidates.isChecked(),reference=self.reference.isChecked(),fmt=self.format.currentData(),folder=self.folder.text().strip())


class IrregularGridPlanner:
    def __init__(self,iface): self.iface=iface; self.action=None
    def initGui(self):
        self.action=QAction(QIcon(os.path.join(ROOT,'icon.svg')),'Irregular Grid Planner',self.iface.mainWindow()); self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu('&Irregular Grid Planner',self.action); self.iface.addToolBarIcon(self.action)
    def unload(self):
        if self.action:
            self.iface.removePluginMenu('&Irregular Grid Planner',self.action); self.iface.removeToolBarIcon(self.action); self.action=None
    def run(self):
        dlg=PlannerDialog(self.iface)
        while dlg.exec():
            try: c=dlg.config()
            except Exception as e: QMessageBox.warning(dlg,'Irregular Grid Planner',tr(str(e))); continue
            if c['old']:
                msg=tr('Previous surveys to be used for exclusion (radius: %g km):\n')% (c['min_old']/1000)
                msg+='\n'.join('• '+layer.name()+' ('+str(layer.featureCount())+tr(' features)') for layer in c['old'])
            elif dlg.old.count():
                msg=tr('No previous survey is checked. Existing point layers will be ignored. Continue without previous stations?')
            else:
                break
            if QMessageBox.question(dlg,tr('Confirm previous surveys'),msg,QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)!=QMessageBox.StandardButton.Yes: continue
            break
        else: return
        progress=QProgressDialog(tr('Preparing inputs…'),tr('Cancel'),0,100,self.iface.mainWindow()); progress.setWindowTitle('Irregular Grid Planner'); progress.setWindowModality(Qt.WindowModality.WindowModal); progress.setMinimumDuration(0); progress.setAutoClose(False); progress.setAutoReset(False); progress.show()
        def tick(label,n=0,total=0):
            progress.setLabelText(tr(label)); progress.setValue(int(100*n/max(total,1)) if total else 0); QApplication.processEvents()
            if progress.wasCanceled(): raise Cancelled()
        try:
            from . import spatial
            report, output_folder=spatial.execute(c,tick)
        except Cancelled:
            progress.close(); self.iface.messageBar().pushInfo('Irregular Grid Planner',tr('Planning cancelled. No result layers were added.')); return
        except Exception as e:
            progress.close(); traceback.print_exc(); QMessageBox.critical(self.iface.mainWindow(),'Irregular Grid Planner',tr(str(e))); return
        finally: progress.close()
        summary=QDialog(self.iface.mainWindow()); summary.setWindowTitle(tr('Irregular Grid Planner — results')); summary.resize(1080,640)
        v=QVBoxLayout(summary); text=QTextBrowser(); text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)); text.setPlainText(report); text.setLineWrapMode(QTextBrowser.LineWrapMode.NoWrap); v.addWidget(text); open_folder=QPushButton(tr('Open output folder')); open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(output_folder))); v.addWidget(open_folder); chart=QPushButton(tr('Open coverage curves')); chart.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.join(output_folder,'coverage_curves.html')))); v.addWidget(chart); b=QDialogButtonBox(QDialogButtonBox.StandardButton.Close); b.button(QDialogButtonBox.StandardButton.Close).setText(tr('Close')); b.rejected.connect(summary.reject); v.addWidget(b); summary.exec()


