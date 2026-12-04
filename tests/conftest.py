"""Bootstrap shared pytest support and discovered component extensions."""
from framework.core.configuration import configure, create_settings

_settings = configure(create_settings())
pytest_plugins = ["framework.core.core"] + [
    component.pytest_plugin for component in _settings.components.values()
    if component.pytest_plugin
]


def pytest_addoption(parser):
    """Register DUT-preparation options here, not in tests/L1/conftest.py.

    pytest only loads conftests on the initial paths (testpaths = tests) before
    it strictly parses the command line; tests/L1/conftest.py is imported later
    during collection, so options declared there are rejected as unrecognized
    unless a tests/L1 path is given explicitly.
    """
    parser.addoption(
        "--allow-dut-state-changes", action="store_true", default=False,
        help="Approve tests marked dut_write (state-changing) on a dedicated real DUT",
    )
    parser.addoption(
        "--service-stop-script", default=None, metavar="DUT_PATH",
        help="Run a pre-copied absolute DUT shell script (../utils/stop_dut_services.sh) "
             "with --stop through RAFT before L1 tests; omit to leave DUT services unchanged",
    )
