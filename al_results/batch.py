"""Plan one lookup per NIC and save its outcome at each original row position."""
from dataclasses import dataclass, replace

from .excel_io import validate_rows
from .models import RowResult, STATUS_COUNTS, collection_counts


@dataclass
class Lookup:
    positions: list[int]
    nic: str
    local: RowResult | None

    @property
    def position(self):
        return self.positions[0]


class CollectionPlan:
    """Only the coordinator reads or writes the checkpoint, including on retry."""

    def __init__(self, workbook, store, retry_statuses):
        self.store = store
        saved = {row.position: row for row in store.results()}
        self.counts = collection_counts(len(workbook.frame), saved.values())
        self.jobs = []
        self.previous = {}
        rows = validate_rows(workbook)
        completed = {}
        for position, nic, error in rows:
            row = saved.get(position)
            if not error and row and row.status == 'Completed':
                prior = completed.setdefault(nic, row)
                if prior is not None and prior.values != row.values:
                    # Older checkpoints could contain independent, disagreeing lookups.
                    completed[nic] = None

        by_nic = {}
        for position, nic, error in rows:
            row = saved.get(position)
            if row:
                if error or row.status == 'Completed' or row.status not in retry_statuses:
                    continue
                self.previous[position] = row
            if error:
                self.jobs.append(Lookup([position], nic, RowResult(position, 'Skipped', {}, error)))
            elif nic in by_nic:
                by_nic[nic].positions.append(position)
            else:
                cached = completed.get(nic)
                job = Lookup([position], nic, replace(cached, position=position) if cached else None)
                by_nic[nic] = job
                self.jobs.append(job)

    def save(self, job, result):
        for position in job.positions:
            prior = self.previous.get(position)
            row = replace(result, position=position)
            if prior and prior.status == 'Review' and result.status in ('Error', 'Skipped'):
                # Retrying an incomplete card must not erase its readable grades.
                row = replace(prior, note=prior.note + ' Retry did not return a new card.')
            self.store.save(row)
            if prior:
                self.counts[STATUS_COUNTS[prior.status]] -= 1
            else:
                self.counts['processed'] += 1
            self.counts[STATUS_COUNTS[row.status]] += 1
