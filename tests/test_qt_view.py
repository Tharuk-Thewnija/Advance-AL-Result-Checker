"""Check that the actual QML view loads and settings bind to the controller."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject
from PySide6.QtWidgets import QApplication
from PySide6.QtQuick import QQuickItem
from qt_app.backend import Bridge
from qt_app.main import load_ui


class ViewTests(unittest.TestCase):
    def test_progress_geometry_and_activity_during_first_lookup(self):
        import time
        import threading
        from openpyxl import Workbook
        from PySide6.QtCore import QObject
        from al_results.models import WorkerEvent
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'LOCALAPPDATA': directory}):
            path = Path(directory) / 'sample.xlsx'
            book = Workbook()
            book.active.append(['NIC'])
            book.active.append(['900000000V'])
            book.active.append(['900000001V'])
            book.save(path)
            book.close()
            save, finish = threading.Event(), threading.Event()

            def collect(config, workbook, store, emit, stop, skip):
                store.close()
                save.wait(5)
                counts = dict(total=2, processed=1, completed=1, review=0, skipped=0, failed=0)
                emit(WorkerEvent('progress', counts))
                finish.wait(5)
                emit(WorkerEvent('stopped', dict(counts, reason='billing_unconfirmed')))

            def wait_for(condition):
                until = time.monotonic() + 5
                while not condition() and time.monotonic() < until:
                    app.processEvents()
                    time.sleep(.01)
                self.assertTrue(condition())

            def items(parent):
                for child in parent.childItems():
                    yield child
                    yield from items(child)

            bridge = Bridge(collector=collect)
            bridge.filePath = str(path)
            engine, window = load_ui(bridge)
            try:
                for width, height in [(1020, 750), (1600, 950)]:
                    window.resize(width, height)
                    app.processEvents()
                    tiles = [item for item in items(window.contentItem()) if item.objectName() == 'outcomeTile']
                    self.assertEqual(len(tiles), 4)
                    self.assertLessEqual(max(t.width() for t in tiles) - min(t.width() for t in tiles), 1)
                    for tile in tiles:
                        for name in ('outcomeLabel', 'outcomeCount'):
                            item = tile.findChild(QQuickItem, name)
                            middle = item.mapToItem(tile, item.width()/2, item.height()/2)
                            self.assertAlmostEqual(middle.x(), tile.width()/2, delta=1)
                progress = window.findChild(QObject, 'collectionProgress')
                motion = window.findChild(QObject, 'activitySweep')
                self.assertFalse(motion.property('visible'))
                bridge.startCollection()
                wait_for(lambda: bridge.collecting)
                self.assertEqual(progress.property('value'), 0)
                start = motion.property('x')
                wait_for(lambda: motion.property('visible') and motion.property('x') != start)
                save.set()
                wait_for(lambda: progress.property('value') == .5)
                bridge.creditUpdate.emit({'performance': '1 worker · 1 row · 3.0s'})
                finish.set()
                wait_for(lambda: not bridge.running)
                self.assertFalse(motion.property('visible'))
                self.assertEqual(progress.property('value'), .5)
                retry = window.findChild(QQuickItem, 'retryPendingManually')
                for height in (750, 820, 880):
                    window.resize(1020, height)
                    for _ in range(4):
                        app.processEvents()
                        time.sleep(.02)
                    self.assertTrue(retry.isVisible())
                    self.assertLess(retry.mapToItem(window.contentItem(), 0, retry.height()).y(), height - 85)
            finally:
                save.set()
                finish.set()
                wait_for(lambda: not bridge.running)
                window.close()
                bridge.timer.stop()
                engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_real_view_settings_and_search_bindings(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'LOCALAPPDATA': directory}):
            bridge = Bridge()
            engine, window = load_ui(bridge)
            warnings = []
            engine.warnings.connect(lambda errors: warnings.extend(str(e) for e in errors))
            try:
                app.processEvents()
                self.assertEqual(window.title(), 'A/L Results Collector')
                from PySide6.QtCore import QObject
                year = window.findChild(QObject, 'examYearInput')
                self.assertIsNotNone(year)
                year.setProperty('text', '2024')
                QMetaObject.invokeMethod(year, 'textEdited')
                self.assertEqual(bridge.examYear, '2024')
                search = window.findChild(QObject, 'subjectSearch')
                search.setProperty('text', '20'); app.processEvents()
                self.assertEqual(bridge.filtered.rowCount(), 1)
                auto = window.findChild(QObject, 'autoSubjects')
                self.assertFalse(auto.property('checked'))
                QMetaObject.invokeMethod(auto, 'click'); app.processEvents()
                self.assertTrue(bridge.autoSubjects)
                self.assertFalse(search.property('visible'))
                self.assertFalse(window.findChild(QObject, 'subjectList').property('visible'))
                self.assertEqual(bridge.captchaMode, 'Manual')
                QMetaObject.invokeMethod(auto, 'click'); app.processEvents()
                self.assertTrue(search.property('visible'))
                self.assertEqual(bridge.source.selected, {'20'})
                bridge.selectField('Candidate Name', True); app.processEvents()
                def visual_item(item, name):
                    if item.objectName() == name:
                        return item
                    for child in item.childItems():
                        found = visual_item(child, name)
                        if found is not None:
                            return found
                checkbox = visual_item(window.contentItem(), 'field-Candidate Name')
                self.assertIsNotNone(checkbox)
                self.assertTrue(checkbox.property('checked'))
                for i in range(100):
                    bridge.log(f'Activity line {i}')
                import time
                deadline = time.monotonic() + 2
                scroll = window.findChild(QObject, 'activityScroll')
                self.assertIsNotNone(scroll)
                flickable = scroll.property('contentItem')
                while flickable.property('contentY') <= 0 and time.monotonic() < deadline:
                    app.processEvents(); time.sleep(.01)
                self.assertGreater(flickable.property('contentY'), 0)
                self.assertFalse(warnings, warnings)
            finally:
                bridge.requestClose(); bridge.timer.stop()
                window.close(); engine.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
