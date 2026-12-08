# If not stated otherwise in this file or this component's LICENSE file the
# following copyright and licenses apply:
#
# Copyright 2026 RDK Management
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""FWUpgrade HAL L2 scenario tests (sheet 'L2 testcases').

Every scenario follows the L2 TC1 HAL flow: set_download_url -> get_download_url
-> set_download_interface -> get_download_interface -> download -> get_download_status.
Odd Excel rows use interface 0 (WAN), even rows interface 1 (erouter); each test is
parametrized over the rows of its scenario (ids such as row03-wan / row04-erouter).

Excel rows -> test function
     1 /  2  test_01  successful upgrade through WAN / erouter
     3 /  4  test_03  invalid URL format                    -> download_status 400
     5 /  6  test_05  hostname resolution failure           -> 400
     7 /  8  test_07  HTTP server unreachable               -> 401
     9 / 10  test_09  firmware file absent on server        -> 402
    11 / 12  test_11  mismatching HW type                   -> 403
    13 / 14  test_13  mismatching HW mask                   -> 404
    15 / 16  test_15  firmware downgrade                    -> 405
    17 / 18  test_17  corrupted image header                -> 406
    19 / 20  test_19  invalid CVC signature                 -> 407
    21 / 22  test_21  network interruption during download  -> 500
    23 / 24  test_23  reboot_ready after download complete  -> pValue 1
    25 / 26  test_25  reboot_ready during active download   -> pValue 2
    27 / 28  test_27  activate upgraded firmware (download_reboot_now)
    29 / 30  test_29  repeated download_reboot_now -> second call RETURN_ERR
        31   test_31  update_and_factoryreset (both interfaces)
        32   test_32  download_install with a valid URL (both interfaces)
    33 / 34  test_33  second download while the first is active -> RETURN_ERR

Inputs : success scenarios use the first valid case of fwupgrade_hal_set_download_url
         in configs/fwupgrade_hal.json; failure scenarios use its 'l2_scenarios'
         section; test_32 uses the first valid case of fwupgrade_hal_download_install.
Timing : the optional 'l2_timing' section controls the download call timeout, the
         download+install timeout and the failure-status timeout.
Polls  : get_download_status is read-only. A poll queued behind a blocking download may
         time out waiting for the request-header ACK ("VL request: ...timed out") or for
         the response ("VL exchange: ...timed out"); such polls are retried until the
         wait deadline. The original download() keeps the strict rule: unanswered only
         counts when the CLI reports a response timeout (the request was sent).

Reboot scenarios (27, 29, 31, 32): download_reboot_now / update_and_factoryreset /
download_install run through execution.run_reboot. A real HAL reboots the DUT and drops
the SSH session, so the call waits for the backend to answer again (profile section
'reboot_recovery': settle_seconds, timeout_seconds, poll_interval_seconds) before the
next test starts.

Linux-side verification (sheet column 'Verification / Validation'): the shell commands of
the sheet run on the DUT through the same RAFT console (raft_env.run_command_result) and
are asserted in addition to the HAL results:
     5 /  6  nslookup / host / ping <host> must all fail (host name does not resolve)
     7 /  8  ping, nc -vz <ip> 80 / 443, curl -I <url> must all fail (server unreachable)
     9 / 10  curl -I <url> reports HTTP 404; wget <url> fails (file absent on server)
    15 / 16  cat /version.txt before and after the attempt must be identical
    27 / 28  cat /proc/uptime before/after download_reboot_now: uptime restarted
        31   marker file under /nvram created before, gone after update_and_factoryreset
        32   cat /version.txt after download_install (optionally == expected version)
Tunables live in the optional profile section 'l2_linux_verification' (see
DEFAULT_LINUX_VERIFICATION); "enabled": false skips every Linux check, e.g. when the
backend runs against the stand-in HAL where nothing really reboots or resets.
A tool that is missing on the DUT (shell exit code 127) is skipped with a warning; the
check fails only if no tool of that check could be run.
"""
import json
import re
import shlex
import threading
import time
from urllib.parse import urlsplit

import pytest

from framework.core.core import selected_profile
from framework.raft.execution import (
    assert_equal, field, run, run_reboot, text_field,
)
from configs.fwupgrade_settings import (
    MIN_POLL_BUDGET_SECONDS, answered, reboot_recovery as extended_recovery,
    request_timed_out,
)
from framework.reports.reporting import emit

COMPONENT = "fwupgrade"
pytestmark = [pytest.mark.raft, pytest.mark.component(COMPONENT), pytest.mark.L2]

WAN_INTERFACE = 0               # interface=0 (WAN), odd Excel rows
EROUTER_INTERFACE = 1           # interface=1 (erouter), even Excel rows
DOWNLOAD_COMPLETE = 100         # download complete, pending reboot
REBOOT_READY = 1                # reboot_ready pValue: ready to reboot
REBOOT_NOT_READY = 2            # reboot_ready pValue: download still active

DEFAULT_TIMING = {
    "download_call_timeout_seconds": 120,  # max time download() may block (1..300)
    "completion_timeout_seconds": 600,     # max time for download + install
    "poll_interval_seconds": 2,            # delay between get_download_status calls
    "failure_status_timeout_seconds": 60,  # max time until a failure status appears
    "in_progress_timeout_seconds": 60,     # max time to observe a 1..99 status
}

DEFAULT_LINUX_VERIFICATION = {
    "enabled": True,                       # False skips all Linux-side checks
    "command_timeout_seconds": 30,         # per verification command (1..300)
    "ping_count": 1,                       # ICMP echo requests per ping
    "net_timeout_seconds": 5,              # connect timeout for ping/nc/curl/wget
    "curl_options": "",                    # extra curl options, e.g. "-k" (self-signed lab CA)
    "wget_options": "",                    # extra wget options, e.g. "--no-check-certificate"
    "version_file": "/version.txt",        # running firmware version on the DUT
    "expected_version_after_install": "",  # optional text expected in version_file (row 32)
    "factory_reset_marker": "/nvram/fwreset_test_file",
    "factory_reset_marker_content": "test123",
}
TOOL_NOT_FOUND = 127                       # shell exit code for a missing command
CURL_UNREACHABLE_EXIT_CODES = (6, 7, 28)   # no resolve / no connect / timeout
FILE_NOT_FOUND_HTTP_CODE = "404"
REBOOT_UPTIME_MARGIN_SECONDS = 10          # slack when proving that uptime restarted
# CLI transport timeouts of a read-only poll: no request-header ACK ("VL request") or no
# framed response ("VL exchange") before the CLI's --timeout expired. Connect failures
# ("Connect to VL") never match.
POLL_TIMEOUT_OUTPUT = re.compile(r"(?m)^VL (?:request|exchange):.*timed out")


def _first_valid_params(request, api):
    section = selected_profile(request.config, COMPONENT).get(api)
    assert isinstance(section, dict), f"Profile must define '{api}'"
    cases = section.get("valid", {}).get("cases")
    assert cases, f"'{api}' must define at least one valid case"
    return cases[0]["parameters"]


@pytest.fixture
def valid_download_url(request):
    """Valid URL + filename: first valid case of 'fwupgrade_hal_set_download_url'."""
    params = _first_valid_params(request, "fwupgrade_hal_set_download_url")
    for key in ("url", "filename"):
        assert isinstance(params.get(key), str) and params[key], \
            f"fwupgrade_hal_set_download_url valid case: '{key}' must be a non-empty string"
    return params


@pytest.fixture
def install_url(request):
    """Valid URL for download_install: first valid case of 'fwupgrade_hal_download_install'."""
    url = _first_valid_params(request, "fwupgrade_hal_download_install").get("url")
    assert isinstance(url, str) and url, \
        "fwupgrade_hal_download_install valid case: 'url' must be a non-empty string"
    return url


@pytest.fixture
def scenario_input(request):
    """Getter for url + filename of a named entry in the profile's 'l2_scenarios'."""
    scenarios = selected_profile(request.config, COMPONENT).get("l2_scenarios")
    assert isinstance(scenarios, dict), "Profile must define an 'l2_scenarios' object"

    def get(name):
        entry = scenarios.get(name)
        assert isinstance(entry, dict), f"'l2_scenarios' must define '{name}'"
        for key in ("url", "filename"):
            assert isinstance(entry.get(key), str) and entry[key], \
                f"l2_scenarios.{name}: '{key}' must be a non-empty string"
        return entry

    return get


@pytest.fixture
def l2_timing(request):
    """Optional 'l2_timing' section of the profile; missing keys use DEFAULT_TIMING."""
    configured = selected_profile(request.config, COMPONENT).get("l2_timing", {})
    assert isinstance(configured, dict), "'l2_timing' must be an object"
    unknown = set(configured) - set(DEFAULT_TIMING)
    assert not unknown, f"Unknown l2_timing keys: {sorted(unknown)}"
    timing = {**DEFAULT_TIMING, **configured}
    call_timeout = timing["download_call_timeout_seconds"]
    assert isinstance(call_timeout, int) and not isinstance(call_timeout, bool) \
        and 1 <= call_timeout <= 300, "download_call_timeout_seconds must be an integer 1..300"
    for key in ("completion_timeout_seconds", "poll_interval_seconds",
                "failure_status_timeout_seconds", "in_progress_timeout_seconds"):
        assert isinstance(timing[key], (int, float)) and not isinstance(timing[key], bool) \
            and timing[key] > 0, f"{key} must be a positive number"
    return timing


@pytest.fixture
def reboot_recovery(request):
    """Optional 'reboot_recovery' profile section (settle/timeout/poll seconds)."""
    recovery = selected_profile(request.config, COMPONENT).get("reboot_recovery", {})
    assert isinstance(recovery, dict), "'reboot_recovery' must be an object"
    return recovery


@pytest.fixture
def factory_reset_recovery(request):
    """Optional 'factory_reset_recovery' profile section (DUT reprovisioning hooks)."""
    section = selected_profile(request.config, COMPONENT).get("factory_reset_recovery", {})
    assert isinstance(section, dict), "'factory_reset_recovery' must be an object"
    return section


@pytest.fixture
def linux_verify(request):
    """Optional 'l2_linux_verification' section of the profile; missing keys use defaults."""
    configured = selected_profile(request.config, COMPONENT).get("l2_linux_verification", {})
    assert isinstance(configured, dict), "'l2_linux_verification' must be an object"
    unknown = set(configured) - set(DEFAULT_LINUX_VERIFICATION)
    assert not unknown, f"Unknown l2_linux_verification keys: {sorted(unknown)}"
    verify = {**DEFAULT_LINUX_VERIFICATION, **configured}
    assert isinstance(verify["enabled"], bool), "l2_linux_verification.enabled must be a boolean"
    timeout = verify["command_timeout_seconds"]
    assert isinstance(timeout, int) and not isinstance(timeout, bool) and 1 <= timeout <= 300, \
        "command_timeout_seconds must be an integer 1..300"
    for key in ("ping_count", "net_timeout_seconds"):
        assert isinstance(verify[key], int) and not isinstance(verify[key], bool) \
            and verify[key] > 0, f"{key} must be a positive integer"
    for key in ("curl_options", "wget_options", "version_file", "expected_version_after_install",
                "factory_reset_marker", "factory_reset_marker_content"):
        assert isinstance(verify[key], str), f"l2_linux_verification.{key} must be a string"
    for key in ("version_file", "factory_reset_marker"):
        assert verify[key], f"l2_linux_verification.{key} must not be empty"
    return verify


def _json(**fields):
    return json.dumps(fields, separators=(",", ":"))


def _hal(raft_env, api, payload=None, timeout_seconds=None):
    """Call one HAL API; timeout_seconds raises both the CLI and RAFT budgets."""
    # An explicit budget marks a long-running call whose CLI timeout is expected
    # (configs/fwupgrade_settings.py), so infrastructure recovery is disabled for it.
    return run(COMPONENT, raft_env, f"fwupgrade_hal_{api}", payload,
               timeout_seconds=timeout_seconds,
               infra_recovery=timeout_seconds is None)


def _expect_ok(result, step):
    """RETURN_OK: HAL status 0 and a zero CLI exit code."""
    assert_equal(field(result["output"], "status"), 0, f"{step} status")
    assert_equal(result["returncode"], 0, f"{step} CLI exit code")


def _expect_err(result, step):
    """RETURN_ERR: HAL status -1 and CLI exit code 1."""
    assert_equal(field(result["output"], "status"), -1, f"{step} status")
    assert_equal(result["returncode"], 1, f"{step} CLI exit code")


def _hal_reboot(raft_env, api, recovery, payload=None, timeout_seconds=None,
                reprovision=None):
    """Call an API that may reboot the DUT and wait for the backend to return.

    The profile's 'reboot_recovery' is extended to at least the defaults of
    configs.fwupgrade_settings.reboot_recovery, so long-running calls such as
    download_install / update_and_factoryreset (roughly ten minutes of download plus
    install) cannot exhaust a short recovery window while a valid operation is still
    running. A lost response is accepted only when the DUT boot id changed (see
    run_reboot); the HAL status is then not observable.
    """
    return run_reboot(COMPONENT, raft_env, f"fwupgrade_hal_{api}", payload,
                      recovery=extended_recovery(recovery), reprovision=reprovision,
                      timeout_seconds=timeout_seconds)


def _expect_ok_or_rebooted(result, step):
    """RETURN_OK, unless the reboot swallowed the response (proven by run_reboot)."""
    if result["response_lost"]:
        emit("REBOOT", f"{step}: response lost to the reboot; DUT reboot and backend "
             "recovery verified", "complete")
    else:
        _expect_ok(result, step)


def _expect_reboot_ready(raft_env, expected):
    """reboot_ready returns RETURN_OK and the expected pValue (1 ready, 2 not ready)."""
    result = _hal(raft_env, "reboot_ready")
    _expect_ok(result, "reboot_ready")
    assert_equal(field(result["output"], "reboot_ready"), expected, "reboot_ready pValue")


# Linux-side verification (sheet column 'Verification / Validation')

def _cmd(*parts):
    """Join the non-empty command fragments with single spaces."""
    return " ".join(part for part in parts if part)


def _check(passed, name, detail):
    """Report one Linux-side assertion and fail the test when it does not hold."""
    emit("ASSERT", f"{name}: {detail}", "passed" if passed else "failed")
    assert passed, f"{name}: {detail}"


def _linux(raft_env, verify, step, command):
    """Run a shell command on the DUT; a non-zero exit code is returned, not raised."""
    result = raft_env.run_command_result(command, timeout=verify["command_timeout_seconds"])
    shown = " ".join(result["output"].split())[:300]
    emit("LINUX", f"{step}: {command} -> exit {result['returncode']}: {shown}")
    return result


def _url_host(url, what):
    host = urlsplit(url).hostname
    assert host, f"{what}: cannot extract a host name from '{url}'"
    return host


def _require_failures(raft_env, verify, what, checks):
    """Every (step, command, accepted_exit_codes) tool that can run must fail.

    accepted_exit_codes None means any non-zero exit code. A tool missing on the DUT
    (exit code 127) is skipped with a warning; at least one tool has to be usable.
    """
    usable = 0
    for step, command, codes in checks:
        code = _linux(raft_env, verify, step, command)["returncode"]
        if code == TOOL_NOT_FOUND:
            emit("LINUX", f"{step}: tool not available on the DUT, skipped", "warning")
            continue
        usable += 1
        failed = code != 0 if codes is None else code in codes
        _check(failed, f"{what} ({step})", f"exit code {code}, expected "
               f"{'non-zero' if codes is None else 'one of ' + str(codes)}")
    assert usable, f"{what}: none of the verification tools is available on the DUT"


def _verify_hostname_unresolvable(raft_env, verify, url):
    """Rows 5-6: nslookup / host / ping of the host name must all fail."""
    if not verify["enabled"]:
        return
    host = shlex.quote(_url_host(url, "hostname resolution"))
    _require_failures(raft_env, verify, "host name must not resolve", [
        ("nslookup", f"nslookup {host}", None),
        ("host", f"host {host}", None),
        ("ping", f"ping -c {verify['ping_count']} -W {verify['net_timeout_seconds']} {host}",
         None),
    ])


def _verify_server_unreachable(raft_env, verify, url):
    """Rows 7-8: ping, nc -vz <ip> 80 / 443 and curl -I <url> must all fail."""
    if not verify["enabled"]:
        return
    host = shlex.quote(_url_host(url, "server reachability"))
    wait = verify["net_timeout_seconds"]
    max_time = max(wait, verify["command_timeout_seconds"] - 5)
    _require_failures(raft_env, verify, "server must be unreachable", [
        ("ping", f"ping -c {verify['ping_count']} -W {wait} {host}", None),
        ("nc 80", f"nc -vz -w {wait} {host} 80", None),
        ("nc 443", f"nc -vz -w {wait} {host} 443", None),
        ("curl -I", _cmd("curl -I -sS", f"--connect-timeout {wait}", f"--max-time {max_time}",
                         verify["curl_options"], shlex.quote(url)),
         CURL_UNREACHABLE_EXIT_CODES),
    ])


def _verify_file_absent_on_server(raft_env, verify, url):
    """Rows 9-10: curl -I reports HTTP 404 and wget of the URL fails."""
    if not verify["enabled"]:
        return
    quoted = shlex.quote(url)
    wait = verify["net_timeout_seconds"]
    max_time = max(wait, verify["command_timeout_seconds"] - 5)
    usable = 0

    result = _linux(raft_env, verify, "curl -I", _cmd(
        "curl -s -I -o /dev/null -w '%{http_code}'", f"--connect-timeout {wait}",
        f"--max-time {max_time}", verify["curl_options"], quoted))
    if result["returncode"] == TOOL_NOT_FOUND:
        emit("LINUX", "curl: tool not available on the DUT, skipped", "warning")
    else:
        usable += 1
        match = re.search(r"(\d{3})\s*$", result["output"])
        code = match.group(1) if match else result["output"].strip()
        _check(code == FILE_NOT_FOUND_HTTP_CODE, "firmware file absent (curl -I)",
               f"HTTP status '{code}', expected {FILE_NOT_FOUND_HTTP_CODE}")

    result = _linux(raft_env, verify, "wget", _cmd(
        "wget -q -O /dev/null", f"-T {wait}", verify["wget_options"], quoted))
    if result["returncode"] == TOOL_NOT_FOUND:
        emit("LINUX", "wget: tool not available on the DUT, skipped", "warning")
    else:
        usable += 1
        _check(result["returncode"] != 0, "firmware file absent (wget)",
               f"exit code {result['returncode']}, expected non-zero")
    assert usable, "firmware file absent: neither curl nor wget is available on the DUT"


def _read_linux_file(raft_env, verify, step, path):
    """cat a file on the DUT (must succeed) and return its stripped content."""
    result = _linux(raft_env, verify, step, f"cat {shlex.quote(path)}")
    _check(result["returncode"] == 0, f"{step} readable",
           f"cat {path} exited with {result['returncode']}")
    return result["output"].strip()


def _snapshot_version(raft_env, verify):
    """Running firmware version (None when Linux verification is disabled)."""
    if not verify["enabled"]:
        return None
    version = _read_linux_file(raft_env, verify, "version before", verify["version_file"])
    _check(bool(version), "version before", f"{verify['version_file']} is not empty")
    return version


def _verify_version_unchanged(raft_env, verify, before):
    """Rows 15-16: the running version must be identical after the rejected download."""
    if before is None:
        return
    after = _read_linux_file(raft_env, verify, "version after", verify["version_file"])
    assert_equal(after, before, f"{verify['version_file']} content unchanged")


def _verify_version_after_install(raft_env, verify, before):
    """Row 32: report the version after download_install; match it when configured."""
    if before is None:
        return
    after = _read_linux_file(raft_env, verify, "version after", verify["version_file"])
    emit("VERSION", f"before={before!r} after={after!r}")
    _check(bool(after), "version after install", f"{verify['version_file']} is not empty")
    expected = verify["expected_version_after_install"]
    if expected:
        _check(expected in after, "installed version", f"expected {expected!r} in {after!r}")


def _snapshot_uptime(raft_env, verify, step):
    """First field of /proc/uptime in seconds (None when verification is disabled)."""
    if not verify["enabled"]:
        return None
    text = _read_linux_file(raft_env, verify, step, "/proc/uptime")
    match = re.match(r"\d+(?:\.\d+)?", text)
    _check(match is not None, f"{step} parse", f"unexpected /proc/uptime content {text!r}")
    return float(match.group(0))


def _verify_uptime_restarted(before, after, elapsed):
    """Rows 27-28: uptime must be lower than it would be had the DUT not rebooted."""
    if before is None or after is None:
        return
    ceiling = before + elapsed - REBOOT_UPTIME_MARGIN_SECONDS
    _check(after < ceiling, "uptime restarted by the reboot",
           f"uptime before={before:.1f}s, after={after:.1f}s "
           f"(without a reboot it would be ~{before + elapsed:.1f}s)")


def _create_reset_marker(raft_env, verify):
    """Row 31: create the marker file with the test content; True when it was created."""
    if not verify["enabled"]:
        return False
    path = shlex.quote(verify["factory_reset_marker"])
    content = verify["factory_reset_marker_content"]
    result = _linux(raft_env, verify, "create marker",
                    f"touch {path} && echo {shlex.quote(content)} > {path}")
    _check(result["returncode"] == 0, "marker created",
           f"exit code {result['returncode']} for {verify['factory_reset_marker']}")
    result = _linux(raft_env, verify, "read marker", f"cat {path}")
    _check(result["returncode"] == 0 and content in result["output"], "marker content",
           f"expected {content!r} in {result['output'].strip()!r}")
    return True


def _verify_reset_marker_removed(raft_env, verify):
    """Row 31: after the factory reset ls -l and cat of the marker must both fail."""
    path = shlex.quote(verify["factory_reset_marker"])
    for step, command in (("ls -l", f"ls -l {path}"), ("cat", f"cat {path}")):
        code = _linux(raft_env, verify, f"marker {step}", command)["returncode"]
        _check(code != 0, f"marker removed by the factory reset ({step})",
               f"exit code {code}, expected non-zero for {verify['factory_reset_marker']}")


def _remove_reset_marker(raft_env, verify):
    """Best-effort clean-up of the marker (the DUT may be unreachable after a failure)."""
    try:
        raft_env.run_command_result(f"rm -f {shlex.quote(verify['factory_reset_marker'])}",
                                    timeout=verify["command_timeout_seconds"])
    except RuntimeError as exc:
        emit("LINUX", f"marker clean-up failed: {exc}", "warning")


def _configure_download(raft_env, url, filename, interface):
    """Steps 1-2 of every scenario: store URL/filename and interface, read them back."""
    _expect_ok(_hal(raft_env, "set_download_url", _json(url=url, filename=filename)),
               "set_download_url")
    result = _hal(raft_env, "get_download_url")
    _expect_ok(result, "get_download_url")
    assert_equal(text_field(result["output"], "url"), url, "get_download_url url")
    assert_equal(text_field(result["output"], "filename"), filename,
                 "get_download_url filename")

    _expect_ok(_hal(raft_env, "set_download_interface", _json(interface=interface)),
               "set_download_interface")
    result = _hal(raft_env, "get_download_interface")
    _expect_ok(result, "get_download_interface")
    assert_equal(field(result["output"], "interface"), interface,
                 "get_download_interface interface")


def _download(raft_env, timing):
    """download: starts the download (the call may block for a while).

    The result is unanswered when the CLI's wait expires while the HAL is still
    downloading; see _expect_download_started / _require_response_timeout.
    """
    return _hal(raft_env, "download", timeout_seconds=timing["download_call_timeout_seconds"])


def _require_response_timeout(result, what):
    """An unanswered original call must be a CLI response timeout (strict).

    Only "VL exchange: ...timed out" proves the request was sent and the HAL call is
    still running. A "VL request" failure or a connect failure may mean it never reached
    the HAL, so it fails here (the retry tolerance is for read-only polls only).
    """
    assert request_timed_out(result), (
        f"{what} was not answered and the CLI did not report a response timeout "
        f"(exit={result.get('returncode')}); the request may not have reached the HAL: "
        f"{result['output'].strip()[:200]!r}")
    emit("DOWNLOAD", f"{what}: response timed out, the download continues on the DUT",
         "waiting")


def _expect_download_started(result, step):
    """download accepted: RETURN_OK, or a response timeout while the HAL keeps downloading."""
    if answered(result):
        _expect_ok(result, step)
    else:
        _require_response_timeout(result, step)


def _poll_download_status(raft_env, timing, deadline):
    """One get_download_status poll; return the value, or None to poll again.

    The poll is read-only, so when the CLI times out waiting for the request-header ACK
    ("VL request: ...timed out") or the response ("VL exchange: ...timed out") because
    the dispatcher is still busy with a download, it is retried by the caller until its
    own deadline. Any other unanswered outcome (e.g. connect failure) fails.
    """
    remaining = int(deadline - time.monotonic())
    budget = max(MIN_POLL_BUDGET_SECONDS,
                 min(timing["download_call_timeout_seconds"], remaining))
    result = _hal(raft_env, "get_download_status", timeout_seconds=budget)
    if answered(result):
        _expect_ok(result, "get_download_status")
        return field(result["output"], "download_status")
    assert result.get("returncode") == 1 and POLL_TIMEOUT_OUTPUT.search(result["output"]), (
        f"get_download_status was not answered (exit={result.get('returncode')}) and the "
        f"CLI did not report a request/response timeout: {result['output'].strip()[:200]!r}")
    emit("DOWNLOAD", "download still running (status poll queued behind it); waiting",
         "waiting")
    return None


def _wait_for_completion(raft_env, timing):
    """Poll get_download_status until 100; return (samples, elapsed seconds).

    Values may only move forward within 0..99 (error codes fail the test).
    """
    started = time.monotonic()
    deadline = started + timing["completion_timeout_seconds"]
    samples = []
    while True:
        value = _poll_download_status(raft_env, timing, deadline)
        if value is None:
            # The poll waited behind the running download; check the deadline, poll again.
            assert time.monotonic() < deadline, (
                f"Download/install did not complete within "
                f"{timing['completion_timeout_seconds']}s; observed {samples}")
            continue
        previous = samples[-1] if samples else None
        emit("PROGRESS", f"download_status={value}")
        if value == DOWNLOAD_COMPLETE:
            samples.append(value)
            return samples, time.monotonic() - started
        assert 0 <= value <= 99, \
            f"Download/install failed with status {value}; observed {samples}"
        assert previous is None or value >= previous, \
            f"Download status went backwards: {previous} -> {value}"
        if value != previous:
            samples.append(value)
        assert time.monotonic() < deadline, (
            f"Download/install did not complete within "
            f"{timing['completion_timeout_seconds']}s; observed {samples}")
        time.sleep(timing["poll_interval_seconds"])


def _wait_for_terminal_status(raft_env, timing, timeout_key):
    """Poll get_download_status until it leaves 0..99; return (final value, samples)."""
    deadline = time.monotonic() + timing[timeout_key]
    samples = []
    while True:
        value = _poll_download_status(raft_env, timing, deadline)
        if value is None:
            assert time.monotonic() < deadline, (
                f"download_status did not reach a final value within "
                f"{timing[timeout_key]}s; observed {samples}")
            continue
        emit("PROGRESS", f"download_status={value}")
        if value < 0 or value >= DOWNLOAD_COMPLETE:
            return value, samples
        if not samples or samples[-1] != value:
            samples.append(value)
        assert time.monotonic() < deadline, (
            f"download_status did not reach a final value within {timing[timeout_key]}s; "
            f"observed {samples}")
        time.sleep(timing["poll_interval_seconds"])


def _wait_for_in_progress(raft_env, timing):
    """Poll get_download_status until an in-progress value (1..99) is seen; return it."""
    deadline = time.monotonic() + timing["in_progress_timeout_seconds"]
    interval = min(timing["poll_interval_seconds"], 0.5)
    while True:
        value = _poll_download_status(raft_env, timing, deadline)
        if value is None:
            assert time.monotonic() < deadline, (
                f"download did not report an in-progress status within "
                f"{timing['in_progress_timeout_seconds']}s")
            continue
        emit("PROGRESS", f"download_status={value}")
        if 1 <= value <= 99:
            return value
        assert value == 0, (
            f"download finished/failed (status {value}) before an in-progress status "
            f"could be observed; use a larger image or a slower server")
        assert time.monotonic() < deadline, (
            f"download did not report an in-progress status within "
            f"{timing['in_progress_timeout_seconds']}s")
        time.sleep(interval)


def _start_background_download(raft_env, timing):
    """Run download() in a thread so the test can act while it is still active.

    Returns (thread, holder); holder gets 'result' or 'error' when the call ends.
    """
    holder = {}

    def target():
        try:
            holder["result"] = _download(raft_env, timing)
        except Exception as exc:  # re-raised by _finish_background_download
            holder["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, holder


def _finish_background_download(thread, holder, timing):
    """Wait for the first download() call and require RETURN_OK."""
    thread.join(timeout=timing["download_call_timeout_seconds"])
    assert not thread.is_alive(), "first download() call did not return in time"
    if "error" in holder:
        raise holder["error"]
    _expect_download_started(holder["result"], "first download")


def _settle_background_download(raft_env, thread, holder, timing, best_effort):
    """Join the background download() and wait until the HAL reports 100.

    Runs from a 'finally' block so a failed assertion cannot leave the HAL downloading
    and disturb later tests. With best_effort=True (the test body already failed) a
    secondary error is only reported, so it does not mask the original failure.
    Returns the observed status samples (None when best_effort swallowed an error).
    """
    try:
        _finish_background_download(thread, holder, timing)
        samples, _ = _wait_for_completion(raft_env, timing)
        return samples
    except Exception as exc:
        if not best_effort:
            raise
        emit("CLEANUP", f"waiting for the background download failed: {exc}", "warning")
        return None


def _upgrade_via_interface(raft_env, params, timing, interface):
    """Successful firmware upgrade through the given interface (rows 1-2)."""
    _configure_download(raft_env, params["url"], params["filename"], interface)
    _expect_download_started(_download(raft_env, timing), "download")
    samples, elapsed = _wait_for_completion(raft_env, timing)
    progress = [value for value in samples if 1 <= value <= 99]
    emit("DURATION", f"download+install took {elapsed:.1f}s; "
                     f"intermediate progress={progress}; final={samples[-1]}")
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")


def _run_failure_scenario(raft_env, timing, scenario, interface, expected_status,
                          timeout_key="failure_status_timeout_seconds",
                          before=None, after=None):
    """Rows 3-22: the download must end with the expected error status.

    The download() call itself may return RETURN_OK or RETURN_ERR (the sheet only
    defines the resulting download_status); its result is reported, not asserted.
    before() runs first and its return value is passed to after(state) at the end
    (Linux-side verification hooks).
    """
    state = before() if before else None
    _configure_download(raft_env, scenario["url"], scenario["filename"], interface)
    result = _download(raft_env, timing)
    if answered(result):
        emit("DOWNLOAD_CALL", f"download status={field(result['output'], 'status')}; "
                              f"CLI exit code={result['returncode']}")
    else:
        _require_response_timeout(result, "download")
    final, samples = _wait_for_terminal_status(raft_env, timing, timeout_key)
    emit("RESULT", f"final download_status={final}; observed before it={samples}")
    assert_equal(final, expected_status, "final download_status")
    if after:
        after(state)


# framework.core.core skips a test when the hal_case "api" (or a requires_apis name) is
# not listed by the deployed VL, so L2 rows must name real HAL APIs there. The scenario
# label is kept as extra hal_case metadata (reports only).
_CONFIGURE_APIS = ("fwupgrade_hal_set_download_url", "fwupgrade_hal_set_download_interface")
_DOWNLOAD_APIS = _CONFIGURE_APIS + ("fwupgrade_hal_download",
                                    "fwupgrade_hal_get_download_status")
_SCENARIO_APIS = {
    "reboot_ready_after_download": _DOWNLOAD_APIS + ("fwupgrade_hal_reboot_ready",),
    "reboot_ready_during_download": _DOWNLOAD_APIS + ("fwupgrade_hal_reboot_ready",),
    "activate_upgraded_firmware": _DOWNLOAD_APIS + ("fwupgrade_hal_reboot_ready",
                                                    "fwupgrade_hal_download_reboot_now"),
    "repeated_reboot_requests": _DOWNLOAD_APIS + ("fwupgrade_hal_reboot_ready",
                                                  "fwupgrade_hal_download_reboot_now"),
    "update_and_factoryreset": _CONFIGURE_APIS + ("fwupgrade_hal_update_and_factoryreset",),
    "download_install": ("fwupgrade_hal_download_install",),
}
# The API each scenario primarily exercises (hal_case api, used for --api selection).
_PRIMARY_API = {
    "invalid_url_format": "fwupgrade_hal_set_download_url",
    "reboot_ready_after_download": "fwupgrade_hal_reboot_ready",
    "reboot_ready_during_download": "fwupgrade_hal_reboot_ready",
    "activate_upgraded_firmware": "fwupgrade_hal_download_reboot_now",
    "repeated_reboot_requests": "fwupgrade_hal_download_reboot_now",
    "update_and_factoryreset": "fwupgrade_hal_update_and_factoryreset",
    "download_install": "fwupgrade_hal_download_install",
}


def _rows(rows, scenario, case_type):
    api = _PRIMARY_API.get(scenario, "fwupgrade_hal_download")
    required = _SCENARIO_APIS.get(scenario, _DOWNLOAD_APIS)
    return [
        pytest.param(
            interface, id=f"row{row:02d}-{label}",
            marks=[pytest.mark.hal_case(api=api, case_type=case_type, case_id=1,
                                        scenario=f"{scenario}_{label}"),
                   pytest.mark.requires_apis(*required)])
        for row, label, interface in rows
    ]


def _interface_rows(first_row, scenario, case_type):
    """Parameters for Excel rows first_row (WAN) and first_row + 1 (erouter)."""
    return _rows(((first_row, "wan", WAN_INTERFACE),
                  (first_row + 1, "erouter", EROUTER_INTERFACE)), scenario, case_type)


def _single_row_both_interfaces(row, scenario, case_type):
    """Parameters (WAN, erouter) for a scenario that has a single Excel row."""
    return _rows(((row, "wan", WAN_INTERFACE), (row, "erouter", EROUTER_INTERFACE)),
                 scenario, case_type)


# Rows 1-2: successful upgrade

@pytest.mark.feature(name="upgrade_flow")
@pytest.mark.parametrize("interface", _interface_rows(1, "upgrade_via_interface", "valid"))
def test_01_fwupgrade_upgrade_through_interface(raft_env, valid_download_url, l2_timing,
                                                interface):
    """L2 TC1/TC2: successful firmware upgrade through WAN (0) / erouter (1)."""
    _upgrade_via_interface(raft_env, valid_download_url, l2_timing, interface)


# Rows 3-22: download failures (download_status 400..407 / 500)

@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(3, "invalid_url_format", "invalid"))
def test_03_fwupgrade_invalid_url_format(raft_env, scenario_input, l2_timing, interface):
    """L2 TC3/TC4: URL with an invalid format -> download_status 400."""
    _run_failure_scenario(raft_env, l2_timing, scenario_input("invalid_url_format"),
                          interface, 400)


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface",
                         _interface_rows(5, "hostname_resolution_failure", "invalid"))
def test_05_fwupgrade_hostname_resolution_failure(raft_env, scenario_input, l2_timing,
                                                  linux_verify, interface):
    """L2 TC5/TC6: host name cannot be resolved -> download_status 400.

    Linux check: nslookup / host / ping of the host name must all fail on the DUT.
    """
    scenario = scenario_input("hostname_resolution_failure")
    _run_failure_scenario(
        raft_env, l2_timing, scenario, interface, 400,
        before=lambda: _verify_hostname_unresolvable(raft_env, linux_verify, scenario["url"]))


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(7, "http_server_unreachable", "invalid"))
def test_07_fwupgrade_http_server_unreachable(raft_env, scenario_input, l2_timing,
                                              linux_verify, interface):
    """L2 TC7/TC8: HTTP server cannot be reached -> download_status 401.

    Linux check: ping, nc -vz <ip> 80 / 443 and curl -I <url> must all fail on the DUT.
    """
    scenario = scenario_input("http_server_unreachable")
    _run_failure_scenario(
        raft_env, l2_timing, scenario, interface, 401,
        before=lambda: _verify_server_unreachable(raft_env, linux_verify, scenario["url"]))


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(9, "firmware_file_absent", "invalid"))
def test_09_fwupgrade_firmware_file_absent(raft_env, scenario_input, l2_timing,
                                           linux_verify, interface):
    """L2 TC9/TC10: firmware file does not exist on the server -> download_status 402.

    Linux check: curl -I <url> reports HTTP 404 and wget <url> fails on the DUT.
    """
    scenario = scenario_input("firmware_file_absent")
    _run_failure_scenario(
        raft_env, l2_timing, scenario, interface, 402,
        before=lambda: _verify_file_absent_on_server(
            raft_env, linux_verify, scenario["url"].rstrip("/") + "/" + scenario["filename"]))


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(11, "hw_type_mismatch", "invalid"))
def test_11_fwupgrade_hw_type_mismatch(raft_env, scenario_input, l2_timing, interface):
    """L2 TC11/TC12: image built for another hardware type -> download_status 403."""
    _run_failure_scenario(raft_env, l2_timing, scenario_input("hw_type_mismatch"),
                          interface, 403)


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(13, "hw_mask_mismatch", "invalid"))
def test_13_fwupgrade_hw_mask_mismatch(raft_env, scenario_input, l2_timing, interface):
    """L2 TC13/TC14: image with a mismatching hardware mask -> download_status 404."""
    _run_failure_scenario(raft_env, l2_timing, scenario_input("hw_mask_mismatch"),
                          interface, 404)


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(15, "firmware_downgrade", "invalid"))
def test_15_fwupgrade_firmware_downgrade(raft_env, scenario_input, l2_timing, linux_verify,
                                         interface):
    """L2 TC15/TC16: image with a lower revision than the running one -> 405.

    Linux check: the content of the version file (cat /version.txt) is unchanged.
    """
    _run_failure_scenario(
        raft_env, l2_timing, scenario_input("firmware_downgrade"), interface, 405,
        before=lambda: _snapshot_version(raft_env, linux_verify),
        after=lambda before: _verify_version_unchanged(raft_env, linux_verify, before))


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(17, "corrupted_image_header", "invalid"))
def test_17_fwupgrade_corrupted_image_header(raft_env, scenario_input, l2_timing, interface):
    """L2 TC17/TC18: image with a corrupted header -> download_status 406."""
    _run_failure_scenario(raft_env, l2_timing, scenario_input("corrupted_image_header"),
                          interface, 406)


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(19, "invalid_cvc_signature", "invalid"))
def test_19_fwupgrade_invalid_cvc_signature(raft_env, scenario_input, l2_timing, interface):
    """L2 TC19/TC20: image with an invalid CVC signature -> download_status 407."""
    _run_failure_scenario(raft_env, l2_timing, scenario_input("invalid_cvc_signature"),
                          interface, 407)


@pytest.mark.feature(name="download_failure")
@pytest.mark.parametrize("interface", _interface_rows(21, "network_interruption", "invalid"))
def test_21_fwupgrade_network_interruption(raft_env, scenario_input, l2_timing, interface):
    """L2 TC21/TC22: network interrupted during a valid download -> download_status 500.

    The interruption must be produced by the lab setup (e.g. a server that drops the
    connection part-way); the test waits up to completion_timeout_seconds.
    """
    _run_failure_scenario(raft_env, l2_timing, scenario_input("network_interruption"),
                          interface, 500, timeout_key="completion_timeout_seconds")


# Rows 23-26: reboot readiness

@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize("interface", _interface_rows(23, "reboot_ready_after_download", "valid"))
def test_23_fwupgrade_reboot_ready_after_download(raft_env, valid_download_url, l2_timing,
                                                  interface):
    """L2 TC23/TC24: after the download completes (status 100) reboot_ready returns 1."""
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    _expect_download_started(_download(raft_env, l2_timing), "download")
    samples, _ = _wait_for_completion(raft_env, l2_timing)
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")
    _expect_reboot_ready(raft_env, REBOOT_READY)


@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize("interface",
                         _interface_rows(25, "reboot_ready_during_download", "valid"))
def test_25_fwupgrade_reboot_ready_during_download(raft_env, valid_download_url, l2_timing,
                                                   interface):
    """L2 TC25/TC26: while the download is active (status 1..99) reboot_ready returns 2."""
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    thread, holder = _start_background_download(raft_env, l2_timing)
    body_failed = True
    try:
        progress = _wait_for_in_progress(raft_env, l2_timing)
        emit("PROGRESS", f"download active at {progress}%")
        _expect_reboot_ready(raft_env, REBOOT_NOT_READY)
        body_failed = False
    finally:
        # Also after an assertion failure: let the HAL finish before the next test.
        samples = _settle_background_download(raft_env, thread, holder, l2_timing,
                                              best_effort=body_failed)
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")


# Rows 27-30: reboot into the new firmware (recovery wait after download_reboot_now)

@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize("interface",
                         _interface_rows(27, "activate_upgraded_firmware", "valid"))
def test_27_fwupgrade_activate_upgraded_firmware(raft_env, valid_download_url, l2_timing,
                                                 reboot_recovery, linux_verify, interface):
    """L2 TC27/TC28: download -> reboot_ready (1) -> download_reboot_now returns RETURN_OK.

    Linux check: /proc/uptime before and after download_reboot_now proves that the DUT
    restarted; the duration of the reboot including recovery is reported (DURATION).
    """
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    _expect_download_started(_download(raft_env, l2_timing), "download")
    samples, _ = _wait_for_completion(raft_env, l2_timing)
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")
    _expect_reboot_ready(raft_env, REBOOT_READY)
    uptime_before = _snapshot_uptime(raft_env, linux_verify, "uptime before")
    started = time.monotonic()
    _expect_ok_or_rebooted(_hal_reboot(raft_env, "download_reboot_now", reboot_recovery),
                           "download_reboot_now")
    elapsed = time.monotonic() - started
    emit("DURATION", f"download_reboot_now + recovery took {elapsed:.1f}s")
    uptime_after = _snapshot_uptime(raft_env, linux_verify, "uptime after")
    _verify_uptime_restarted(uptime_before, uptime_after, elapsed)


@pytest.mark.feature(name="reboot")
@pytest.mark.parametrize("interface", _interface_rows(29, "repeated_reboot_requests", "valid"))
def test_29_fwupgrade_repeated_reboot_requests(raft_env, valid_download_url, l2_timing,
                                               reboot_recovery, interface):
    """L2 TC29/TC30: first download_reboot_now returns RETURN_OK, the second RETURN_ERR."""
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    _expect_download_started(_download(raft_env, l2_timing), "download")
    samples, _ = _wait_for_completion(raft_env, l2_timing)
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")
    _expect_reboot_ready(raft_env, REBOOT_READY)
    _expect_ok_or_rebooted(_hal_reboot(raft_env, "download_reboot_now", reboot_recovery),
                           "download_reboot_now")
    _expect_err(_hal(raft_env, "download_reboot_now"), "second download_reboot_now")


# Rows 31-32: factory reset and download_install

@pytest.mark.feature(name="factory_reset")
@pytest.mark.parametrize("interface",
                         _single_row_both_interfaces(31, "update_and_factoryreset", "valid"))
def test_31_fwupgrade_update_and_factoryreset(raft_env, valid_download_url, l2_timing,
                                              reboot_recovery, factory_reset_recovery,
                                              linux_verify, interface):
    """L2 TC31: update_and_factoryreset returns RETURN_OK.

    Linux checks: a marker file (touch + echo) is created before the call; afterwards
    ls -l and cat of it must fail (removed by the factory reset). The duration of the
    reset including recovery is reported (DURATION). The call waits for the DUT/backend to
    recover and runs the factory_reset_recovery reprovisioning hooks before it returns.
    """
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    marker_created = _create_reset_marker(raft_env, linux_verify)
    try:
        started = time.monotonic()
        _expect_ok_or_rebooted(
            _hal_reboot(raft_env, "update_and_factoryreset", reboot_recovery,
                        reprovision=factory_reset_recovery,
                        timeout_seconds=l2_timing["download_call_timeout_seconds"]),
            "update_and_factoryreset")
        emit("DURATION", f"update_and_factoryreset + recovery took "
                         f"{time.monotonic() - started:.1f}s")
        if marker_created:
            _verify_reset_marker_removed(raft_env, linux_verify)
    finally:
        if marker_created:
            _remove_reset_marker(raft_env, linux_verify)


@pytest.mark.feature(name="download_install")
@pytest.mark.parametrize("interface",
                         _single_row_both_interfaces(32, "download_install", "valid"))
def test_32_fwupgrade_download_install(raft_env, install_url, l2_timing, reboot_recovery,
                                       linux_verify, interface):
    """L2 TC32: download_install with a valid URL returns RETURN_OK.

    Linux check: cat /version.txt after the install (compared with the version before and,
    when 'expected_version_after_install' is set, with the expected version).
    """
    version_before = _snapshot_version(raft_env, linux_verify)
    _expect_ok(_hal(raft_env, "set_download_interface", _json(interface=interface)),
               "set_download_interface")
    started = time.monotonic()
    _expect_ok_or_rebooted(
        _hal_reboot(raft_env, "download_install", reboot_recovery,
                    _json(url=install_url),
                    timeout_seconds=l2_timing["download_call_timeout_seconds"]),
        "download_install")
    emit("DURATION", f"download_install + recovery took {time.monotonic() - started:.1f}s")
    _verify_version_after_install(raft_env, linux_verify, version_before)


# Rows 33-34: concurrent download

@pytest.mark.feature(name="concurrency")
@pytest.mark.parametrize("interface", _interface_rows(33, "concurrent_download", "invalid"))
def test_33_fwupgrade_concurrent_download(raft_env, valid_download_url, l2_timing, interface):
    """L2 TC33/TC34: a second download while the first is active returns RETURN_ERR."""
    _configure_download(raft_env, valid_download_url["url"],
                        valid_download_url["filename"], interface)
    thread, holder = _start_background_download(raft_env, l2_timing)
    body_failed = True
    try:
        progress = _wait_for_in_progress(raft_env, l2_timing)
        emit("PROGRESS", f"first download active at {progress}%")
        _expect_err(_download(raft_env, l2_timing), "second download")
        body_failed = False
    finally:
        # Also after an assertion failure: let the HAL finish before the next test.
        samples = _settle_background_download(raft_env, thread, holder, l2_timing,
                                              best_effort=body_failed)
    assert_equal(samples[-1], DOWNLOAD_COMPLETE, "final download_status")
