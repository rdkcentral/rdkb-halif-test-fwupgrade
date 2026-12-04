"""L1 DUT preparation: optional stop-only service isolation via a DUT shell script."""
import os

import pytest

from framework.raft.execution import RaftEnvironment
from framework.misc.service_script import run_service_script

# --allow-dut-state-changes and --service-stop-script are registered in
# tests/conftest.py (the initial conftest) so pytest accepts them for any
# selection; this file only consumes them.


def pytest_collection_modifyitems(config, items):
    script = config.getoption("--service-stop-script")
    if script is not None and (not script.startswith("/") or "\0" in script):
        raise pytest.UsageError("--service-stop-script requires an absolute DUT path without NUL")
    if script is not None:
        from framework.core.core import level_of
        if not any(level_of(item) == "L1" for item in items):
            raise pytest.UsageError("--service-stop-script requires selected L1 tests")
    allow_writes = config.getoption("--allow-dut-state-changes")
    for item in items:
        if item.get_closest_marker("mock_contract") is not None:
            item.add_marker(pytest.mark.skip(
                reason="Mock-specific contract is not approved for real-DUT testing",
            ))
        elif item.get_closest_marker("dut_write") is not None and not allow_writes:
            item.add_marker(pytest.mark.skip(
                reason="Real-DUT write requires --allow-dut-state-changes",
            ))


@pytest.fixture(scope="session", autouse=True)
def prepare_l1_dut_services(request):
    error = getattr(request.config, "_l1_service_preparation_error", None)
    if error is not None:
        raise error
    if not getattr(request.config, "_l1_services_prepared", False):
        _prepare_l1_dut_services(request.config)


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_runtestloop(session):
    """Keep service preparation ahead of backend preparation and testcase logs."""
    from framework.core.core import component_of, level_of
    if (not session.config.option.collectonly and not session.testsfailed
            and any(level_of(item) == "L1" for item in session.items)):
        session.config._l1_transport_component = next(
            component_of(item) for item in session.items if level_of(item) == "L1"
        )
        try:
            _prepare_l1_dut_services(session.config)
        except (pytest.fail.Exception, pytest.skip.Exception) as error:
            session.config._l1_service_preparation_error = error
    yield


def _prepare_l1_dut_services(pytestconfig):
    """Run the DUT service-stop script once if requested; shared fixtures prepare backends."""
    config = os.environ.get("RAFT_CONFIG")
    if not config:
        pytest.skip("Set RAFT_CONFIG to enable RAFT DUT tests")
    if (
        hasattr(pytestconfig, "workerinput")
        or pytestconfig.getoption("numprocesses", default=0) not in (None, 0, "0")
    ):
        pytest.fail("DUT service preparation requires serial execution; use -n 0")
    terminal = pytestconfig.pluginmanager.getplugin("terminalreporter")

    def report(message):
        if terminal is not None:
            terminal.write_line(f"[DUT PREP] {message}")
        else:
            print(f"[DUT PREP] {message}", flush=True)

    if terminal is not None:
        terminal.write_line("")
        terminal.write_sep("=", "DUT preparation — before test execution")
    else:
        print("\n=== DUT preparation — before test execution ===", flush=True)
    script = pytestconfig.getoption("--service-stop-script")
    try:
        if script is None:
            report("SKIP    No --service-stop-script supplied; DUT services left unchanged")
        else:
            from framework.core.configuration import get_settings
            component = getattr(pytestconfig, "_l1_transport_component",
                                next(iter(get_settings().components)))
            run_service_script(RaftEnvironment(config, component), script, report)
    except Exception as error:
        report(f"FAILED  {error}")
        if terminal is not None:
            terminal.write_sep("=", "DUT preparation failed — tests blocked")
        if str(error).startswith("could not launch service-stop script"):
            consequence = "No DUT services were stopped"
        else:
            consequence = "Already-stopped services will NOT be restored"
        pytest.fail(
            f"L1 DUT service preparation failed; tests are blocked. "
            f"{consequence}: {error}",
            pytrace=False,
        )
    report("READY   Service preparation complete; shared backend preparation follows")
    pytestconfig._l1_services_prepared = True
    if terminal is not None:
        terminal.write_sep("=", "DUT preparation complete")
