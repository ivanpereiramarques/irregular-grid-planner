"""Bindings shared by QGIS 3 / Qt 5 and QGIS 4 / Qt 6."""
from qgis.core import Qgis, QgsWkbTypes, QgsMapLayerProxyModel
from qgis.PyQt.QtCore import QT_VERSION_STR, QMetaType

if QT_VERSION_STR.startswith("6"):
    from qgis.PyQt.QtGui import QAction
else:
    from qgis.PyQt.QtWidgets import QAction

INT, DOUBLE, STRING = QMetaType.Type.Int, QMetaType.Type.Double, QMetaType.Type.QString

POINT, LINE, POLYGON = Qgis.GeometryType.Point, Qgis.GeometryType.Line, Qgis.GeometryType.Polygon
WKB = getattr(Qgis, "WkbType", QgsWkbTypes)
LAYER_FILTER = getattr(Qgis, "LayerFilter", QgsMapLayerProxyModel)
LINEAR = Qgis.ShaderInterpolationMethod.Linear
