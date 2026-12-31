"""PLAT-1141: CLI parameters taking a user ID also accept a handle."""

import click
import httpx
import pytest
from click.testing import CliRunner

from fulcra_api.cli import commands, data_types, files, share
from fulcra_api.cli.utils import resolve_user_id
from fulcra_api.core import FulcraAPI

from .conftest import _decode_body, offline_client

ALICE = "4f7e3d16-62a2-4c70-9511-0aae86a3de44"
BOB = "642f37c8-67aa-4758-8cc9-9368b47dd766"
HANDLES = {"alice": ALICE, "bob": BOB}
SHARE_ID = "7d0c1f0e-3f43-4c39-8a55-3c4e7d5b9f10"

HEART_RATE = {
    "id": "HeartRate",
    "api_version": "v1",
    "name": "Heart Rate",
    "categories": [],
    "record_spec": {"type": "metric", "schema": {}},
    "fulcra_userid": ALICE,
}


class Server:
    """Answers handle lookups, and remembers them apart from other requests."""

    def __init__(self):
        self.lookups: list[dict] = []
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/user/v1/lookup":
            body = _decode_body(request)
            self.lookups.append(body)
            # Like the real one: ordered by user ID, leaving out the unknown.
            found = [
                {"fulcra_userid": HANDLES[h], "handle": h}
                for h in body["handles"]
                if h in HANDLES
            ]
            return httpx.Response(
                200, json=sorted(found, key=lambda u: u["fulcra_userid"])
            )
        self.requests.append(request)
        return httpx.Response(200, json=self.answer(request))

    def answer(self, request):
        path = request.url.path
        if path.startswith("/data/v1/catalog/"):
            return HEART_RATE
        if path == "/data/v1/catalog":
            return [HEART_RATE]
        if path == f"/user/v1/datashare/{SHARE_ID}":
            return {"permissions": [{"allowed_fulcra_userid": BOB}]}
        return {}


@pytest.fixture
def server():
    return Server()


@pytest.fixture
def client(server):
    client = offline_client(
        http_client=httpx.Client(transport=httpx.MockTransport(server))
    )
    client.get_fulcra_userid = lambda: "me"
    return client


# --- the callback -----------------------------------------------------------


def _resolve(client, value):
    ctx = click.Context(click.Command("c"), obj=client)
    return resolve_user_id(ctx, click.Option(["--user-id"]), value)


@pytest.mark.parametrize("value", [None, (), ALICE, (BOB, ALICE)])
def test_user_ids_are_passed_on_without_a_request(client, server, value):
    assert _resolve(client, value) == value
    assert server.lookups == []


@pytest.mark.parametrize("value", ["alice", "@alice", "@Alice", " ALICE "])
def test_handle_is_found_however_it_is_written(client, server, value):
    assert _resolve(client, value) == ALICE
    assert server.lookups == [{"fulcra_userids": [], "handles": ["alice"]}]


def test_several_are_looked_up_together_keeping_their_order(client, server):
    other = "00000000-1111-4222-8333-444444444444"
    assert _resolve(client, ("bob", other, "alice")) == (BOB, other, ALICE)
    assert server.lookups == [{"fulcra_userids": [], "handles": ["bob", "alice"]}]


def test_a_user_given_twice_is_passed_on_once(client, server):
    assert _resolve(client, ("alice", ALICE, "@Alice")) == (ALICE,)
    assert server.lookups[0]["handles"] == ["alice"]


def test_a_user_id_given_twice_is_passed_on_once(client, server):
    assert _resolve(client, (BOB, ALICE, BOB)) == (BOB, ALICE)
    assert server.lookups == []


@pytest.mark.parametrize("value", ["alcie", ("alice", "alcie")])
def test_unknown_handle_is_refused(client, value):
    with pytest.raises(
        click.BadParameter, match="no Fulcra user has the handle 'alcie'"
    ):
        _resolve(client, value)


def test_every_unknown_handle_is_named_once(client):
    with pytest.raises(
        click.BadParameter, match="no Fulcra user has these handles: 'alcie', 'bbo'$"
    ):
        _resolve(client, ("alcie", "alice", "bbo", "@Alcie"))


@pytest.mark.parametrize("value", ["", " ", "@", ("alice", "@")])
def test_blank_handle_is_refused_without_a_request(client, server, value):
    with pytest.raises(click.BadParameter, match="can't be empty"):
        _resolve(client, value)
    assert server.lookups == []


def test_failed_lookup_is_reported():
    transport = httpx.MockTransport(
        lambda request: httpx.Response(500, json={"detail": "boom"})
    )
    client = offline_client(http_client=httpx.Client(transport=transport))
    with pytest.raises(click.BadParameter, match="HTTP 500: boom"):
        _resolve(client, "alice")


def test_handle_needs_a_login():
    with pytest.raises(click.ClickException, match="fulcra auth login"):
        _resolve(FulcraAPI(), "alice")


# --- the commands -----------------------------------------------------------


@pytest.mark.parametrize("option", ["--user", "--user-id"])
@pytest.mark.parametrize(
    "command, args",
    [
        (commands.get_records, ["HeartRate", "1 day"]),
        (commands.catalog, []),
        (commands.data_updates, ["1 day"]),
        (data_types.get_schema, ["HeartRate", "--api-version", "v1"]),
        (files.file_list, ["/"]),
        (files.file_stat, ["/notes.md"]),
        (files.file_download, ["/notes.md", "-"]),
    ],
    ids=lambda v: v.name if isinstance(v, click.Command) else "",
)
def test_reading_another_users_data_by_handle(client, server, command, args, option):
    CliRunner().invoke(command, [*args, option, "alice"], obj=client)

    assert len(server.lookups) == 1
    assert server.requests, "nothing was requested"
    first = str(server.requests[0].url)
    assert ALICE in first
    assert "alice" not in first


def _body(server, method):
    [request] = [r for r in server.requests if r.method == method]
    return _decode_body(request)


@pytest.mark.parametrize("option", ["--to", "--user-id"])
def test_share_create_by_handle(client, server, option):
    result = CliRunner().invoke(
        share,
        ["create", "--name", "n", "--data-type", "HeartRate", "--no-validate"]
        + [option, "bob", option, "@alice"],
        obj=client,
    )

    assert result.exit_code == 0, result.output
    assert _body(server, "POST")["permissions"] == [
        {"allowed_fulcra_userid": ALICE},
        {"allowed_fulcra_userid": BOB},
    ]


def test_share_create_with_an_unknown_handle_shares_nothing(client, server):
    result = CliRunner().invoke(
        share,
        ["create", "--name", "n", "--data-type", "HeartRate", "--no-validate"]
        + ["--to", "alice", "--to", "alcie"],
        obj=client,
    )

    assert result.exit_code == 2
    assert "no Fulcra user has the handle 'alcie'" in result.output
    assert server.requests == []


def test_file_share_by_handle(client, server):
    result = CliRunner().invoke(
        files.file_share, ["/notes.md", "--to", "alice", "--to", BOB], obj=client
    )

    assert result.exit_code == 0, result.output
    assert _body(server, "POST")["permissions"] == [
        {"allowed_fulcra_userid": ALICE},
        {"allowed_fulcra_userid": BOB},
    ]


@pytest.mark.parametrize(
    "option, handle, user_ids",
    [
        ("--add-user", "alice", [ALICE, BOB]),
        ("--add-user-id", "alice", [ALICE, BOB]),
        ("--remove-user", "bob", []),
        ("--remove-user-id", "bob", []),
        ("--set-user", "alice", [ALICE]),
        ("--set-user-id", "alice", [ALICE]),
    ],
)
def test_share_update_by_handle(client, server, option, handle, user_ids):
    """Of a share with Bob."""
    result = CliRunner().invoke(share, ["update", SHARE_ID, option, handle], obj=client)

    assert result.exit_code == 0, result.output
    assert _body(server, "PUT") == {
        "permissions": [{"allowed_fulcra_userid": u} for u in user_ids]
    }


def test_shared_data_types_by_handle(client, server):
    result = CliRunner().invoke(
        share, ["shared-data-types", "alice", "1 week"], obj=client
    )

    assert result.exit_code == 0, result.output
    [request] = server.requests
    assert request.url.path == f"/user/v1/shared/{ALICE}/data_types"
