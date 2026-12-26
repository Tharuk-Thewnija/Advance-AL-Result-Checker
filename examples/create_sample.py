"""Create a safe demonstration workbook; replace sample NICs before collection."""
from pathlib import Path
from openpyxl import Workbook

if __name__ == '__main__':
    path = Path('sample_students.xlsx')
    if path.exists():
        raise SystemExit('sample_students.xlsx already exists; choose another directory.')
    workbook = Workbook()
    workbook.active.append(['Student', 'NIC'])
    for number in (1, 2):
        workbook.active.append([f'Example student {number}', f'REPLACE_WITH_NIC_{number}'])
    workbook.save(path)
    workbook.close()
    print(f'Created {path.resolve()}. Sample IDs are intentionally invalid; replace them with your student NICs.')
