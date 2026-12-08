# RDK-B HAL Interface Test Platform: Firmware Upgrade (fwupgrade) Execution Flow

## 1. Purpose

This manual explains how to set up and run the RDK-B firmware-upgrade (`fwupgrade`)
HAL test component. The component provides L1 (per-API) and L2 (end-to-end
scenario) test coverage for the fwupgrade HAL APIs:

- `fwupgrade_hal_set_download_url` / `fwupgrade_hal_get_download_url`
- `fwupgrade_hal_set_download_interface` / `fwupgrade_hal_get_download_interface`
- `fwupgrade_hal_download`
- `fwupgrade_hal_get_download_status`
- `fwupgrade_hal_reboot_ready`
- `fwupgrade_hal_download_reboot_now`
- `fwupgrade_hal_update_and_factoryreset`
- `fwupgrade_hal_download_install`

The controller (this repository, running Python RAFT) always drives a **remote
DUT** over SSH (HUB6 layout). The HAL under test is the one installed on the
DUT. When the repository is built as-is, that HAL is the bundled stand-in
(`dispatcher/src/fwupgrade_hal.c`); a vendor `libfwupgrade_hal.so` can be tested
instead (see [section 4](#4-build-the-native-applications)).

## 2. Directory overview

| Path | Description |
|---|---|
| `run_tests.py` | Main Python test-runner entry point |
| `build.sh` | Creates `.venv`, obtains Python RAFT, and installs Python dependencies |
| `requirements-test.txt` | Controller Python dependencies (`pytest` and the RAFT requirements) |
| `CMakeLists.txt` | Builds the CLI (`fwupgrade_cli`), the `fwupgrade_vl` server, and the stand-in HAL library |
| `pytest.ini` | Pytest configuration and registered markers (`profile`, `hal_case`, `dut_write`, `L1`, `L2`, `L3`, ...) |
| `configs/fwupgrade_settings.py` | Registers the `fwupgrade` component (executables, socket path, profile) and holds the long-running download/reboot timing helpers |
| `configs/fwupgrade_hal.json` | Default profile with profile-driven cases, the download fixture, L2 scenario inputs, and timing sections |
| `configs/device.yml`, `configs/device1.yml` | RAFT device configuration |
| `configs/rack.example.yml` | Committable template of the DUT rack configuration |
| `configs/rack.yml`, `configs/rack1.yml` | RAFT rack configurations (DUT address and console); keep credentials local |
| `tests/conftest.py` | Loads the shared controller and pytest plugins; adds `--allow-dut-state-changes` and `--service-stop-script`; applies the `dut_write` gating |
| `tests/L1/fwupgrade/test_fwupgrade_l1.py` | L1 test cases, one test function per HAL API |
| `tests/L2/fwupgrade/test_fwupgrade_l2.py` | L2 firmware-upgrade scenarios (success, failure statuses, reboot, concurrency) |
| `tests/RAFT_TEST/` | DUT connectivity and information checks |
| `cli/fwupgrade_vl_cli.c`, `cli/vl_generic.h` | Virtual-lab command-line client (`fwupgrade_cli`, CMake target `vl_cli`) |
| `dispatcher/src/fwupgrade_vl_main.c` | Shared CLI/server component descriptor and server entry point |
| `dispatcher/src/vl_server.c` | Unix-socket server implementation |
| `dispatcher/src/vl_transport.c` | Transport implementation shared by CLI and server |
| `dispatcher/src/fwupgradehal_apis.c` | fwupgrade HAL command and JSON dispatch adapter |
| `dispatcher/src/fwupgrade_hal.c` | Stand-in fwupgrade HAL library implementation |
| `dispatcher/include/` | `fwupgradehal_apis.h`, `fwupgrade_hal.h`, `vl_common.h` |
| `framework/` | Reusable runner: `core/` (settings, selection, DUT backend preparation), `dut/` (runner, backend control), `raft/` (RAFT bridge and execution), `reports/` (report generation), `misc/` (service-stop helper) |
| `third_party/python_raft` | Python RAFT (cloned by `build.sh`) |
| `build-run/` | CMake build output (`fwupgrade_cli`, `fwupgrade_vl`, `libfwupgrade_hal.so`) |
| `logs/` | Test run reports and logs |

## 3. Initial setup

From the repository root, create the virtual environment and install Python dependencies:

```bash
bash build.sh
```

The important actions performed by `build.sh` are:

- Changes to the repository root.
- Verifies Git, CMake, Python, and Python version requirements (Python >= 3.10).
- Creates `.venv` if it does not already exist.
- Clones `third_party/python_raft` if it is absent.
- Installs `requirements-test.txt` (pytest and the RAFT requirements) into `.venv`.
- Verifies that the RAFT `testController` import works.

`build.sh` does not build the native C applications. It only performs Python
and RAFT setup.

Activate the environment when running commands interactively:

```bash
source .venv/bin/activate
```

Prerequisites on Debian/Ubuntu (installed by an administrator):

```bash
apt-get install -y git cmake build-essential python3-dev python3-venv
```

Create the local rack configuration from the template and fill in the DUT
address, SSH port, user and password:

```bash
cp configs/rack.example.yml configs/rack.yml
```

The template targets an RDK-B DUT at `192.168.0.1`, SSH port `10022`, user
`root`, prompt `# `, with an empty password.

> **Credentials:** `configs/rack.yml` holds the DUT SSH login. Never commit a
> real password; supply valid credentials locally only.

## 4. Build the native applications

Build the CLI, the `fwupgrade_vl` server, and the stand-in HAL library:

```bash
cmake -S . -B build-run
cmake --build build-run --parallel
```

The build produces:

| Target | Source | Purpose |
|---|---|---|
| `fwupgrade_cli` | `cli/fwupgrade_vl_cli.c` | Command-line client used by RAFT (CMake target `vl_cli`, output name `fwupgrade_cli`) |
| `fwupgrade_vl` | `dispatcher/src/fwupgrade_vl_main.c`, `vl_server.c`, `fwupgradehal_apis.c` | Unix-socket server that calls the HAL library |
| `libfwupgrade_hal.so` | `dispatcher/src/fwupgrade_hal.c` | Stand-in HAL (used when no vendor library is supplied) |

To test a vendor HAL instead of the stand-in, pass its absolute path. CMake
verifies that the library exports all ten `fwupgrade_hal_*` symbols:

```bash
cmake -S . -B build-run -DFWUPGRADE_HAL_LIB=/absolute/path/to/libfwupgrade_hal.so
cmake --build build-run --parallel
```

Additional server libraries can be linked with `-DCOMMON_LIB="lib1;lib2"`.

The built binaries must be installed on the DUT (or provided by the DUT
image). The controller never starts a local server; during the pytest session
it checks the DUT and reuses or starts `fwupgrade_vl` there. The DUT paths used
by default are:

| Item | Default path | Environment override |
|---|---|---|
| CLI | `/usr/bin/fwupgrade_cli` | `FWUPGRADE_VL_DUT_CLI` |
| Server | `/usr/bin/fwupgrade_vl` | `FWUPGRADE_VL_DUT_SERVER` |
| Socket | `/tmp/fwupgrade_vl-run.sock` | `FWUPGRADE_VL_SOCKET_PATH` |

`VL_COMPONENTS=fwupgrade` restricts component discovery to this component.

## 5. Test command details

`run_tests.py` requires a RAFT rack configuration (`--config` or the
`RAFT_CONFIG` environment variable). Arguments after a standalone `--` are
passed to pytest. (The old `--mode` option no longer exists; backends are always
prepared on the DUT.)

| Option | Purpose |
|---|---|
| `--component` | Select a registered component, normally `fwupgrade` (or `all`) |
| `--level L1\|L2\|L3\|all` | Select the requested test level (default: first level, `L1`) |
| `--api API_NAME` | Run only tests for an exact API/profile section name |
| `--valid` | Run only valid test cases |
| `--invalid` | Run only invalid test cases |
| `--case-id ID` | Run a numbered case from a profile or static parameter set |
| `--config rack.yml` | Rack configuration file; overrides the `RAFT_CONFIG` environment variable |
| `--console full\|status-only` | Terminal verbosity (detailed diagnostics are always saved to the report) |

Pytest options added by `tests/conftest.py` (pass them after `--`):

| Option | Purpose |
|---|---|
| `--allow-dut-state-changes` | Approve tests that change DUT state. Without it, every L1 test marked `dut_write` is skipped and the whole L2 level is skipped |
| `--service-stop-script PATH` | Optional DUT path of a service-stop script run once before L1 tests (`sh PATH --stop`). The script must already exist on the DUT. Without it the step is skipped; for runs with no L1 tests the option is ignored with a warning |

All ten fwupgrade L1 tests set the download URL or interface on the DUT and do
not restore it afterwards, so they are marked `dut_write`. L2 scenarios
download firmware and reboot the DUT. **Run these only on a dedicated DUT.**

Selection options narrow the collected pytest cases. A case must match all
requested filters. Unrecognized arguments are forwarded to pytest only after
`--` (for example `-- --collect-only`).

Run one valid L1 case:

```bash
.venv/bin/python run_tests.py \
  --level L1 \
  --component fwupgrade \
  --api fwupgrade_hal_set_download_interface \
  --valid \
  --case-id 1 \
  --config configs/rack.yml \
  -- --allow-dut-state-changes
```

Run all L1 tests for one API:

```bash
RAFT_CONFIG=$PWD/configs/rack.yml .venv/bin/python run_tests.py \
  --component fwupgrade \
  --level L1 \
  --api fwupgrade_hal_get_download_status \
  -- --allow-dut-state-changes
```

Run the complete L1 set:

```bash
.venv/bin/python run_tests.py --level L1 --component fwupgrade --config configs/rack.yml \
  -- --allow-dut-state-changes -vv
```

Run the L2 scenarios (see [section 6.1](#61-l2-scenarios) for timing notes):

```bash
.venv/bin/python run_tests.py --level L2 --component fwupgrade --config configs/rack.yml \
  -- --allow-dut-state-changes
```

List the collected tests without running them (no DUT connection needed):

```bash
.venv/bin/python run_tests.py --component fwupgrade --level all -- --collect-only -q
```

Check DUT connectivity and information only (`tests/RAFT_TEST`):

```bash
RAFT_CONFIG=$PWD/configs/rack.yml .venv/bin/python -m pytest tests/RAFT_TEST -q
```

Run with a CLI installed under a different name or path on the DUT:

```bash
RAFT_CONFIG=$PWD/configs/rack.yml \
FWUPGRADE_VL_DUT_CLI=/usr/bin/vl_cli \
FWUPGRADE_VL_SOCKET_PATH=/tmp/fwupgrade_vl-run.sock \
.venv/bin/python run_tests.py --level L1 --component fwupgrade -- --allow-dut-state-changes
```

Run the L1 tests after stopping DUT services with a script that was copied to
the DUT beforehand (stopped services are never restored automatically; keep
independent DUT recovery access available):

```bash
.venv/bin/python run_tests.py --level L1 --component fwupgrade --config configs/rack.yml \
  -- --allow-dut-state-changes --service-stop-script /tmp/stop_dut_services.sh
```

## 6. Test case execution flow

During the pytest session the controller prepares the backend on the DUT: it
reuses a responsive `fwupgrade_vl` or starts it (clearing a stale socket
safely). The Python HAL test case sends the API request through `python_raft`
and the DUT's `fwupgrade_cli` to `fwupgrade_vl`, then to the fwupgrade HAL
library.

```mermaid
sequenceDiagram
    participant Test as Python HAL test case
    participant RAFT as python_raft
    participant CLI as fwupgrade_cli
    participant Server as fwupgrade_vl
    participant HAL as fwupgrade HAL library

    Test->>RAFT: HAL API request
    RAFT->>CLI: Execute fwupgrade_cli on the DUT
    CLI->>Server: Send HAL API request
    Server->>HAL: Call fwupgrade_hal_* function
    HAL-->>Server: HAL status and output values
    Server-->>CLI: Return response
    CLI-->>RAFT: Return response
    RAFT-->>Test: Return response
```

In simple terms, the flow works as follows:

- The Python HAL test case passes the API name and input values to `python_raft`.
- `python_raft` executes `fwupgrade_cli` on the DUT with the component, socket path, API, and payload.
- `fwupgrade_cli` sends the request to `fwupgrade_vl` over the Unix socket.
- `fwupgrade_vl` calls the fwupgrade HAL library.
- The HAL library returns status and output values through `fwupgrade_vl`, `fwupgrade_cli`, and `python_raft`.
- The Python HAL test case verifies the returned result.

Default executable and socket locations are registered in
`configs/fwupgrade_settings.py` (server `/usr/bin/fwupgrade_vl`, CLI
`/usr/bin/fwupgrade_cli`, socket `/tmp/fwupgrade_vl-run.sock`) and can be
overridden with `FWUPGRADE_VL_DUT_CLI`, `FWUPGRADE_VL_DUT_SERVER`, and
`FWUPGRADE_VL_SOCKET_PATH`.

### 6.1 L2 scenarios

Every L2 scenario follows the HAL flow: `set_download_url` →
`get_download_url` → `set_download_interface` → `get_download_interface` →
`download` → `get_download_status`. Odd Excel rows use interface `0` (WAN);
even rows use interface `1` (erouter).

| Rows | Scenario | Expected result |
|---|---|---|
| 1 / 2 | Successful upgrade through WAN / erouter | download status `100` |
| 3 / 4 | Invalid URL format | `400` |
| 5 / 6 | Host name resolution failure | `400` |
| 7 / 8 | HTTP server unreachable | `401` |
| 9 / 10 | Firmware file absent on server | `402` |
| 11 / 12 | Mismatching HW type | `403` |
| 13 / 14 | Mismatching HW mask | `404` |
| 15 / 16 | Firmware downgrade | `405` |
| 17 / 18 | Corrupted image header | `406` |
| 19 / 20 | Invalid CVC signature | `407` |
| 21 / 22 | Network interruption during download | `500` |
| 23 / 24 | `reboot_ready` after download completes | `pValue` 1 |
| 25 / 26 | `reboot_ready` during an active download | `pValue` 2 |
| 27 / 28 | Activate upgraded firmware (`download_reboot_now`) | HAL success |
| 29 / 30 | Repeated `download_reboot_now` | second call `RETURN_ERR` |
| 31 | `update_and_factoryreset` (both interfaces) | HAL success |
| 32 | `download_install` with a valid URL (both interfaces) | HAL success |
| 33 / 34 | Second download while the first is active | `RETURN_ERR` |

Download status values: `1`..`99` progress, `100` complete, `400`-`407` and
`500` failures.

Timing and environment notes:

- L2 is skipped entirely unless `--allow-dut-state-changes` is passed.
- Each L2 test also requires the deployed VL on the DUT to list the real HAL
  APIs the scenario calls (checked against `fwupgrade_cli --list-apis`). A
  missing API skips the test with `API not provided by deployed VL`. L2 rows are
  registered under the real HAL API they mainly exercise (for example
  `fwupgrade_hal_download`), so `--api` selection works for L2 as well; the
  scenario name is kept as `scenario` metadata in the report.
- Success scenarios use the first valid `fwupgrade_hal_set_download_url` case
  in `configs/fwupgrade_hal.json`; failure scenarios use its `l2_scenarios`
  section. The valid image is `SCER11BEL_DEV_stable2_20261130132957sdy.bin`
  under `https://rdkbuilds.duckdns.org/builds/`. The file-based failure
  scenarios (rows 9-22) use the same URL path with a different image name;
  the file names in `l2_scenarios` for rows 11-22 are **placeholders** that
  must be replaced with the real image names. Rows 3-8 (URL format, host
  resolution, unreachable server) use their own URLs.
- The `l2_timing` section controls the download call timeout, completion
  timeout, polling interval, and failure-status timeout.
- Reboot scenarios (27-32) wait for the backend to answer again after the DUT
  reboots. This is controlled by the `reboot_recovery` section
  (`settle_seconds`, `timeout_seconds`, `poll_interval_seconds`).
  `factory_reset_recovery` can supply host/DUT commands for factory reset.
- With the stand-in HAL, setting `FWUPGRADE_STANDIN_DOWNLOAD_SECONDS=<1..3600>`
  in the DUT server environment makes a download run asynchronously, so tests
  that need an active download (25/26, 33/34) can observe progress `1..99`.
- Some L2 cases also run Linux-side verification commands (for example
  `nslookup`, `ping`, `curl`) on the DUT through the RAFT console.

### 6.2 Long-running downloads and troubleshooting

- `fwupgrade_vl` is single-threaded and calls the HAL synchronously. A
  `download` request therefore gets no reply until the HAL returns, and any
  request sent meanwhile queues behind it.
- A single `fwupgrade_cli` call is limited to 300 seconds. If the CLI gives up
  first, the server keeps running the HAL download; the test then polls
  `get_download_status` until the download completes or fails. The waiting
  limits are the constants in `configs/fwupgrade_settings.py`
  (`DOWNLOAD_COMPLETION_TIMEOUT_SECONDS`, `DOWNLOAD_POLL_INTERVAL_SECONDS`,
  `REBOOT_RECOVERY_SECONDS`).
- `VL exchange: Connection timed out` on stderr (exit code `1`, no `status:`
  line) means the request was sent but the HAL did not answer in time. It is not
  a HAL failure.
- A framed response with `status: -1` means the HAL itself rejected or failed
  the call. For `download`, check the configured URL/host first: the bundled
  stand-in HAL accepts only the hosts `fwserver`,
  `dac15cdlserver.ae.ccp.xcal.tv` and `rdkbuilds.duckdns.org`; a vendor HAL
  applies its own rules. `fwupgrade_hal_get_download_status` reports the failure
  code (`400`-`407`, `500`).
- `[DUT PREP] fwupgrade: ...` lines at the start of a run show the result of
  the backend preparation; a failure there (missing binaries, unreachable DUT,
  bad SSH credentials) stops the tests before any case runs.

## 7. Profile-driven and static testcase flow

Tests can get their cases from a JSON profile or declare them directly with
`pytest.mark.parametrize`. Both paths produce pytest cases that run the HAL API
and check the result; the difference is where the case data is defined.

### Valid case from a JSON profile

`configs/fwupgrade_hal.json` defines profile sections for
`fwupgrade_hal_set_download_url`, `fwupgrade_hal_get_download_url`, and
`fwupgrade_hal_download_install`. For example:

```json
"fwupgrade_hal_set_download_url": {
  "columns": ["url", "filename"],
  "valid": {
    "cases": [
      {
        "Case_ID": 1,
        "parameters": {
          "url": "https://rdkbuilds.duckdns.org/builds/",
          "filename": "SCER11BEL_DEV_stable2_20261130132957sdy.bin"
        }
      }
    ],
    "expected_status": 0
  }
}
```

The `@pytest.mark.profile` declaration on `test_01_fwupgrade_set_download_url`
maps the profile's `url` and `filename` columns and `expected_status` to the
test arguments. During pytest collection, the profile hook selects the
configured profile (defaulting to `configs/fwupgrade_hal.json`), validates the
section and case shape, and turns each case into a parameterized pytest item.
The item retains the API, `valid`/`invalid` category, and `Case_ID` as selection
metadata.

For this case, the test sends `url` and `filename` to the adapter as JSON, calls
`fwupgrade_hal_set_download_url`, checks the HAL status and CLI
exit code against the expected values, and reads the stored values back with
`get_download_url`.

```mermaid
flowchart TD
    A[Read fwupgrade_hal.json] --> B[Find fwupgrade_hal_set_download_url]
    B --> C[Get a valid or invalid case]
    C --> D[Use url and filename]
    D --> E[Run the set_download_url test]
    E --> F[Check the returned HAL status]
    F --> G[Read back the stored URL and filename]
```

### Static parameterization

Static cases are written in the test module as `pytest.param` rows. For example,
the `set_download_interface` rows supply the interface, expected status, and
`hal_case` metadata for the API, category, and case ID inline:

```python
pytest.param(
    "valid", 0, 0,
    marks=pytest.mark.hal_case(
        api="fwupgrade_hal_set_download_interface",
        case_type="valid",
        case_id=1,
    ),
)
```

Pytest collects these declared rows directly; it does not read or expand a
profile for them. The same component, level, API, category, and case-ID
selection filters apply when the case has `hal_case` metadata. The selected
test then uses its inline arguments to call the API and assert the result.

L1 test functions (`tests/L1/fwupgrade/test_fwupgrade_l1.py`), all marked
`dut_write`:

| Test | API | Case source |
|---|---|---|
| `test_01_fwupgrade_set_download_url` | `fwupgrade_hal_set_download_url` | Profile |
| `test_02_fwupgrade_get_download_url` | `fwupgrade_hal_get_download_url` | Profile |
| `test_03_fwupgrade_set_download_interface` | `fwupgrade_hal_set_download_interface` | Static |
| `test_04_fwupgrade_get_download_interface` | `fwupgrade_hal_get_download_interface` | Static |
| `test_05_fwupgrade_download` | `fwupgrade_hal_download` | Static |
| `test_06_fwupgrade_get_download_status` | `fwupgrade_hal_get_download_status` | Static |
| `test_07_fwupgrade_reboot_ready` | `fwupgrade_hal_reboot_ready` | Static |
| `test_08_fwupgrade_download_reboot_now` | `fwupgrade_hal_download_reboot_now` | Static |
| `test_09_fwupgrade_update_and_factoryreset` | `fwupgrade_hal_update_and_factoryreset` | Static |
| `test_10_fwupgrade_download_install` | `fwupgrade_hal_download_install` | Profile |

## 8. Direct VL CLI commands

The server must already be running on the DUT (the test run starts it during
backend preparation, or start `fwupgrade_vl` yourself). Run these commands in a
shell on the DUT. The installed CLI is `/usr/bin/fwupgrade_cli` by default;
use the full path if it is not on `PATH`. On the controller build host the same
binary is `build-run/fwupgrade_cli`.

List the fwupgrade APIs:

```bash
fwupgrade_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --list-apis
```

Call an API with direct field arguments or a JSON payload:

```bash
fwupgrade_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --api=fwupgrade_hal_set_download_interface \
  --interface=0
```

```bash
fwupgrade_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --api=fwupgrade_hal_set_download_url \
  --json='{"url":"https://rdkbuilds.duckdns.org/builds/","filename":"SCER11BEL_DEV_stable2_20261130132957sdy.bin"}'
```

Call an API without input fields, using a longer timeout for long firmware operations:

```bash
fwupgrade_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --api=fwupgrade_hal_get_download_status \
  --timeout=60
```

`--timeout=SECONDS` (1-300, default 10) bounds the connect and response waits.
Raise it for `download` and `download_install`. JSON payloads are supported only
for `fwupgrade_hal_set_download_url` (`url`, `filename`),
`fwupgrade_hal_set_download_interface` (`interface`), and
`fwupgrade_hal_download_install` (`url`).

CLI exit codes are important:

| Exit code | Meaning |
|---|---|
| `0` | Request accepted and the CLI completed successfully |
| `1` | HAL or transport failure |
| `2` | Invalid command, routing, or payload |

The HAL status is reported separately inside the CLI response. A CLI exit of `0`
does not always mean that every HAL semantic check succeeded. If sending the
request fails, `fwupgrade_cli` prints `VL request`; if the request was sent but
the response wait fails (for example a timeout), it prints `VL exchange`. The
test framework uses this distinction to decide whether a long-running request
may already have reached the HAL.

## 9. Reports and logs

The runner creates a private timestamped report under `logs/<report-name>/`
(for example `logs/<timestamp>_fwupgrade_<id>/`). It normally produces:

- `console.log`
- `summary.html`
- `result.xml` (JUnit XML)
- Backend diagnostics
- Private RAFT logs under the report's RAFT directory

If a test fails, review in this order:

1. `console.log` for the pytest failure and assertion.
2. `summary.html` for the overall pass/fail summary.
3. `result.xml` for machine-readable case details.
4. Backend diagnostics for server and transport errors.
5. Private RAFT logs for rack or remote execution details.

RAFT and rack details are redacted in shared logs. The report directory
permissions and private files are restricted.

## 10. License

Licensed under the Apache License, Version 2.0. See `LICENSE`.

