# Third-Party Notices

`py-pytest-cov` is an independent, clean-room, zero-dependency Python 3.12+
implementation inspired by and validated for differential parity against:

- **coverage.py** (https://github.com/nedbat/coveragepy) — Apache License 2.0
  (SQLite `.coverage` schema v7, `numbits` line bitmap encoding, configuration
  semantics, JSON/Cobertura/LCOV report formats, and executable statement /
  branch arc accounting).
- **pytest-cov** (https://github.com/pytest-dev/pytest-cov) — MIT License
  (pytest coverage plugin conventions and configuration discovery).

No source code from `coverage.py` or `pytest-cov` is copied into the runtime
package. `coverage` and `pytest` are used solely as development-time test
oracles (in `[dependency-groups] dev`) for live differential parity verification.
