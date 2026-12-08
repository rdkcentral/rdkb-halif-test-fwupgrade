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
"""FWUpgrade-owned defaults, registration and slow-case timing for the shared controller.

Discovered by framework.core.configuration.create_settings (configs/*_settings.py).
Environment overrides handled by make_component: FWUPGRADE_VL_DUT_CLI,
FWUPGRADE_VL_DUT_SERVER and FWUPGRADE_VL_SOCKET_PATH.

Timing section: extended wait periods for the slow firmware cases (download and reboot).

The shared CLI / framework limit a single call to 300 s (cli/vl_generic.h and
framework/raft/execution.py are generic and shared by other components, so they are not
changed). A real firmware download takes about 10 minutes and a reboot is slow as well,
so these cases wait longer by repeating bounded calls:

* the test script issues the download call itself, with the largest per-call budget;
* if the CLI gives up first, the dispatcher keeps running the HAL download, so the wait
  continues here by polling get_download_status (each poll queues behind the running
  download on the single-threaded dispatcher) until the download completes;
* reboot waits use the longer recovery window below (passed to execution.run_reboot).

Only timing values and the waiting loop live in the timing section. Edit the constants
to tune. Do not define names starting with ``pytest_`` in this module: discovery would
register it as a pytest plugin.
"""
import re
import time

from framework.core.configuration import make_component
from framework.raft.execution import MAX_COMMAND_TIMEOUT_SECONDS, run
from framework.reports.reporting import emit


def create_component(controller_root):
    return make_component(
        "fwupgrade", controller_root,
        selector="--fwupgrade-api",
        magic=0x464c5631,
        # fwupgrade_hal_get_download_status always returns status 0, so it is a safe
        # readiness probe on an unconfigured DUT (the URL/interface GETs return -1).
        readiness_api="fwupgrade_hal_get_download_status",
        # DUT packaging defaults apply: CLI /usr/bin/fwupgrade_cli, server
        # /usr/bin/fwupgrade_vl and socket /tmp/fwupgrade_vl-run.sock. Pass cli= only
        # if a DUT image installs the CLI under another name, or set the
        # FWUPGRADE_VL_DUT_CLI environment override.
        # sensitive_output maps an API name to the response fields that carry secrets
        # (or "*" for every field except status), e.g. {"<api>": ["value"]}. Those fields
        # are masked in events, console output and reports. No FWUpgrade API returns a
        # credential today; declare any that does (e.g. a vendor HAL) here.
        options={"sensitive_output": {}},
    )


# ---------------------------------------------------------------------------
# Slow-case timing (download / reboot)
# ---------------------------------------------------------------------------

# Per-call budget for the download call / each status poll. The shared limit is 300 s,
# so this is the largest value the generic code accepts.
DOWNLOAD_CALL_TIMEOUT_SECONDS = MAX_COMMAND_TIMEOUT_SECONDS
# Total time allowed for a download to finish (about 10 minutes expected, with margin).
DOWNLOAD_COMPLETION_TIMEOUT_SECONDS = 1200
# Pause between status polls when a poll was answered but the download is not finished.
DOWNLOAD_POLL_INTERVAL_SECONDS = 10
# Smallest per-call budget used for the last poll before the deadline.
MIN_POLL_BUDGET_SECONDS = 10

# Reboot recovery window (execution.run_reboot "recovery"): settle after the call, then
# poll until the backend answers. The timeout also covers a download/install still
# running when the call's own wait expired (download_install, update_and_factoryreset).
REBOOT_RECOVERY_SECONDS = {
    "settle_seconds": 30,
    "timeout_seconds": 1800,
    "poll_interval_seconds": 10,
}

_API_STATUS = re.compile(r"(?m)^status:[ \t]*(-?\d+)[ \t]*\r?$")
_DOWNLOAD_STATUS = re.compile(r"(?m)^download_status:[ \t]*(-?\d+)[ \t]*\r?$")
# perror("VL exchange") text when the CLI's --timeout expires while waiting for the
# response to a request that was already sent. Send failures (including a timeout
# awaiting the header ACK) are reported separately as "VL request: ..." and must never
# match, because the request may not have reached the dispatcher.
_EXCHANGE_TIMEOUT = re.compile(r"(?m)^VL exchange:.*timed out")
# Documented get_download_status values.
DOWNLOAD_COMPLETE = 100
DOWNLOAD_FAILED = {*range(400, 408), 500}


def reboot_recovery(profile_recovery=None):
    """Return reboot recovery settings for run_reboot, never shorter than this file's.

    profile_recovery is the optional 'reboot_recovery' profile section; its values are
    honoured only when they are longer than the extended defaults above.
    """
    merged = dict(REBOOT_RECOVERY_SECONDS)
    for key in ("settle_seconds", "timeout_seconds"):
        value = (profile_recovery or {}).get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            merged[key] = max(merged[key], value)
    value = (profile_recovery or {}).get("poll_interval_seconds")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        merged["poll_interval_seconds"] = value
    return merged


def answered(result):
    """True when the CLI returned a framed HAL response (an API status line exists)."""
    return _API_STATUS.search(result["output"]) is not None


def request_timed_out(result):
    """True only when the CLI sent the request and then timed out waiting for the reply.

    fwupgrade_vl_cli distinguishes the two transport failures by message and exit code 1:
    "Connect to VL: <reason>" and "VL request: <reason>" mean the request may never have
    reached the dispatcher (so nothing may be inferred about a download), while
    "VL exchange: ...timed out" means the request was sent and the CLI's own --timeout
    expired before the framed response arrived (the HAL call is still running on the
    single-threaded dispatcher). Only the latter justifies polling get_download_status.
    """
    if answered(result) or result.get("returncode") != 1:
        return False
    return _EXCHANGE_TIMEOUT.search(result["output"]) is not None


def wait_for_download_completion(component, raft_env, *,
                                 completion_timeout_seconds=DOWNLOAD_COMPLETION_TIMEOUT_SECONDS,
                                 call_timeout_seconds=DOWNLOAD_CALL_TIMEOUT_SECONDS,
                                 poll_interval_seconds=DOWNLOAD_POLL_INTERVAL_SECONDS):
    """Poll get_download_status until the download completes; return elapsed seconds.

    Used after the test's download call did not return in time. Each poll is one bounded
    CLI call; an unanswered poll (CLI wait expired while the dispatcher is still busy
    downloading) is simply repeated. Every poll, answered or not, is followed by
    poll_interval_seconds, so a CLI that fails immediately (e.g. the server socket
    disappeared) cannot spin. Raises AssertionError if the HAL reports a failure
    status or the download does not complete within completion_timeout_seconds.
    """
    started = time.monotonic()
    deadline = started + completion_timeout_seconds
    observed = []
    while True:
        remaining = int(deadline - time.monotonic())
        if remaining <= 0:
            raise AssertionError(
                f"download did not complete within {completion_timeout_seconds}s; "
                f"observed statuses {observed}")
        budget = min(call_timeout_seconds, max(MIN_POLL_BUDGET_SECONDS, remaining))
        result = run(component, raft_env, "fwupgrade_hal_get_download_status",
                     timeout_seconds=budget, infra_recovery=False)
        if answered(result):
            api_status = int(_API_STATUS.search(result["output"]).group(1))
            assert api_status == 0, f"get_download_status failed with status {api_status}"
            match = _DOWNLOAD_STATUS.search(result["output"])
            assert match, "get_download_status response has no download_status field"
            status = int(match.group(1))
            observed.append(status)
            if status == DOWNLOAD_COMPLETE:
                elapsed = time.monotonic() - started
                emit("DOWNLOAD", f"download completed after {elapsed:.0f}s of extra "
                     f"waiting; statuses {observed}", "complete")
                return elapsed
            assert status not in DOWNLOAD_FAILED, (
                f"download failed with status {status}; observed statuses {observed}")
        else:
            emit("DOWNLOAD", "download still running (status poll queued behind it); "
                 "waiting", "waiting")
        # Pause after unanswered polls too: an immediate CLI failure must not busy-loop.
        time.sleep(poll_interval_seconds)

