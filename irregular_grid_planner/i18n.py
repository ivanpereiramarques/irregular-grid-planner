"""Localize display text using the QGIS interface language."""
import json
from functools import lru_cache
from pathlib import Path

from qgis.core import QgsApplication, QgsSettings


@lru_cache(maxsize=1)
def _portuguese():
    with Path(__file__).with_name('pt_BR.json').open(encoding='utf-8') as source:
        return json.load(source)


def tr(source):
    settings = QgsSettings()
    language = QgsApplication.locale()
    if settings.value('locale/overrideFlag', False, type=bool):
        language = settings.value('locale/userLocale', language)
    if (language or '').replace('-', '_').lower() == 'pt_br':
        return _portuguese().get(source, source)
    return source


def method_name(method):
    return tr({'sequential': 'Sequential', 'optimized': 'Optimized sequential',
               'coverage': 'Maximum coverage', 'grid': 'Regular grid', 'logistics': 'Logistics Priority'}[method])

