# Qt interface

See [the project guide](../README.md) for
setup, collection, saved progress, tests and Windows builds.

- `run_qt.cmd` starts `checker.py` using the root `.venv`.
- `run_mock_test.cmd` starts the independent offline 1,500-student mock mode.
- The Qt tests live under `tests/test_qt_*.py` and run with the full suite.

Mock mode keeps its own settings and progress, separate from live collections.
