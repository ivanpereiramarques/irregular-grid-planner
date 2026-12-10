def classFactory(iface):
    from .plugin import IrregularGridPlanner
    return IrregularGridPlanner(iface)
