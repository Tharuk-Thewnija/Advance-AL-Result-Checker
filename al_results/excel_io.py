"""Value-only Excel import and atomic, non-overwriting exports."""
import hashlib
from io import BytesIO
import os
from pathlib import Path
import re
import tempfile
from datetime import datetime
from uuid import uuid4
import pandas as pd
from openpyxl import Workbook, load_workbook as read_xlsx

from .models import InputWorkbook, RunConfig, RowResult
from .parsing import normalize_nic, is_valid_nic
from .subjects import AUTO_SUBJECT_COLUMNS, load_subjects


def _used_rows(source):
    """Keep internal gaps, without materializing trailing formatting-only rows."""
    rows = []
    for position, row in enumerate(source):
        width = len(row)
        while width and row[width - 1] in (None, ''):
            width -= 1
        if width:
            rows.extend([()] * (position - len(rows)))
            rows.append(tuple(row[:width]))
    return rows


def _check_nic_formulas(data, rows, column):
    # data_only hides even trailing formula rows when the producer hasn't
    # saved their calculated values. Never evaluate input formulas here.
    book = read_xlsx(BytesIO(data), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for index, row in enumerate(sheet.iter_rows()):
            if index == 0 or column >= len(row) or row[column].data_type != 'f':
                continue
            if index >= len(rows) or column >= len(rows[index]) or rows[index][column] in (None, ''):
                raise ValueError(f'NIC formula in Excel row {index + 1} has no saved value. '
                                 'Recalculate and save the workbook in Excel or paste NICs as values.')
    finally:
        book.close()


def load_workbook(path: Path) -> InputWorkbook:
    path = Path(path).resolve()
    if path.suffix.lower() not in ('.xlsx', '.xls'):
        raise ValueError('Choose an .xlsx or .xls file.')
    data = path.read_bytes()
    if path.suffix.lower() == '.xlsx':
        book = read_xlsx(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            worksheet = book.worksheets[0]
            sheet = worksheet.title
            # Read the actual row widths. The declared range can include a
            # single formatted cell thousands of rows beyond the data.
            worksheet.reset_dimensions()
            rows = _used_rows(worksheet.iter_rows(values_only=True))
        finally:
            book.close()
    else:
        import xlrd
        book = xlrd.open_workbook(file_contents=data, on_demand=True)
        try:
            worksheet = book.sheet_by_index(0)
            sheet = worksheet.name

            def value(cell):
                if cell.ctype == xlrd.XL_CELL_DATE:
                    return xlrd.xldate_as_datetime(cell.value, book.datemode)
                if cell.ctype == xlrd.XL_CELL_ERROR:
                    return xlrd.error_text_from_code[cell.value]
                if cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    return bool(cell.value)
                return cell.value

            rows = _used_rows(tuple(value(cell) for cell in worksheet.row(i)) for i in range(worksheet.nrows))
        finally:
            book.release_resources()
    # Native readers retain Excel errors and duplicate/blank header labels.
    # Ignore trailing rows/columns containing only formatting, not values.
    if not rows:
        raise ValueError('The first worksheet contains no students.')
    width = max(map(len, rows))
    headers = rows[0] + (None,) * (width - len(rows[0]))
    if headers.count('NIC') != 1:
        raise ValueError("The first worksheet must contain exactly one column named 'NIC'.")
    if path.suffix.lower() == '.xlsx':
        _check_nic_formulas(data, rows, headers.index('NIC'))
    data_rows = (row + (None,) * (width - len(row)) for row in rows[1:])
    frame = pd.DataFrame(data_rows, columns=pd.Index(headers, dtype=object), dtype=object)
    if frame.empty:
        raise ValueError('The first worksheet contains no students.')
    return InputWorkbook(path, hashlib.sha256(data).hexdigest(), sheet, frame)


def validate_rows(workbook: InputWorkbook) -> list[tuple[int, str, str | None]]:
    rows = []
    for position, value in enumerate(workbook.frame['NIC']):
        nic = normalize_nic(value)
        rows.append((position, nic, None if is_valid_nic(nic) else 'Invalid NIC format'))
    return rows


def output_columns(workbook: InputWorkbook, config: RunConfig) -> dict[str, str]:
    if config.auto_subjects:
        desired = {name: name for pair in AUTO_SUBJECT_COLUMNS for name in pair}
    else:
        subjects = {s.id: s for s in load_subjects()}
        desired = {f'subject:{sid}': f'{subjects[sid].name} Result' for sid in config.subject_ids}
    desired.update({field: field for field in config.fields})
    desired.update({'status': 'Scrape Status', 'note': 'Scrape Notes'})
    used = set(workbook.frame.columns)
    result = {}
    for key, name in desired.items():
        candidate = name if name not in used else 'Results ' + name
        base = candidate
        suffix = 2
        while candidate in used:
            candidate = f'{base} ({suffix})'
            suffix += 1
        used.add(candidate)
        result[key] = candidate
    return result


def publish_export(temporary: Path, destination: Path) -> None:
    if os.name == 'nt':
        # Windows rename is atomic and refuses an existing destination. Unlike
        # hard links, it also works on removable FAT/exFAT output drives.
        os.rename(temporary, destination)
    else:
        os.link(temporary, destination)


def export_results(workbook: InputWorkbook, config: RunConfig, results: list[RowResult]) -> Path:
    config.output_dir.mkdir(parents=True, exist_ok=True)
    columns = output_columns(workbook, config)
    by_position = {result.position: result for result in results}
    # Streaming workbook avoids building another full DataFrame for export.
    excel = Workbook(write_only=True)
    sheet = excel.create_sheet('Results')
    from openpyxl.cell import WriteOnlyCell

    keys = [None] * len(workbook.frame.columns) + list(columns)
    keys[workbook.frame.columns.get_loc('NIC')] = 'NIC'

    def append(values, *, header=False):
        cells = []
        for key, value in zip(keys, values, strict=True):
            number_format = None
            if pd.isna(value):
                value = None
            elif not header and key in ('NIC', 'Index Number'):
                value = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
                number_format = '@'
            elif not header and key in ('District Rank', 'Island Rank', 'Z-Score'):
                raw = str(value).strip()
                if key == 'Z-Score' and re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)', raw):
                    value = float(raw)
                    number_format = '0.0000'
                elif key != 'Z-Score' and re.fullmatch(r'(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)', raw):
                    value = int(raw.replace(',', ''))
                    number_format = '0'
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = 's'  # Preserve literal strings, including those starting '='.
            if number_format:
                cell.number_format = number_format
            cells.append(cell)
        sheet.append(cells)

    append([*workbook.frame.columns, *columns.values()], header=True)
    for position, values in enumerate(workbook.frame.itertuples(index=False, name=None)):
        result = by_position.get(position)
        extras = dict(result.values) if result else {}
        extras['status'] = result.status if result else 'Pending'
        extras['note'] = result.note if result else ''
        append([*values, *(extras.get(key) for key in columns)])
    fd, temporary = tempfile.mkstemp(prefix='.al-export-', suffix='.xlsx', dir=config.output_dir)
    os.close(fd)
    temporary = Path(temporary)
    destination = config.output_dir / f'results_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}.xlsx'
    try:
        excel.save(temporary)
        publish_export(temporary, destination)
        return destination
    finally:
        excel.close()
        temporary.unlink(missing_ok=True)
