# A/L Results Collector 5.0

Collect A/L results for a class and export them to Excel on Windows. Use only student records you have permission to access.

**[Download the Windows x64 installer](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.0/ALResultsCollector-Setup-5.0.exe)** · [Portable ZIP](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.0/ALResultsCollector-5.0-portable.zip) · [Blank Excel template](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.0/Template.xlsx) · [Release notes](docs/releases/5.0.md)

- **Fast Automatic mode:** results come straight from the results service, with no browser.
- **Manual mode:** no paid account needed. You solve each CAPTCHA in Chrome.
- **Live progress:** see active workers, saved rows and results that need review. Stop and resume with the same workbook.
- **One lookup per distinct NIC:** repeated rows keep their original positions and input values.
- **Your file is never changed:** results go into a new `.xlsx` file.

## How it works

```mermaid
flowchart LR
    A[Excel file with a NIC column] --> B[Choose subjects and fields]
    B --> C{CAPTCHA mode}
    C -->|Automatic| D[NoneCAP solves it,<br>app asks the results service]
    C -->|Manual| E[You solve it in Chrome]
    D --> F[Progress saved on your PC]
    E --> F
    F --> G[Export to a new Excel file]
```

## Quick start

### Install or run the portable app

Run the installer and open **A-L Results Collector** from the Start menu. For portable use, extract the entire ZIP and open `ALResultsCollector.exe`. Keep the `_internal` folder beside it. Both packages include `Template.xlsx`. Save a working copy in your own folder before adding student data.

Both modes need internet access for live results. Only Manual mode needs Chrome. Neither download requires a separate Python installation. The binaries are unsigned. [SHA-256 checksums](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.0/SHA256SUMS-5.0.txt) are available for verification.

**Upgrading from 0.4.x?** Export unfinished work first. Close the old application before upgrading. Changes to subject data or saved settings can prevent an older session from resuming.

## Collect a class in 5 steps

1. **Choose your workbook** (`.xlsx` or `.xls`). The first sheet needs one column named `NIC`. Store NICs as text so leading zeros are kept. Other columns are kept in the export.
2. **Choose subjects.** Pick them yourself, or tick **Automatically pick each student's 3 main subjects**. You can also add Candidate Name, Index Number, District Rank, Island Rank, Z-Score and Subject Stream.
3. **Set the four-digit exam year.** Automatic mode requests that year and checks the returned year. The results service may only offer some years.
4. **Choose Automatic or Manual**, then press Start.
5. **Export to Excel**, then **Open folder**.

## Automatic or Manual?

| | Automatic | Manual |
|---|---|---|
| CAPTCHA | Solved by NoneCAP | You solve it |
| Chrome | Not needed | Needed |
| Cost | NoneCAP credits | Free |
| Students at once | 1 to 5 workers | 1 |

In one 30-row test with 5 workers (25 real lookups), Automatic mode finished in under 2 minutes, about 16 rows per minute. Your speed will depend on NoneCAP, the results service and your connection.

### What happens to each student in Automatic mode

```mermaid
sequenceDiagram
    participant App
    participant NoneCAP
    participant Results as Results service
    App->>NoneCAP: Solve this CAPTCHA
    NoneCAP-->>App: Token
    App->>Results: NIC + exam year + token
    Results-->>App: Results
    App->>App: Save the row
```

## Credits and spending limits

In test runs, one lookup cost **11 to 12 credits**. So 25 students cost about 275 to 300 credits. Prices can change, so check [NoneCAP pricing](https://nonecap.com/pricing/) before a large run. A student with no result can still cost credits.

| Setting | What it does |
|---|---|
| Parallel workers | How many students are looked up at once (1 to 5) |
| Solve attempts | The most solve requests this app window will make |
| Pause at (credits) | Stops new solves after this much spending. Solves already running can go over it |

Use the number of distinct valid NICs to estimate the cost. Both modes group repeated NICs before collection, including differences in spaces, hyphens and letter case. Each input row stays in its original position with its own input values. **Skip** applies to all rows sharing the current lookup. During Resume, a matching completed result can fill pending duplicates without another request.

Your API key stays in memory only. It is not saved to disk.

## Row results and pauses

```mermaid
flowchart TD
    A[Student] --> B{NIC format OK?}
    B -->|No| S[Skipped]
    B -->|Yes| C{Lookup}
    C -->|Three verified main results| D[Completed]
    C -->|Partial or ambiguous card| R[Review]
    C -->|Manual timeout or unreadable card| E[Error]
    C -->|Rejected lookup number, confirmed no result or user skip| S
    C -->|Service problem or limit reached| P[Paused: student stays pending]
    P -->|You press Resume| C
```

Check **Scrape Status** and **Scrape Notes** before using the export.

| Status | Meaning |
|---|---|
| Completed | The card matched the NIC and year and had three main results. A subject the student did not take can still be blank. Missing selected subjects and fields are listed in the notes. |
| Review | Check the card before using its grades. Possible causes include a missing NIC, incomplete subjects or conflicting grades. The app omits conflicting grades and keeps readable ones. |
| Error | The app could not read a usable card, the manual request timed out, the site asked to try again or the manual card was for another NIC or year. |
| Skipped | Invalid input, a rejected lookup number, a confirmed no-result reply or a user skip. |
| Pending | No outcome has been saved yet. |

Automatic mode skips a student when the service returns HTTP 404 with the full message asking you to check an invalid NIC or index number. This rejection can omit the year. The app records the reason in **Scrape Notes** and continues with the other students. Select **Skipped** on Resume only if you want to retry skipped students with valid NIC formats.

An unexplained 404, a server failure or a conflicting NIC or exam year still pauses collection. Result cards and general no-result replies still require a matching year. A result card without a NIC can be exported for review. When a returned NIC differs from the requested one, the app discards the grades.

### If collection pauses

| Cause | What to do |
|---|---|
| Spending or attempt limit | Raise the limit, then Resume |
| NoneCAP or results service did not respond | Check your internet, wait a little, then Resume |
| Charge could not be confirmed | Check your NoneCAP history before using Automatic again |
| Results service rejected the request | Check the exam year and the log message |

Resuming can use more credits.

## Saved progress

Restart with the same workbook and selections to continue where you left off. **Start fresh** archives the old progress and does not delete it. **Stop & save** keeps progress in the app. Only **Export to Excel** creates a spreadsheet.

For retries, click **Start collection** again. In **Resume collection**, optionally select **Errors**, **Needs review** or **Skipped** before clicking **Resume**. The default is pending rows only. Retries include valid NICs only and may use credits in Automatic mode. Completed rows stay saved. Old exports and previously completed rows are not rechecked automatically.

Exports contain the first sheet's values plus the requested results and status columns. NICs and index numbers are text. Numeric ranks and Z-scores are numbers, with four decimal places displayed for Z-scores. Placeholders stay as text. Other sheets, formatting, formulas and macros are omitted. If an .xlsx NIC formula has no saved value, recalculate and save the workbook in Excel or paste NICs as values.

Windows stores progress and settings here.

```text
%LOCALAPPDATA%\ALResultsCollectorQt\ALResultsCollector\
```

## Troubleshooting

Automatic mode writes `failure-*.jsonl` reports in the `diagnostics` folder inside the path above. The activity log shows the file path. Reports cover NoneCAP errors, unanswered requests and unexpected results API errors. Invalid NICs and confirmed no-result replies appear as **Skipped** in the activity log and Excel, with the reason in **Scrape Notes**. These skips do not generate failure reports.

For a results API error, find the **worker, row and HTTP status** together in the activity log. The app shows the service's message separately from its own decision, such as `unavailable`. An HTTP 404 alone does not confirm that the student has no result. If the body is empty, unreadable or contains no recognized message field, the log says so. Capturing the reply makes no additional requests.

The report stores the response type and up to three short messages under `api_messages`, labeled by their source field. The log and report retain common error wording and replace unrecognized words or identifiers with `[redacted]`. This can hide unfamiliar wording. The app excludes full response bodies, student records, request URLs and credentials from these reports.

## Privacy

- NICs are sent only to the official results service.
- NoneCAP receives the results page address and the CAPTCHA site key, not student data.
- There is no app server and no analytics.
- Workbooks and saved progress contain student data. Keep them private and never commit them to Git.

The results service address used by Automatic mode is not a documented public API, so it may change without notice.

## Try it without real data

Run `ALResultsCollector.exe --mock` from the application folder, or double-click `qt_app\run_mock_test.cmd` in the source tree. This creates 1,500 fictional students with a separate progress file and no website requests. Some errors and skips are intentional.

## For developers

### Run from source

From the project root on Windows with Python 3.15, run the following commands in PowerShell.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\run.cmd
```

### Test and package

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
powershell -ExecutionPolicy Bypass -File packaging/build.ps1
```

`build.ps1` uses PyInstaller and Inno Setup to generate the app folder, portable ZIP and installer under `dist`. Pass `-Iscc` with the compiler path if needed. Use `-SkipInstaller` to build without Inno Setup.

| Folder | Contents |
|---|---|
| `al_results/` | Lookup, parsing, Excel and saved-progress code |
| `al_results/nonecap/direct.py` | Automatic mode |
| `qt_app/` | User interface |
| `tests/` | Tests, using made-up data |
| `packaging/` | Build scripts |

The subject list is in `al_results/data/subjects.json`.

## License

The project's own code is under the [MIT License](LICENSE). Third-party components keep their own licences, including Qt/PySide6. See [third-party notices](packaging/THIRD_PARTY_NOTICES.md).
