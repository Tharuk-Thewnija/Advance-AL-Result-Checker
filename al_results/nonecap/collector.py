"""Manual mode uses Chrome. Automatic mode calls the results API directly."""
import threading

from al_results import collector as production
from al_results.models import WorkerEvent
from .budget import ChargeUnconfirmed
from .solver import Solver
from .direct import DirectSession
from .parallel import collect_parallel, MAX_WORKERS


class AutomaticCollector:
    def __init__(self, notify):
        self.notify = notify
        self.solver = None
        self.disabled = False
        self.workers = 1
        self.worker_skips = [threading.Event() for _ in range(MAX_WORKERS)]
        self.pause = threading.Event()
        self.pause_reason = ''
        self.pause_kind = 'automatic_limit'
        self.pause_lock = threading.Lock()

    def pause_at_limit(self, reason, emit):
        kind = 'billing_unconfirmed' if isinstance(reason,ChargeUnconfirmed) else 'automatic_limit'
        self.pause_collection(str(reason),kind,emit)

    def pause_collection(self, reason, kind, emit):
        with self.pause_lock:
            priority = {'automatic_limit':1,'automatic_timeout':2,'submission_timeout':2,
                        'service_connection':2,'result_response':2,'billing_unconfirmed':3}
            if not self.pause.is_set() or priority[kind]>priority.get(self.pause_kind,0):
                self.pause_reason = reason
                self.pause_kind = kind
                self.pause.set()
                emit(WorkerEvent('pausing', {'reason': self.pause_reason}))
                emit(WorkerEvent('log',{'text':reason+' Automatic collection paused. Pending rows are kept; no manual timeout is started.'}))

    def __call__(self, config, workbook, store, emit, stop, skip):
        if self.solver is None:
            return production.collect(config, workbook, store, emit, stop, skip)
        if type(self.workers) is not int or not 1 <= self.workers <= MAX_WORKERS:
            store.close()
            raise ValueError(f'Choose between 1 and {MAX_WORKERS} workers.')
        self.pause.clear(); self.pause_reason = ''; self.pause_kind = 'automatic_limit'
        for event in self.worker_skips: event.clear()

        def factory(number):
            def notify(data):
                if 'stage' in data:
                    emit(WorkerEvent('worker_stage', {'worker': number, 'stage': data['stage']}))
                if data.get('status'): data = dict(data, status=f"Worker {number}: {data['status']}")
                self.notify(data)
            solver = Solver(self.solver.client, self.solver.budget, notify)
            return DirectSession(self, production, solver, emit, f'Worker {number}')

        metrics = collect_parallel(config, workbook, store, emit, stop, self.worker_skips, factory, production,
                                   self.pause, lambda: self.pause_reason, self.workers,
                                   pause_kind=lambda: self.pause_kind)
        self.notify({'performance': f"{metrics['workers']} worker(s) · {metrics['rows']} rows · "
                                    f"{metrics['elapsed_seconds']:.1f}s · {metrics['rows_per_minute']:.1f} rows/min"})
        return metrics
