# A/L Results Collector 5.1

Collect A/L results for a class and export them to Excel on Windows. Use only student records you have permission to access.

**[Download the Windows x64 installer](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.1/ALResultsCollector-Setup-5.1.exe)** · [Portable ZIP](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.1/ALResultsCollector-5.1-portable.zip) · [Blank Excel template](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.1/Template.xlsx) · [Release notes](docs/releases/5.1.md)

**New in 5.1** — Start a fresh batch without reopening the app. Attempt and credit counters reset for the new batch. Excel now distinguishes blank NICs from typing errors, and the activity log explains which service paused collection and why.

- **Automatic mode** reads results directly from the service without opening a browser.
- **Manual mode** lets you solve each CAPTCHA in Chrome without a paid account.
- **Live progress** shows active workers, saved rows and results that need review. Stop and resume with the same workbook.
- **Repeated NICs** share one lookup. Each row keeps its original position and input values.
- **Excel export** creates a new `.xlsx` file and leaves the original workbook unchanged.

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

Both modes need internet access for live results. Only Manual mode needs Chrome. Neither download requires a separate Python installation. The binaries are unsigned. [SHA-256 checksums](https://github.com/Tharuk-Thewnija/Advance-AL-Result-Checker/releases/download/v5.1/SHA256SUMS-5.1.txt) are available for verification.

**Upgrading?** Export unfinished work first and close the old application. If you use the portable version, extract the new ZIP into a separate folder. Changes to subject data or saved settings can prevent older sessions from resuming.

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
    Results-->>App: JSON response
    App->>App: Check the NIC and year, then read fields and grades
    App->>App: Save the outcome or pause with the row pending
```

## Credits and spending limits

In test runs, one lookup cost **11 to 12 credits**. So 25 students cost about 275 to 300 credits. Prices can change, so check [NoneCAP pricing](https://nonecap.com/pricing/) before a large run. A student with no result can still cost credits.

| Setting | What it does |
|---|---|
| Parallel workers | How many students are looked up at once (1 to 5) |
| Solve attempts | Maximum number of solve requests per batch, including free and failed requests |
| Pause at (credits) | Stops new solves when the batch reaches this amount. Solves already running can go over it |

All workers share the same batch limits. To run another batch in the same window, select the workbook, press **Start collection** and choose **Start fresh** when prompted. The app archives the previous progress, resets both counters and keeps your chosen limits. Your NoneCAP account balance is unchanged by the reset.

**Resume** and retries keep the batch's usage in the same window. The counters are held in memory, so closing the app clears them. An unconfirmed charge pauses automatic collection for the whole window, even if you raise the limits.

Use the number of distinct valid NICs to estimate the cost. Both modes group repeated NICs before collection, including differences in spaces, hyphens and letter case. Each input row stays in its original position with its own input values. **Skip** applies to all rows sharing the current lookup. During Resume, a matching completed result can fill pending duplicates without another request.

Your API key stays in memory only. It is not saved to disk.

## Row results and pauses

Empty or whitespace-only NIC cells are skipped with the note **Blank NIC**. Other invalid entries are skipped with **Invalid NIC format**. Neither uses a lookup or spends credits.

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

Automatic mode records **Results service reported Invalid Index/NIC Number (HTTP 404)** in **Scrape Notes** and continues when the service explicitly rejects the lookup number. The reply must include the full rejection message in `errMsge` or `errorMsg` and contain no candidate record or conflicting error. The service can omit the year for this rejection. Check the NIC and selected exam year before retrying. Select **Skipped** on Resume only if you want to retry skipped students with valid NIC formats.

A partial rejection, conflicting information or an unexplained 404 pauses collection and leaves the student pending. A general “No records found” reply still requires a matching year. Result cards also require a matching year. A result card without a NIC can be exported for review. When a returned NIC differs from the requested one, the app discards the grades.

### If collection pauses

| Cause | What to do |
|---|---|
| Spending or attempt limit | Raise the limit, then Resume |
| DNS, secure connection, reset, refusal or timeout | Look at the affected service and operation. Check the connection before resuming. |
| Rate limit or server error | Wait before resuming. HTTP 429 indicates a rate limit. |
| NoneCAP account or solve failure | Check the API key, available credits or solve history as indicated. |
| Charge could not be confirmed | Automatic mode is blocked for this session. Check NoneCAP history or use Manual mode. Raising limits cannot clear this block. |
| Results service rejected verification | Check the activity log. Verification can fail even after a paid solve. |
| Returned NIC or year differs | Check the input and selected year. The app discards the mismatched grades. |
| Ambiguous reply, missing year, HTML or malformed JSON | Check the service before resuming. The student stays pending. |

Resuming can use more credits. A timeout while checking an existing solve can trigger one repeat status check on that same job. A failed results lookup does not start another paid solve automatically.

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

Look for the **worker, row, operation and cause** in the activity log. HTTP status, elapsed time and confirmed charges appear when available. The app shows the service's message separately from its own interpretation. An HTTP 404 alone does not confirm that the student has no result. Capturing the reply makes no additional requests.

In a diagnostic file, `source` identifies the service and `code` gives the specific cause, such as `connection_reset`, `year_mismatch` or `rate_limited`. The older `outcome` field remains available. Read the final `batch_end` action to see whether collection finished, paused or was blocked. A recovered status check can appear in a successful batch. A missing `credits_charged` value does not mean that a solve was free.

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

The app reads `.xlsx` files with openpyxl and `.xls` files with xlrd. It stores headers and rows as tuples so blank and duplicate labels keep their positions. The tests use pandas for independent Excel checks. The Windows package excludes pandas, NumPy, non-Windows Selenium Manager binaries and unused Qt Quick control styles.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
powershell -ExecutionPolicy Bypass -File packaging/build.ps1
```

`build.ps1` uses PyInstaller and Inno Setup to generate the app folder, portable ZIP and installer under `dist`. Pass `-Iscc` with the compiler path if needed. Use `-SkipInstaller` to build without Inno Setup.

| Folder | Contents |
|---|---|
| `al_results/` | Lookup, parsing, Excel and saved-progress code |
| `al_results/nonecap/direct.py` | Automatic requests and pause handling |
| `al_results/api_results.py` | Automatic response checks, JSON fields and subject-grade pairs |
| `al_results/errors.py` | Shared network and service error codes, messages and skip notes |
| `al_results/parsing.py` | Manual browser text parsing and shared grade and row rules |
| `al_results/excel_io.py` | Workbook import, NIC checks and Excel export |
| `qt_app/` | User interface |
| `tests/` | Tests, using made-up data |
| `packaging/` | Build scripts |

The subject list is in `al_results/data/subjects.json`.

## License

The project's own code is under the [MIT License](LICENSE). Third-party components keep their own licences, including Qt/PySide6. See [third-party notices](packaging/THIRD_PARTY_NOTICES.md).
