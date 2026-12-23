import unittest
from al_results.events import EventBuffer
from al_results.models import WorkerEvent


class UIEventTests(unittest.TestCase):
    def test_simultaneous_workers_retain_their_own_latest_row_and_stage(self):
        buffer = EventBuffer()
        for number in (1, 2):
            buffer.put(WorkerEvent('current', {'worker': number, 'position': number}))
            buffer.put(WorkerEvent('worker_stage', {'worker': number, 'stage': 'results'}))
        buffer.put(WorkerEvent('current', {'worker': 1, 'position': 3}))
        events = buffer.drain()
        self.assertEqual({e.payload['worker']: e.payload['position'] for e in events
                          if e.kind == 'current'}, {1: 3, 2: 2})
        self.assertEqual([e.payload['worker'] for e in events if e.kind == 'worker_stage'], [2])

    def test_bounded_snapshots_and_reliable_terminal_events(self):
        buffer = EventBuffer()
        for i in range(2000):
            buffer.put(WorkerEvent('progress', {'processed': i}))
            buffer.put(WorkerEvent('log', {'text': str(i)}))
        buffer.put(WorkerEvent('fatal', {'error': 'Example'}))
        events = buffer.drain()
        self.assertEqual(len(events), 502)
        self.assertEqual(events[0].payload['processed'], 1999)
        self.assertEqual(events[-1].kind, 'fatal')
        self.assertEqual(buffer.drain(), [])
