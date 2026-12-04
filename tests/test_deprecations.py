"""The deprecated API: still there, still working, and saying what replaces it.

`FulcraAPI`'s flat methods each became a method of one of its namespaces
(``fulcra.get_groups()`` is ``fulcra.groups.list()``), and the module
functions taking a client became methods of the client's namespaces too.
"""

import inspect
import re
import warnings

import pytest

from fulcra_api import connections, data_type_management, records
from fulcra_api.client import AsyncFulcraAPI, FulcraAPI
from fulcra_api.credentials import FulcraCredentials

from .conftest import capture_request, offline_client

REPLACEMENT = re.compile(r"use (\S+?)(?:\(\))? instead\.$")


def resolve(client, replacement: str):
    """`replacement` (e.g. "FulcraAPI.groups.list") on `client`."""
    target = client
    for part in replacement.removeprefix("FulcraAPI.").split("."):
        target = getattr(target, part)
    return target


def deprecated_methods():
    return [
        name
        for name, member in inspect.getmembers(FulcraAPI)
        if getattr(member, "__deprecated__", None)
    ]


def test_the_flat_methods_are_deprecated():
    names = deprecated_methods()
    assert len(names) == 60
    assert {"get_groups", "v1_catalog", "get_token", "get_cached_access_token"} <= set(
        names
    )
    # The data-access methods, the low-level requests and logging in aren't.
    for kept in (
        "metric_time_series",
        "sleep_agg_rows",
        "calendars",
        "data_updates",
        "fulcra_api",
        "create_data_type",
        "group_participant",
        "authorize",
    ):
        assert not getattr(getattr(FulcraAPI, kept), "__deprecated__", None), kept


@pytest.mark.parametrize("name", deprecated_methods())
def test_each_names_a_replacement_that_exists(name):
    method = getattr(FulcraAPI, name)
    message = method.__deprecated__
    assert message.startswith(f"FulcraAPI.{name}() is deprecated; ")
    replacement = REPLACEMENT.search(message).group(1)
    assert f"Use `{replacement}" in method.__doc__

    target = resolve(offline_client(), replacement)
    if not replacement.startswith("fulcra_credentials"):
        assert callable(target)


@pytest.mark.parametrize("name", deprecated_methods())
def test_async_client_has_the_replacement(name):
    """What a deprecated method points to is on both clients (logging in and
    the credentials aside, which are too)."""
    replacement = REPLACEMENT.search(getattr(FulcraAPI, name).__deprecated__).group(1)
    client = AsyncFulcraAPI(credentials=FulcraCredentials(access_token="t"))
    resolve(client, replacement)


def test_a_deprecated_method_warns_and_still_works():
    client = offline_client()
    captured = capture_request(client, b'{"userid": "me"}')

    with pytest.warns(DeprecationWarning, match=r"use FulcraAPI\.user\.info\(\)") as w:
        info = client.get_user_info()

    assert info == {"userid": "me"}
    assert captured["path"] == "/user/v1alpha1/info"
    # Attributed to the caller, so it shows where to change the code.
    assert w[0].filename == __file__


def test_the_replacement_doesnt_warn():
    client = offline_client()
    capture_request(client, b'{"userid": "me"}')
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert client.user.info() == {"userid": "me"}


@pytest.mark.parametrize(
    "function, replacement",
    [
        (records.get_records, "client.records.get()"),
        (records.record, "client.records.record()"),
        (data_type_management.create_data_type, "client.data_types.create()"),
        (data_type_management.archive_data_type, "client.data_types.archive()"),
        (data_type_management.restore_data_type, "client.data_types.restore()"),
        (data_type_management.add_fields, "client.data_types.add_fields()"),
        (connections.send_agent_message, "client.connections.send()"),
    ],
)
def test_module_functions_are_deprecated(function, replacement):
    assert function.__deprecated__.endswith(f"use {replacement} instead.")
    assert f"Use `{replacement}`" in function.__doc__


def test_module_function_warns_and_still_works():
    client = offline_client()
    capture_request(client, b"{}")
    with pytest.warns(DeprecationWarning, match=r"client\.data_types\.archive\(\)"):
        data_type_management.archive_data_type(client, "Event", "x")


def test_constructor_credential_arguments_are_deprecated():
    with pytest.warns(DeprecationWarning, match="credentials=FulcraCredentials"):
        client = FulcraAPI(access_token="t", refresh_token="r")
    assert client.fulcra_credentials.access_token == "t"
    assert client.fulcra_credentials.refresh_token == "r"

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        FulcraAPI(credentials=FulcraCredentials(access_token="t"))
