import dataclasses
import datetime
import types
from typing import Any, Callable

import httpx
import pytest

from fulcra_api.core import FulcraAPI
from fulcra_api.credentials import FulcraCredentials

from .harness import (
    ACCESS_TOKEN,
    FakeServer,
    Golden,
    describe_exception,
    describe_request,
    describe_value,
)

# "Now" for code that reads the clock to build a request.
FROZEN_NOW = datetime.datetime(2026, 7, 1, 12, 0, tzinfo=datetime.timezone.utc)


@dataclasses.dataclass
class Case:
    """One API call and the routes the fake server answers it with.

    `call` gets the client and returns the call's result. `setup` can adjust
    the client or the server first (e.g. expire the token).
    """

    name: str
    call: Callable[[FulcraAPI], Any]
    routes: list[tuple] = dataclasses.field(default_factory=list)
    setup: Callable[[FulcraAPI, FakeServer], None] | None = None

    def __str__(self):
        return self.name


def case_ids(cases):
    return [c.name for c in cases]


@pytest.fixture
def golden(request) -> Golden:
    return Golden(update=request.config.getoption("--update-golden"))


@pytest.fixture
def make_api():
    def make(server: FakeServer, credentials: FulcraCredentials | None = None):
        return FulcraAPI(
            # Explicit, so FULCRA_OIDC_* in the environment can't change the
            # recorded URLs.
            oidc_domain="fulcra.us.auth0.com",
            oidc_client_id="test-client-id",
            oidc_scope="openid offline_access",
            oidc_audience="https://api.fulcradynamics.com/",
            credentials=credentials
            or FulcraCredentials(
                access_token=ACCESS_TOKEN,
                access_token_expiration=datetime.datetime(
                    2100, 1, 1, tzinfo=datetime.timezone.utc
                ),
            ),
            http_client=httpx.Client(
                transport=httpx.MockTransport(server), follow_redirects=True
            ),
        )

    return make


@pytest.fixture
def run_case(make_api, golden, monkeypatch):
    """Run a `Case` and compare what it did with its golden file."""

    # Fixed randomness and clock, so requests are the same every run.
    monkeypatch.setattr(
        "fulcra_api.core.secrets.token_urlsafe",
        lambda n=32: "s" * 43,
    )

    class FrozenDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return FROZEN_NOW if tz else FROZEN_NOW.replace(tzinfo=None)

    monkeypatch.setattr(
        "fulcra_api.connections.datetime",
        types.SimpleNamespace(
            datetime=FrozenDatetime,
            timezone=datetime.timezone,
            timedelta=datetime.timedelta,
        ),
    )

    def run(case: Case):
        server = FakeServer()
        for route in case.routes:
            server.route(*route)
        api = make_api(server)
        if case.setup is not None:
            case.setup(api, server)
        outcome: dict[str, Any] = {}
        try:
            outcome["result"] = describe_value(case.call(api))
        except Exception as exc:  # recorded, not raised: it's the behavior
            outcome["raises"] = describe_exception(exc)
        outcome["requests"] = [
            describe_request(r, api.user_agent) for r in server.requests
        ]
        golden.check(case.name, outcome)

    return run
