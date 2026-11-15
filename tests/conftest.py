import pytest

from chartwalker import sandbox


@pytest.fixture(scope="session", autouse=True)
def leave_sandbox_clean(request):
    """Restore the golden snapshot after a run that touched the sandbox."""
    yield
    ran_sandbox = any(item.get_closest_marker("sandbox") for item in request.session.items)
    if ran_sandbox:
        sandbox.reset()
