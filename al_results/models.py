from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterator


STATUS_COUNTS = {'Completed': 'completed', 'Review': 'review', 'Skipped': 'skipped', 'Error': 'failed'}


def collection_counts(total, results=()):
    counts = dict.fromkeys(STATUS_COUNTS.values(), 0)
    counts.update(total=total, processed=0)
    for row in results:
        counts['processed'] += 1
        counts[STATUS_COUNTS[row.status]] += 1
    return counts


@dataclass(frozen=True)
class RunConfig:
    input_path: Path
    subject_ids: tuple[str, ...]
    fields: tuple[str, ...]
    exam_year: str
    captcha_timeout: int
    output_dir: Path
    auto_subjects: bool = False
    # An explicit, one-run choice. It never changes the checkpoint identity.
    retry_statuses: frozenset[str] = frozenset()


@dataclass(frozen=True)
class InputWorkbook:
    path: Path
    content_hash: str
    sheet_name: str
    headers: tuple[object, ...]
    rows: tuple[tuple[object, ...], ...]

    def column(self, name: str) -> Iterator[object]:
        """Read one named column without losing duplicate or blank headers."""
        index = self.headers.index(name)
        return (row[index] for row in self.rows)


@dataclass(frozen=True)
class RowResult:
    position: int
    status: str
    values: dict[str, str | None]
    note: str = ''


@dataclass(frozen=True)
class WorkerEvent:
    kind: str
    payload: dict
