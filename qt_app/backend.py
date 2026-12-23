"""GUI-thread controller. All workbook, browser and SQLite work runs in Tasks."""
from collections import Counter, deque
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import threading
import time
from uuid import uuid4

from PySide6.QtCore import QObject, Property, QTimer, QUrl, Qt, Signal, Slot
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QFileDialog

from al_results.checkpoints import CheckpointMismatch, CheckpointStore, checkpoint_path
from al_results.collector import collect
from al_results.events import EventBuffer
from al_results.failure_report import capture_failures
from al_results.excel_io import load_workbook, validate_rows, export_results
from al_results.models import RunConfig, WorkerEvent, collection_counts
from al_results.settings import load_preferences, save_preferences, validate_config
from al_results.subjects import FIELDS
from .subjects import Subjects, SubjectFilter
from .workers import Task
from al_results.nonecap.client import Client, ServiceError
from al_results.nonecap.budget import Budget, LimitReached, ChargeUnconfirmed
from al_results.nonecap.collector import AutomaticCollector, MAX_WORKERS
from al_results.nonecap.solver import Solver


class Bridge(QObject):
    stateChanged = Signal()
    timingChanged = Signal()
    selectionChanged = Signal()
    settingsChanged = Signal()
    themeChanged = Signal()
    logChanged = Signal()
    readyToClose = Signal()
    diagnosticsChanged = Signal()
    captchaChanged = Signal()
    creditUpdate = Signal(dict)

    def __init__(self, *, mock=False, collector=None, client_factory=Client):
        super().__init__()
        self._mode, self._api_key = 'Manual', ''
        self._credit_limit, self._max_attempts = '10', '3'
        self._worker_count, self._skip_worker = '1', '1'
        self._performance = ''
        self._balance = 'Balance not checked'
        self._auto_status = 'Manual mode: solve CAPTCHA in Chrome. No automatic requests.'
        self.budget = Budget()
        self.client_factory = client_factory
        self._mock = mock
        if collector is None and mock:
            from .mock_data import MockCollector
            collector = MockCollector()
        self._collector = collector or (collect if mock else AutomaticCollector(self.creditUpdate.emit))
        self._diagnostics = ''
        prefs = load_preferences()
        self.source = Subjects(prefs['subjects'], self)
        self._auto_subjects = prefs['auto_subjects']
        self.filtered = SubjectFilter(self.source, self)
        self.source.selectionChanged.connect(self.selectionChanged)
        self._fields = set(prefs['fields'])
        self._theme = prefs['appearance']
        self._path = self._folder = ''
        self._year = prefs['year']; self._timeout = str(prefs['timeout'])
        self._phase = 'idle'; self._stage = 'configure'
        self._status = 'Choose a student workbook to get started.'
        self._current = 'No student in progress'
        self._outcome = 'Ready'
        self._active_workers = {}
        self._pausing = False
        self._run_started = self._last_save = None
        self._elapsed, self._since_save = 0, -1
        self._retry_total = self._run_saved = 0
        self._counts = collection_counts(0)
        self._logs = deque(['Ready. Progress is saved locally; any NoneCAP key stays in memory only.'], maxlen=200)
        self._task = None; self._prepared = None
        self._book = self._config = None
        self._has_results = False; self._last_output = ''
        self._closing = False
        self.stop_event = threading.Event(); self.skip_event = threading.Event()
        self.events = EventBuffer()
        self.timer = QTimer(self)
        self.timer.setInterval(40); self.timer.timeout.connect(self._drain)
        self.timer.start()
        self.creditUpdate.connect(self._credit_update, Qt.ConnectionType.QueuedConnection)
        QGuiApplication.styleHints().colorSchemeChanged.connect(lambda _: self.themeChanged.emit())

    mockMode = Property(bool, lambda self: self._mock, constant=True)
    diagnostics = Property(str, lambda self: self._diagnostics, notify=diagnosticsChanged)
    subjects = Property(QObject, lambda self: self.filtered, constant=True)
    fields = Property('QVariantList', lambda self: list(FIELDS), constant=True)
    selectedFields = Property('QVariantList', lambda self: sorted(self._fields), notify=selectionChanged)
    selectedCount = Property(int, lambda self: len(self.source.selected), notify=selectionChanged)
    total = Property(int, lambda self: self._counts['total'], notify=stateChanged)
    processed = Property(int, lambda self: self._counts['processed'], notify=stateChanged)
    completed = Property(int, lambda self: self._counts['completed'], notify=stateChanged)
    review = Property(int, lambda self: self._counts['review'], notify=stateChanged)
    skipped = Property(int, lambda self: self._counts['skipped'], notify=stateChanged)
    failed = Property(int, lambda self: self._counts['failed'], notify=stateChanged)
    running = Property(bool, lambda self: self._phase != 'idle', notify=stateChanged)
    collecting = Property(bool, lambda self: self._phase == 'collecting' and not self.stop_event.is_set(), notify=stateChanged)
    phase = Property(str, lambda self: self._phase, notify=stateChanged)
    stage = Property(str, lambda self: self._stage, notify=stateChanged)
    elapsedSeconds = Property(int, lambda self: self._elapsed, notify=timingChanged)
    secondsSinceSave = Property(int, lambda self: self._since_save, notify=timingChanged)
    retryProgress = Property(bool, lambda self: self._retry_total > 0, notify=stateChanged)
    progressRows = Property(int, lambda self: self._run_saved if self.retryProgress else self.processed,
                            notify=stateChanged)
    progressTotal = Property(int, lambda self: self._retry_total or self.total, notify=stateChanged)
    canExport = Property(bool, lambda self: self._has_results and not self.running, notify=stateChanged)
    canRetryPendingManually = Property(bool, lambda self: not self.running and not self._mock
                                       and self._book is not None and self.total > self.processed,
                                       notify=stateChanged)
    lastOutput = Property(str, lambda self: self._last_output, notify=stateChanged)
    needsDecision = Property(bool, lambda self: self._prepared is not None, notify=stateChanged)
    decisionMismatch = Property(bool, lambda self: bool(self._prepared and self._prepared['mismatch']), notify=stateChanged)
    retryCounts = Property('QVariantMap', lambda self: self._prepared['retry_counts'] if self._prepared else {},
                           notify=stateChanged)
    decisionText = Property(str, lambda self: (
        'Saved Qt progress belongs to another workbook or different selections. Start fresh to archive it, or cancel to keep it.'
        if self.decisionMismatch else
        f"{self._prepared['saved'] if self._prepared else 0} rows saved. Resume collects pending rows and any retries you select. Start fresh archives this progress."), notify=stateChanged)
    logText = Property(str, lambda self: '\n'.join(self._logs), notify=logChanged)
    systemDark = Property(bool, lambda self: QGuiApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark, notify=themeChanged)

    @Property(str, notify=stateChanged)
    def progressState(self):
        if self._phase == 'collecting':
            if self._pausing:
                return 'Pausing'
            return 'Running' if self.collecting else 'Stopping'
        return {'loading': 'Loading', 'decision': 'Waiting', 'checking': 'Checking',
                'exporting': 'Exporting'}.get(self._phase, self._outcome)

    @Property(str, notify=stateChanged)
    def status(self):
        if not self.collecting or self._pausing or not self._active_workers:
            return self._status
        counts = Counter(stage for _, stage in self._active_workers.values())
        labels = {'checking': 'checking credits', 'verifying': 'verifying', 'results': 'fetching results',
                  'retrying': 'retrying verification', 'saving': 'saving'}
        return '  ·  '.join(f'{counts[key]} {label}' for key, label in labels.items() if counts[key])

    @Property(str, notify=stateChanged)
    def currentStudent(self):
        if self._active_workers:
            number = int(self._skip_worker)
            if number not in self._active_workers:
                number = min(self._active_workers)
            return self._active_workers[number][0]
        return self._current

    def _tick(self):
        if self._run_started is None:
            return
        now = time.monotonic()
        elapsed = int(now - self._run_started)
        since_save = int(now - self._last_save) if self._last_save is not None else -1
        if (elapsed, since_save) != (self._elapsed, self._since_save):
            self._elapsed, self._since_save = elapsed, since_save
            self.timingChanged.emit()

    @Property(str, notify=themeChanged)
    def theme(self):
        return self._theme

    @theme.setter
    def theme(self, value):
        if value in ('System', 'Light', 'Dark'):
            self._theme = value; self.themeChanged.emit()

    def _setting(name, notify):
        def get(self):
            return getattr(self, name)
        def set(self, value):
            if not self.running:
                setattr(self, name, value); self.settingsChanged.emit()
        return Property(str, get, set, notify=notify)

    filePath = _setting('_path', settingsChanged)
    outputFolder = _setting('_folder', settingsChanged)
    examYear = _setting('_year', settingsChanged)
    captchaTimeout = _setting('_timeout', settingsChanged)

    @Property(bool, notify=selectionChanged)
    def autoSubjects(self):
        return self._auto_subjects

    @autoSubjects.setter
    def autoSubjects(self, value):
        if not self.running and value != self._auto_subjects:
            self._auto_subjects = value
            self.selectionChanged.emit()

    @Slot(str)
    def search(self, query):
        self.filtered.search(query)

    @Slot(str, bool)
    def selectSubject(self, subject_id, checked):
        if not self.running and not self.autoSubjects:
            self.source.select(subject_id, checked)

    @Slot()
    def clearSubjects(self):
        if not self.running and not self.autoSubjects:
            self.source.clear()

    @Slot(str, bool)
    def selectField(self, name, checked):
        if not self.running and name in FIELDS:
            if checked:
                self._fields.add(name)
            else:
                self._fields.discard(name)
            self.selectionChanged.emit()

    @Slot()
    def browse(self):
        if self.running or self._mock:
            return
        path, _ = QFileDialog.getOpenFileName(None, 'Choose a student workbook', '', 'Excel workbooks (*.xlsx *.xls)')
        if path:
            self.filePath = path

    @Slot()
    def browseFolder(self):
        if not self.running:
            folder = QFileDialog.getExistingDirectory(None, 'Choose an output folder', self._folder)
            if folder:
                self.outputFolder = folder

    @Slot()
    def openFolder(self):
        if self._last_output:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self._last_output).parent)))

    def log(self, text):
        self._logs.append(f'{datetime.now():%H:%M:%S}  {text}')
        self.logChanged.emit()

    def update_diagnostics(self, text):
        self._diagnostics = text
        self.diagnosticsChanged.emit()

    def _persist(self):
        try:
            save_preferences(dict(appearance=self.theme, subjects=[s.id for s in self.source.items if s.id in self.source.selected],
                                  auto_subjects=self.autoSubjects,
                                  fields=[f for f in FIELDS if f in self._fields], year=self._year,
                                  timeout=int(self._timeout)))
        except (OSError, ValueError):
            self.log('Preferences could not be saved. Collection progress is stored separately.')

    def _launch(self, phase, status, operation):
        self._phase = phase; self._status = status
        if phase == 'collecting':
            self._run_started = time.monotonic()
            self._last_save = None
            self._elapsed, self._since_save, self._run_saved = 0, -1, 0
            self._performance = ''
            self._pausing = False
            self._active_workers.clear()
            self.timingChanged.emit()
            self.captchaChanged.emit()
        task = Task(operation, self)
        self._task = task
        task.finished.connect(self._task_finished)
        self.stateChanged.emit()
        task.start()

    def _drain(self):
        # Only progress/current/log are drained during work. Terminal events must
        # wait for thread completion before controls or the window are released.
        log_dirty = False
        state_dirty = False
        for event in self.events.drain():
            if event.kind in ('finished', 'stopped', 'fatal'):
                self._terminal = event
            elif event.kind == 'log':
                self._logs.append(f"{datetime.now():%H:%M:%S}  {event.payload['text']}")
                log_dirty = True
            elif event.kind == 'progress':
                p = event.payload
                if p.get('run_saved', 0) > self._run_saved or p['processed'] > self.processed:
                    self._last_save = time.monotonic()
                self._run_saved = p.get('run_saved', self._run_saved)
                self._counts.update({key: p[key] for key in self._counts if key in p})
                state_dirty = True
            elif event.kind == 'pausing':
                self._pausing = True
                self._status = event.payload['reason']
                state_dirty = True
            elif event.kind == 'worker_stage':
                number, stage = event.payload['worker'], event.payload['stage']
                if stage == 'idle':
                    self._active_workers.pop(number, None)
                elif number in self._active_workers:
                    self._active_workers[number] = (self._active_workers[number][0], stage)
                state_dirty = True
            elif event.kind == 'current':
                row = f"Row {event.payload['position'] + 1} · NIC {event.payload['nic'] or '(blank)'}"
                if event.payload.get('copies', 1) > 1:
                    row += f" · {event.payload['copies']} rows"
                number = event.payload.get('worker')
                if number:
                    self._active_workers[number] = (f'Worker {number} · {row}', event.payload['stage'])
                    self._current = 'Saving progress…'
                else:
                    self._current = row
                if not self.stop_event.is_set() and not self._pausing:
                    self._status = ('Simulating fictional results — no website requests.' if self._mock else
                                    'Collecting results automatically.' if self._mode == 'Automatic' else
                                    'Opening the form; complete CAPTCHA in Chrome when prompted.')
                state_dirty = True
        self._tick()
        if log_dirty:
            self.logChanged.emit()
        if state_dirty:
            self.stateChanged.emit()

    @Slot()
    def _task_finished(self):
        task = self._task
        self._drain()
        event = task.result or getattr(self, '_terminal', None)
        self._terminal = None
        self._task = None
        task.deleteLater()
        if self._phase == 'collecting':
            self._run_started = None
            self._active_workers.clear()
            self._current = 'No student in progress'
        self._phase = 'idle'
        if event:
            self._handle(event)
        if self._closing:
            self._prepared = None; self._phase = 'idle'
            self._persist(); self.readyToClose.emit()
        self.stateChanged.emit()

    @Slot()
    def startCollection(self):
        if self.running or self._closing:
            return
        if not self._prepare_nonecap():
            return
        try:
            if not self._path.strip():
                raise ValueError('Choose an existing Excel file.')
            path = Path(self._path.strip()).resolve()
            try:
                timeout = int(self._timeout)
            except ValueError:
                raise ValueError('Enter a positive integer CAPTCHA timeout.')
            subject_ids = () if self.autoSubjects else tuple(s.id for s in self.source.items if s.id in self.source.selected)
            config = RunConfig(path, subject_ids,
                               tuple(f for f in FIELDS if f in self._fields), self._year.strip(), timeout,
                               Path(self._folder.strip()).resolve() if self._folder.strip() else path.parent,
                               auto_subjects=self.autoSubjects)
            validate_config(config)
        except (ValueError, OSError) as exc:
            self._outcome = 'Error'
            self._status = str(exc); self.stateChanged.emit(); return
        self._persist()

        def prepare():
            book = load_workbook(config.input_path)
            if self._mock:
                from .mock_data import verify_mock_workbook
                invalid = verify_mock_workbook(book)
            else:
                valid_positions = {i for i, _, error in validate_rows(book) if not error}
                invalid = len(book.frame) - len(valid_positions)
            try:
                store = CheckpointStore.open(book, config)
                try:
                    results = store.results()
                finally:
                    store.close()
                mismatch = False
            except CheckpointMismatch:
                results = []; mismatch = True
            retry_counts = dict.fromkeys(('Error', 'Review', 'Skipped'), 0)
            if not self._mock:
                for row in results:
                    if row.position in valid_positions and row.status in retry_counts:
                        retry_counts[row.status] += 1
            return WorkerEvent('prepared', dict(book=book, config=config, saved=len(results), results=results,
                                               mismatch=mismatch, invalid=invalid, retry_counts=retry_counts))
        self._launch('loading', 'Checking your student workbook…', prepare)

    def _handle(self, event):
        p = event.payload
        if event.kind == 'nonecap_balance':
            self._outcome = 'Ready'
            self._credit_update(p); self._status = 'Balance checked. No solve was requested.'
            return
        if event.kind == 'nonecap_error':
            self._outcome = 'Error'
            self._auto_status = p['message']; self._status = self._auto_status
            self.captchaChanged.emit()
            return
        if event.kind == 'prepared':
            if self._closing:
                return
            self._prepared = p
            if p['saved'] or p['mismatch']:
                self._phase = 'decision'; self._status = 'Choose how to handle saved progress.'
            else:
                self.decide('resume')
        elif event.kind in ('finished', 'stopped', 'fatal'):
            self._counts.update({k: v for k, v in p.items() if k in self._counts})
            if event.kind == 'finished':
                self._outcome = 'With errors' if self.failed else 'Needs review' if self.review else 'Finished'
            elif event.kind == 'stopped':
                self._outcome = 'Paused' if p.get('reason') else 'Stopped'
            else:
                self._outcome = 'Error'
            self._has_results = self.processed > 0
            self._current = 'No student in progress'
            self._stage = 'export' if self._has_results else 'configure'
            self._status = {'finished': 'Collection finished. Export your results.',
                            'stopped': 'Stopped. Resume or export partial results.',
                            'fatal': 'Collection interrupted. Saved progress is kept.'}[event.kind]
            if event.kind == 'finished' and not self._mock and (self.failed or self.review or self.skipped):
                self._status = 'Collection finished. Check Scrape Notes in Excel. Use Start collection to choose rows to retry.'
            if p.get('reason') == 'browser_closed':
                self._status = 'Chrome was closed. Saved progress is kept. Start collection to reopen Chrome and resume.'
            if p.get('error'):
                self._status += ' ' + p['error']
            if p.get('reason') == 'automatic_limit':
                self._status = 'Automatic collection paused at the session limit. Pending rows are kept. Adjust limits or select Manual before starting again.'
            elif p.get('reason') == 'service_connection':
                self._status = p['error'] + ' Unfinished students are pending. Resume when the connection is available.'
                self._auto_status = self._status; self.captchaChanged.emit()
            elif p.get('reason') == 'result_response':
                self._status = p['error'] + '. Student pending. Check the service and exam year before resuming. Resume can use more credits.'
                self._auto_status = self._status; self.captchaChanged.emit()
            elif p.get('reason') == 'automatic_timeout':
                self._status = 'NoneCAP solve timed out. Unfinished students remain pending. Check NoneCAP history before resuming; Resume can request a new paid solve.'
                self._auto_status = self._status; self.captchaChanged.emit()
            elif p.get('reason') == 'submission_timeout':
                self._status = 'The site did not return results after submission. Unfinished students remain pending. No automatic retry was made; Resume can request a new paid solve.'
                self._auto_status = self._status; self.captchaChanged.emit()
            elif p.get('reason') == 'billing_unconfirmed':
                self._status = 'Automatic collection paused because a final charge cannot be confirmed. Pending rows are kept. Check NoneCAP history or select Manual; raising limits will not clear this billing pause.'
                self._auto_status = self._status; self.captchaChanged.emit()
            self.log(self._status)
        elif event.kind == 'exported':
            self._outcome = 'Partial export' if p['pending'] else 'Exported'
            self._last_output = str(p['path']); self._stage = 'export'
            self._status = 'Partial Excel results saved. Pending students can be resumed.' if p['pending'] else 'Excel results saved.'
            self.log(f"Saved to {p['path']}")
        elif event.kind == 'operation_failed':
            self._outcome = 'Error'
            self._status = p['error']; self.log(self._status)

    @Slot(bool, bool, bool)
    def resumeWithRetries(self, errors, review, skipped):
        choices = {'Error': errors, 'Review': review, 'Skipped': skipped}
        selected = frozenset(status for status, enabled in choices.items()
                             if enabled and self.retryCounts.get(status))
        self.decide('resume', retry_statuses=selected)

    @Slot(str)
    def decide(self, choice, *, retry_statuses=frozenset()):
        if self._prepared is None or choice not in ('resume', 'restart', 'cancel'):
            return
        p = self._prepared
        if choice == 'resume' and p['mismatch']:
            return
        self._prepared = None
        if choice == 'cancel':
            self._phase = 'idle'; self._status = 'Saved progress kept.'; self.stateChanged.emit(); return
        self._book = p['book']; self._config = p['config']
        counts = collection_counts(len(self._book.frame), () if choice == 'restart' else p['results'])
        self._counts = counts; self._has_results = self.processed > 0
        # Previously saved rows count towards the class total, but selected
        # retries need their own progress even when the class was 100% saved.
        self._retry_total = (self.total - self.processed + sum(p['retry_counts'][key] for key in retry_statuses)
                             if retry_statuses else 0)
        self.stop_event.clear(); self.skip_event.clear()
        self._stage = 'collect'
        invalid_label = 'intentionally invalid mock rows' if self._mock else 'invalid NICs'
        self.log(f"Loaded {self.total} rows. {p['invalid']} {invalid_label} will be marked skipped.")
        self._run_saved_collection(restart=choice == 'restart', retry_statuses=retry_statuses)

    @Slot()
    def retryPendingManually(self):
        if self._closing or not self.canRetryPendingManually:
            return
        self.captchaMode = 'Manual'
        self._retry_total = 0
        self.stop_event.clear()
        self.skip_event.clear()
        self._stage = 'collect'
        self.log(f'Resuming pending students from {self._book.path.name} with manual verification.')
        self._run_saved_collection(restart=False)

    def _run_saved_collection(self, *, restart, retry_statuses=frozenset()):
        book, config = self._book, replace(self._config, retry_statuses=retry_statuses)

        def run():
            if restart and checkpoint_path().exists():
                path = checkpoint_path()
                path.rename(path.with_name(f'archived-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:8]}.sqlite3'))
            store = CheckpointStore.open(book, config)
            recording = (capture_failures(self.events.put) if self._mode == 'Automatic' and not self._mock
                         else nullcontext(self.events.put))
            with recording as emit:
                self._collector(config, book, store, emit, self.stop_event, self.skip_event)
        self._launch('collecting', 'Running the offline mock test…' if self._mock else
                     'Starting automatic collection…' if self._mode == 'Automatic' else 'Opening the results website…', run)

    @Slot()
    def stopCollection(self):
        if self._phase == 'collecting':
            self.stop_event.set()
            self._status = 'Stopping and keeping saved progress…'
            self.stateChanged.emit()

    @Slot()
    def skipCurrent(self):
        if self.collecting:
            if isinstance(self._collector, AutomaticCollector) and self._mode == 'Automatic':
                self._collector.worker_skips[int(self._skip_worker)-1].set()
            else:
                self.skip_event.set()

    @Slot()
    def exportResults(self):
        if not self.canExport or self._closing:
            return
        book, original = self._book, self._config
        config = replace(original, output_dir=Path(self._folder.strip()).resolve()) if self._folder.strip() else original

        def export():
            store = CheckpointStore.open_for_export(book, original)
            try:
                results = store.results(); pending = bool(store.pending_positions())
                output = export_results(book, config, results)
                return WorkerEvent('exported', dict(path=output, pending=pending))
            finally:
                store.close()
        self._launch('exporting', 'Writing your Excel results…', export)

    @Slot(result=bool)
    def requestClose(self):
        self._closing = True
        if self._task is not None:
            self.stop_event.set()
            self._status = 'Closing safely after the current operation finishes…'
            self.stateChanged.emit()
            return False
        self._prepared = None; self._phase = 'idle'
        self._persist()
        return True


    def _session_setting(name, notify):
        def get(self): return getattr(self, name)
        def set(self, value):
            if not self.running:
                if name == '_mode' and value not in ('Manual', 'Automatic'): return
                if name == '_worker_count' and value not in self.workerOptions: return
                setattr(self, name, value)
                if name == '_worker_count' and int(self._skip_worker)>int(value): self._skip_worker='1'
                if name == '_api_key':
                    # Drop the old client's reference too when clearing/changing a key.
                    if isinstance(self._collector,AutomaticCollector): self._collector.solver = None
                    self._balance = 'Balance not checked'
                if name == '_mode':
                    if value == 'Manual' and isinstance(self._collector,AutomaticCollector): self._collector.solver = None
                    self._auto_status = ('Manual mode: solve CAPTCHA in Chrome. No automatic requests.' if value == 'Manual' else
                        'Automatic mode is disabled for this window; collection will continue manually.' if getattr(self._collector, 'disabled', False) else
                        'Automatic mode selected. Start may spend NoneCAP credits.')
                self.captchaChanged.emit()
        return Property(str, get, set, notify=notify)

    captchaMode = _session_setting('_mode', captchaChanged)

    apiKey = _session_setting('_api_key', captchaChanged)

    creditLimit = _session_setting('_credit_limit', captchaChanged)

    maxAttempts = _session_setting('_max_attempts', captchaChanged)

    workerCount = _session_setting('_worker_count', captchaChanged)

    workerOptions = Property('QVariantList',lambda self:[str(n) for n in range(1,MAX_WORKERS+1)],constant=True)

    skipOptions = Property('QVariantList',lambda self:[str(n) for n in range(1,int(self._worker_count)+1)],notify=captchaChanged)

    performanceText = Property(str,lambda self:self._performance,notify=captchaChanged)

    @Property(str,notify=captchaChanged)
    def skipWorker(self): return self._skip_worker

    @skipWorker.setter
    def skipWorker(self,value):
        if value in self.skipOptions:
            self._skip_worker=value; self.captchaChanged.emit(); self.stateChanged.emit()

    balanceText = Property(str, lambda self: self._balance, notify=captchaChanged)

    autoStatus = Property(str, lambda self: self._auto_status, notify=captchaChanged)

    usageText = Property(str, lambda self: (
        f"This window: {self.budget.snapshot()['attempts']} / {self._max_attempts or '—'} attempts · "
        f"{self.budget.snapshot()['spent']} / {self._credit_limit or '—'} credits" +
        (' · charge unconfirmed' if self.budget.snapshot()['blocked'] else '')), notify=captchaChanged)

    @Slot(dict)
    def _credit_update(self, data):
        if data.get('performance'): self._performance=data['performance']
        if 'balance' in data:
            self._balance = f"Last checked: {data['balance']} credits · daily allowance left: {data['plan_remaining']}"
        if data.get('status'):
            self._auto_status = data['status']
            if self.collecting and not self._pausing:
                self._status = self._auto_status
                self.stateChanged.emit()
        self.captchaChanged.emit()

    @Slot()
    def checkBalance(self):
        if self.running or self._closing: return
        try:
            client = self.client_factory(self._api_key)
        except ServiceError as exc:
            self._outcome = 'Error'
            self._auto_status = str(exc); self._status=self._auto_status
            self.captchaChanged.emit(); self.stateChanged.emit(); return

        def check():
            try:
                return WorkerEvent('nonecap_balance', client.balance())
            except ServiceError as exc:
                return WorkerEvent('nonecap_error', {'message': str(exc)})
        self._launch('checking', 'Checking NoneCAP balance (no solve)…', check)

    def _prepare_nonecap(self):
        if self._mock or not isinstance(self._collector, AutomaticCollector): return True
        try:
            if self._mode == 'Automatic':
                try:
                    self.budget.configure(int(self._credit_limit), int(self._max_attempts))
                except ValueError:
                    raise ValueError('Enter whole numbers: credit threshold 1–100,000 and attempts 1–1,000.') from None
                client = self.client_factory(self._api_key)
                self.budget.check()
                if self._collector.disabled:
                    raise LimitReached('Automatic mode was disabled after an earlier failure in this window.')
                self._collector.solver = Solver(client, self.budget, self.creditUpdate.emit)
                self._collector.workers = int(self._worker_count)
                self._auto_status = f'Automatic mode selected: {self._worker_count} worker(s), with shared session limits. Start may spend NoneCAP credits.'
            else:
                self._collector.solver = None
                self._auto_status = 'Manual mode: solve CAPTCHA in Chrome. No automatic requests.'
        except ChargeUnconfirmed as exc:
            self._outcome = 'Paused'
            self._status=str(exc)+' No automatic request was made. Check NoneCAP history or select Manual; increasing limits will not clear this pause.'
            self._auto_status=self._status; self.log(self._status)
            self.stateChanged.emit(); self.captchaChanged.emit(); return False
        except LimitReached as exc:
            self._outcome = 'Paused'
            self._status=str(exc)+' No automatic request was made. Session counters are retained; adjust limits or select Manual.'
            self._auto_status=self._status; self.log(self._status)
            self.stateChanged.emit(); self.captchaChanged.emit(); return False
        except (ServiceError, ValueError) as exc:
            self._outcome = 'Error'
            self._status = str(exc); self.stateChanged.emit(); return False
        self.captchaChanged.emit()
        return True
