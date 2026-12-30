"""PLAT-1141: `fulcra profile` shows users' handles and sets your own."""

import json

import pytest
from click.testing import CliRunner

from fulcra_api.cli import cli
from fulcra_api.cli.profile import profile

from .conftest import capture_request, fake_backend, offline_client

ME = "4f7e3d16-62a2-4c70-9511-0aae86a3de44"
ALICE = "642f37c8-67aa-4758-8cc9-9368b47dd766"


def _run(client, *args):
    return CliRunner().invoke(profile, list(args), obj=client)


def test_profile_is_registered():
    assert cli.commands["profile"] is profile


# --- show -------------------------------------------------------------------


@pytest.mark.parametrize(
    "info, handle",
    [
        ({"userid": ME, "handle": "greg"}, "greg"),
        ({"userid": ME, "handle": None}, None),
        ({"userid": ME}, None),  # a server without handles
    ],
)
def test_show_without_a_user_is_your_own(info, handle):
    client = offline_client()
    fake_backend(client).routes = {("GET", "/user/v1alpha1/info"): info}

    result = _run(client, "show")

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"fulcra_userid": ME, "handle": handle}


@pytest.mark.parametrize("user", ["alice", "@alice", "@Alice", " alice "])
def test_show_by_handle(user):
    client = offline_client()
    found = {"fulcra_userid": ALICE, "handle": "alice"}
    sent = capture_request(client, json.dumps([found]).encode())

    result = _run(client, "show", user)

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == found
    assert sent["path"] == "/user/v1/lookup"
    assert sent["data"] == {"fulcra_userids": [], "handles": ["alice"]}


def test_show_by_user_id_without_a_handle():
    client = offline_client()
    found = {"fulcra_userid": ALICE, "handle": None}
    sent = capture_request(client, json.dumps([found]).encode())

    result = _run(client, "show", ALICE)

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == found
    assert sent["data"] == {"fulcra_userids": [ALICE], "handles": []}


def test_show_nobody():
    client = offline_client()
    capture_request(client, b"[]")

    result = _run(client, "show", "nobody")

    assert result.exit_code == 1
    assert "No Fulcra user found for 'nobody'" in result.output


def test_show_refuses_a_blank_user_rather_than_showing_your_own():
    result = _run(offline_client(), "show", "")
    assert result.exit_code == 2
    assert "can't be empty" in result.output
