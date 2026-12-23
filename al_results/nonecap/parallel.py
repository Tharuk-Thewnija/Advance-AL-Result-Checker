"""Each worker owns its session. Only the coordinator writes to SQLite."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue, Empty
import time

from selenium.common.exceptions import TimeoutException, WebDriverException

from al_results.batch import CollectionPlan
from al_results.models import RowResult, WorkerEvent, collection_counts
from al_results.parsing import parse_card_result

MAX_WORKERS = 5


def collect_parallel(config, workbook, store, emit, stop, skips, session_factory, core,
                     pause, pause_reason, workers=2, *, pause_kind=None):
    started = time.perf_counter()
    terminal, reason, error = 'finished', '', ''
    counts = collection_counts(len(workbook.frame))
    jobs, outputs = Queue(), Queue()
    row_seconds = []
    saved_rows = 0
    saving_failed = False

    def worker(number):
        session = None
        try:
            while not stop.is_set() and not pause.is_set():
                try: job = jobs.get_nowait()
                except Empty: break
                position, nic = job.position, job.nic
                skips[number-1].clear()
                emit(WorkerEvent('current', {'position': position, 'nic': nic, 'worker': number,
                                             'copies': len(job.positions), 'stage': 'saving' if job.local else 'checking'}))
                emit(WorkerEvent('log', {'text':f'Worker {number}: opening row {position + 1}.'}))
                row_started = time.perf_counter()
                if job.local:
                    result = job.local
                else:
                    if session is None: session = session_factory(number)
                    try:
                        text = session.fetch(nic,config,stop,skips[number-1],lambda: emit(WorkerEvent('log',{
                            'text':f'Worker {number}, row {position+1}: MANUAL ACTION REQUIRED — complete CAPTCHA and submit in this Chrome window.'})))
                        result = parse_card_result(position, text, config, expected_nic=nic)
                    except core.SkipCurrentRow as exc:
                        note = str(exc) if isinstance(exc, core.SiteNoResults) else f'Skipped on worker {number}'
                        result = RowResult(position,'Skipped',{},note)
                    except core.StopRequested:
                        if not pause.is_set(): stop.set()
                        break
                    except TimeoutException:
                        if stop.is_set(): break
                        result = RowResult(position,'Error',{},'Timed out waiting for submitted results')
                outputs.put(('row',(job,result,number,time.perf_counter()-row_started)))
        except core.StopRequested:
            if not pause.is_set(): stop.set()
        except Exception as exc:
            stop.set()
            outputs.put(('error',exc))
        finally:
            emit(WorkerEvent('worker_stage', {'worker': number, 'stage': 'idle'}))
            if session is not None:
                try: session.close()
                except Exception: pass
            outputs.put(('done',number))

    try:
        if type(workers) is not int or not 1 <= workers <= MAX_WORKERS or len(skips)<workers:
            raise ValueError(f'Choose between 1 and {MAX_WORKERS} workers with a skip control for each.')
        plan = CollectionPlan(workbook, store, config.retry_statuses)
        counts = plan.counts
        for job in plan.jobs:
            jobs.put(job)
        actual = min(workers,jobs.qsize())
        with ThreadPoolExecutor(max_workers=max(1,actual),thread_name_prefix='NoneCAP-browser') as pool:
            futures = [pool.submit(worker,number) for number in range(1,actual+1)]
            done = 0
            while done < actual:
                kind, payload = outputs.get()
                if kind == 'done': done += 1
                elif kind == 'error':
                    if terminal != 'fatal':
                        if isinstance(payload,WebDriverException) and core.browser_closed_error(payload):
                            terminal,reason = 'stopped','browser_closed'
                        else:
                            terminal,reason,error = 'fatal','',getattr(payload,'msg',None) or str(payload)
                elif kind == 'row' and not saving_failed:
                    job,result,number,elapsed = payload
                    try:
                        plan.save(job, result)
                    except Exception as exc:
                        saving_failed = True; stop.set()
                        terminal,reason,error = 'fatal','',str(exc)
                        continue
                    saved_rows += len(job.positions)
                    row_seconds.append(elapsed)
                    emit(WorkerEvent('progress', dict(counts, run_saved=saved_rows)))
                    detail = f' — {result.note}' if result.note else ''
                    emit(WorkerEvent('log',{'text':f'Worker {number}, row {result.position+1}: {result.status} ({elapsed:.1f}s){detail}'}))
            for future in futures: future.result()
        if terminal != 'fatal' and not reason:
            if pause.is_set(): terminal,reason,error = 'stopped',pause_kind() if pause_kind else 'automatic_limit',pause_reason()
            elif stop.is_set(): terminal = 'stopped'
    except Exception as exc:
        stop.set(); terminal,reason,error = 'fatal','',str(exc)
    finally:
        store.close()
    elapsed = time.perf_counter()-started
    metrics = dict(workers=workers,rows=saved_rows,elapsed_seconds=elapsed,
                   mean_row_seconds=sum(row_seconds)/saved_rows if saved_rows else 0,
                   rows_per_minute=saved_rows*60/elapsed if elapsed else 0)
    emit(WorkerEvent('log',{'text':f"Batch: {workers} workers, {saved_rows} rows saved in {elapsed:.1f}s ({metrics['rows_per_minute']:.1f} rows/min)."}))
    emit(WorkerEvent(terminal,{**counts,'reason':reason,'error':error}))
    return metrics
