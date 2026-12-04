# RDK-B HAL Interface Test Platform: Firmware Upgrade (fwupgrade) Execution Flow

## 1. Purpose

This manual explains how to set up and run the RDK-B firmware-upgrade (`fwupgrade`)
HAL test component. The component provides L1 (per-API) and L2 (end-to-end
scenario) test coverage for the following HAL APIs:

- `fwupgrade_hal_set_download_url` / `fwupgrade_hal_get_download_url`
- `fwupgrade_hal_set_download_interface` / `fwupgrade_hal_get_download_interface`
- `fwupgrade_hal_download`
- `fwupgrade_hal_get_download_status`
- `fwupgrade_hal_reboot_ready`
- `fwupgrade_hal_download_reboot_now`
- `fwupgrade_hal_update_and_factoryreset`
- `fwupgrade_hal_download_install`

By default the tests run against a bundled stand-in HAL
(`dispatcher/src/fwupgrade_hal.c`). A vendor `libfwupgrade_hal.so` can be tested
instead (see [section 4](#4-build-the-native-applications)).

## 2. Directory overview

| Path | Description |
|---|---|
| `run_tests.py` | Main Python test-runner entry point |
| `build.sh` | Creates `.venv`, obtains Python RAFT, and installs Python dependencies |
| `CMakeLists.txt` | Builds `vl_cli`, the `fwupgrade_vl` server, and the stand-in HAL library |
| `pytest.ini` | Pytest configuration and registered markers (`profile`, `hal_case`, `L1`, `L2`, `L3`, ...) |
| `configs/fwupgrade_settings.py` | Registers the `fwupgrade` component (executables, socket path, profile) and holds the long-running download/reboot timing helpers |
| `configs/fwupgrade_hal.json` | Default profile with profile-driven cases, the download fixture, L2 scenario inputs, and timing sections |
| `configs/device.yml` | RAFT device configuration |
| `configs/rack.yml`, `configs/rack1.yml` | RAFT rack configurations (DUT address and console) |
| `tests/conftest.py` | Loads the shared controller and pytest plugins |
| `tests/L1/test_fwupgrade_apis.py` | L1 test cases, one test function per HAL API |
| `tests/L2/test_fwupgrade_l2_scenerios.py` | L2 firmware-upgrade scenarios (success, failure statuses, reboot, concurrency) |
| `tests/L3/` | Reserved for L3 tests (currently empty) |
| `cli/fwupgrade_vl_cli.c`, `cli/vl_generic.h` | Virtual-lab command-line client (`vl_cli`) |
| `dispatcher/src/fwupgrade_vl_main.c` | Shared CLI/server component descriptor and server entry point |
| `dispatcher/src/vl_server.c` | Unix-socket server implementation |
| `dispatcher/src/vl_transport.c` | Transport implementation shared by CLI and server |
| `dispatcher/src/fwupgradehal_apis.c` | fwupgrade HAL command and JSON dispatch adapter |
| `dispatcher/src/fwupgrade_hal.c` | Stand-in fwupgrade HAL library implementation |
| `dispatcher/include/` | `fwupgradehal_apis.h`, `fwupgrade_hal.h`, `vl_common.h` |
| `framework/` | Reusable runner: `core/` (settings, selection), `dut/` (runner, backend control), `raft/` (RAFT bridge and execution), `reports/` (report generation), `misc/` |
| `bin/run.sh` | Legacy `hal_test` launcher |
| `third_party/python_raft` | Python RAFT (cloned by `build.sh`) |
| `build-run/` | CMake build output (`vl_cli`, `fwupgrade_vl`, `libfwupgrade_hal.so`) |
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
- Installs the RAFT requirements and pytest into `.venv`.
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

## 4. Build the native applications

Build `vl_cli`, the `fwupgrade_vl` server, and the stand-in HAL library:

```bash
cmake -S . -B build-run
cmake --build build-run --parallel
```

The build produces:

| Target | Source | Purpose |
|---|---|---|
| `vl_cli` | `cli/fwupgrade_vl_cli.c` | Command-line client used by RAFT |
| `fwupgrade_vl` | `dispatcher/src/fwupgrade_vl_main.c`, `vl_server.c`, `fwupgradehal_apis.c` | Unix-socket server that calls the HAL library |
| `libfwupgrade_hal.so` | `dispatcher/src/fwupgrade_hal.c` | Stand-in HAL (used when no vendor library is supplied) |

To test a vendor HAL instead of the stand-in, pass its absolute path. CMake
verifies that the library exports all ten `fwupgrade_hal_*` symbols:

```bash
cmake -S . -B build-run -DFWUPGRADE_HAL_LIB=/absolute/path/to/libfwupgrade_hal.so
cmake --build build-run --parallel
```

Additional server libraries can be linked with `-DCOMMON_LIB="lib1;lib2"`.

## 5. Test command details

`run_tests.py` requires `--mode` and a RAFT rack configuration.

| Option | Purpose |
|---|---|
| `--mode same-host\|remote` | **Required.** `same-host` starts and manages the backends on this host (RAFT must execute on this host); `remote` prepares the registered backends on the RAFT target automatically |
| `--component` | Select a registered component, normally `fwupgrade` (or `all`) |
| `--level L1\|L2\|L3\|all` | Select the requested test level (default: first level, `L1`) |
| `--api API_NAME` | Run only tests for an exact API/profile section name |
| `--valid` | Run only valid test cases |
| `--invalid` | Run only invalid test cases |
| `--case-id ID` | Run a numbered case from a profile or static parameter set |
| `--config rack.yml` | Rack configuration file; overrides the `RAFT_CONFIG` environment variable |
| `--console full\|status-only` | Terminal verbosity (detailed diagnostics are always saved to the report) |

Selection options narrow the collected pytest cases. A case must match all
requested filters. Unrecognized arguments are forwarded to pytest (for example
`--collect-only`).

Run one valid L1 case:

```bash
.venv/bin/python run_tests.py \
  --mode same-host \
  --level L1 \
  --component fwupgrade \
  --api fwupgrade_hal_set_download_interface \
  --valid \
  --case-id 1 \
  --config configs/rack.yml
```

Run all L1 tests for one API:

```bash
RAFT_CONFIG=$PWD/configs/rack.yml .venv/bin/python run_tests.py \
  --mode same-host \
  --component fwupgrade \
  --level L1 \
  --api fwupgrade_hal_get_download_status
```

Run the complete L1 set:

```bash
.venv/bin/python run_tests.py --mode same-host --level L1 --config configs/rack.yml
```

Run the L2 scenarios (see [section 6.1](#61-l2-scenarios) for timing notes):

```bash
.venv/bin/python run_tests.py --mode same-host --level L2 --component fwupgrade --config configs/rack.yml
```

List the collected tests without running them:

```bash
.venv/bin/python run_tests.py --mode same-host --level all --config configs/rack.yml --collect-only
```

> **Credentials:** `configs/rack.yml` holds the DUT SSH login. Never commit a
> real password; supply valid credentials locally only.

## 6. Test case execution flow

In same-host mode, the runner starts `fwupgrade_vl` when it is not already
responsive. The Python HAL test case sends the API request through `python_raft`
and `vl_cli` to `fwupgrade_vl`, then to the fwupgrade HAL library.

```mermaid
sequenceDiagram
    participant Test as Python HAL test case
    participant RAFT as python_raft
    participant CLI as vl_cli
    participant Server as fwupgrade_vl
    participant HAL as fwupgrade HAL library

    Test->>RAFT: HAL API request
    RAFT->>CLI: Execute vl_cli
    CLI->>Server: Send HAL API request
    Server->>HAL: Call fwupgrade_hal_* function
    HAL-->>Server: HAL status and output values
    Server-->>CLI: Return response
    CLI-->>RAFT: Return response
    RAFT-->>Test: Return response
```

In simple terms, the flow works as follows:

- The Python HAL test case passes the API name and input values to `python_raft`.
- `python_raft` executes `vl_cli` with the component, socket path, API, and payload.
- `vl_cli` sends the request to `fwupgrade_vl` over the Unix socket.
- `fwupgrade_vl` calls the fwupgrade HAL library.
- The HAL library returns status and output values through `fwupgrade_vl`, `vl_cli`, and `python_raft`.
- The Python HAL test case verifies the returned result.

Default executable and socket locations are registered in
`configs/fwupgrade_settings.py` (server `/usr/bin/fwupgrade_vl`, CLI
`/usr/bin/vl_cli`, socket `/tmp/fwupgrade_vl-run.sock`) and can be overridden
with `FWUPGRADE_VL_DUT_CLI`, `FWUPGRADE_VL_DUT_SERVER`,
`FWUPGRADE_VL_SOCKET_PATH`, and `FWUPGRADE_VL_SERVER`.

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

- Success scenarios use the first valid `fwupgrade_hal_set_download_url` case
  in `configs/fwupgrade_hal.json`; failure scenarios use its `l2_scenarios`
  section. Several `l2_scenarios` entries are **placeholders** that must be
  replaced with real images/servers for a vendor HAL.
- The `l2_timing` section controls the download call timeout, completion
  timeout, polling interval, and failure-status timeout.
- Reboot scenarios (27-32) wait for the backend to answer again after the DUT
  reboots. This is controlled by the `reboot_recovery` section
  (`settle_seconds`, `timeout_seconds`, `poll_interval_seconds`).
  `factory_reset_recovery` can supply host/DUT commands for factory reset.
- With the stand-in HAL, setting `FWUPGRADE_STANDIN_DOWNLOAD_SECONDS=<1..3600>`
  in the server environment makes a download run asynchronously, so tests that
  need an active download (25/26, 33/34) can observe progress `1..99`.
- Some L2 cases also run Linux-side verification commands (for example
  `nslookup`, `ping`, `curl`) on the DUT through the RAFT console.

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
          "filename": "<firmware image file name>"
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
`fwupgrade_hal_set_download_url` through `run()`, checks the HAL status and CLI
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

L1 test functions:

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

The server must be running (the runner starts it in same-host mode, or start
`build-run/fwupgrade_vl` yourself). The examples below use the build output
and the default stand-in socket.

List the fwupgrade APIs:

```bash
build-run/vl_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --list-apis
```

Call an API with direct field arguments or a JSON payload:

```bash
build-run/vl_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --api=fwupgrade_hal_set_download_interface \
  --interface=0
```

```bash
build-run/vl_cli \
  --component=fwupgrade \
  --socket=/tmp/fwupgrade_vl-run.sock \
  --api=fwupgrade_hal_set_download_url \
  --json='{"url":"https://server.example/builds/","filename":"image.bin"}'
```

Call an API without input fields, using a longer timeout for long firmware operations:

```bash
build-run/vl_cli \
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
request fails, `vl_cli` prints `VL request`; if the request was sent but the
response wait fails (for example a timeout), it prints `VL exchange`. The test
framework uses this distinction to decide whether a long-running request may
already have reached the HAL.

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
