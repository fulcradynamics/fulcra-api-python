import io
import json
import urllib.request
from email.message import Message
from urllib.error import HTTPError

import pytest
from click.testing import CliRunner

from fulcra_api.cli import cli
from fulcra_api.cli.webhooks import webhook

from .conftest import capture_request, offline_client


@pytest.mark.parametrize(
    "method,path",
    [
        ("get_webhooks", "/input/v1/webhook"),
        ("get_webhook_events", "/input/v1/webhook/events"),
    ],
)
def test_discovery(method, path):
    client = offline_client()
    captured = capture_request(client, b'[{"event":"record.write"}]')
    assert getattr(client, method)() == [{"event": "record.write"}]
    assert captured["path"] == path
    assert captured["method"] == "GET"


@pytest.mark.parametrize("secret", [None, "s" * 24])
def test_create_returns_effective_secret_without_mutating_body(secret):
    client = offline_client()
    captured = capture_request(client, b'{"id":"subscription"}')
    body = {"url": "https://example.com/events", "event": "record.write"}
    if secret is not None:
        body["secret"] = secret
    original = body.copy()
    result = client.create_webhook(body)
    assert captured["path"] == "/input/v1/webhook"
    assert captured["method"] == "POST"
    assert captured["data"] == {**body, "secret": result["secret"]}
    assert result["id"] == "subscription"
    assert 24 <= len(result["secret"]) <= 256
    if secret is not None:
        assert result["secret"] == secret
    else:
        assert client.create_webhook(body)["secret"] != result["secret"]
    assert body == original


@pytest.mark.parametrize("secret", ["", "s" * 23, "s" * 257])
def test_invalid_secret_never_reaches_transport(secret):
    client = offline_client()
    captured = capture_request(client)
    with pytest.raises(ValueError, match="24.*256"):
        client.create_webhook({"secret": secret})
    with pytest.raises(ValueError, match="24.*256"):
        client.update_webhook("subscription", {"secret": secret})
    assert captured == {}


@pytest.mark.parametrize(
    "body", [{"expires_at": None}, {"delivery_format": "mcp"}, {"secret": "s" * 24}]
)
def test_update_preserves_partial_body(body):
    client = offline_client()
    captured = capture_request(client, b'{"id":"subscription"}')
    assert client.update_webhook("subscription", body) == {"id": "subscription"}
    assert captured["path"] == "/input/v1/webhook/subscription"
    assert captured["method"] == "PATCH"
    assert captured["data"] == body


def test_delete_accepts_empty_response():
    client = offline_client()
    captured = capture_request(client, b"")
    assert client.delete_webhook("subscription") is None
    assert captured["method"] == "DELETE"
    assert captured["path"] == "/input/v1/webhook/subscription"


@pytest.mark.parametrize("operation", ["create", "update", "rotate"])
def test_write_follows_303_with_authenticated_get(monkeypatch, operation):
    client = offline_client()
    requests = []

    def urlopen(request):
        requests.append(request)
        if len(requests) == 1:
            headers = Message()
            headers["Location"] = "/input/v1/webhook/subscription"
            raise HTTPError(request.full_url, 303, "See Other", headers, io.BytesIO())
        return io.BytesIO(b'{"id":"subscription"}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    if operation == "create":
        result = client.create_webhook(
            {"url": "https://example.com", "event": "record.write"}
        )
    elif operation == "rotate":
        result = client.rotate_webhook_secret("subscription")
    else:
        result = client.update_webhook("subscription", {"expires_at": None})
    assert result["id"] == "subscription"
    assert [request.method for request in requests] == [
        "POST" if operation == "create" else "PATCH",
        "GET",
    ]
    assert requests[1].full_url.endswith("/input/v1/webhook/subscription")
    assert requests[1].get_header("Authorization") == "Bearer fake-token"
    assert requests[1].data is None


def test_group_has_only_approved_commands():
    assert set(webhook.commands) == {
        "list",
        "events",
        "create",
        "update",
        "rotate-secret",
        "delete",
    }
    assert cli.commands["webhook"] is webhook


@pytest.mark.parametrize(
    "command,expected",
    [
        ([], "webhook events"),
        (["events"], "do not pass the schema itself"),
        (["create"], "validation errors are shown by the CLI"),
        (["list"], "WEBHOOK_ID for update, rotate-secret or delete"),
        (["update"], "Omitted fields stay unchanged"),
        (["rotate-secret"], "Update the receiving endpoint"),
        (["delete"], "without a confirmation prompt"),
    ],
)
def test_help_guides_the_workflow_without_auth(command, expected):
    result = CliRunner().invoke(webhook, [*command, "--help"])
    assert result.exit_code == 0, result.output
    assert expected in " ".join(result.output.split())
    assert "record.write" not in result.output


@pytest.mark.parametrize("command", ["list", "events"])
def test_cli_discovery_is_json_lines(command):
    client = offline_client()
    capture_request(client, b'[{"id":"one"},{"id":"two"}]')
    result = CliRunner().invoke(webhook, [command], obj=client)
    assert result.exit_code == 0, result.output
    assert [json.loads(line) for line in result.output.splitlines()] == [
        {"id": "one"},
        {"id": "two"},
    ]


@pytest.mark.parametrize(
    "command",
    [
        ["create", "--url", "https://example.com", "--event", "record.write"],
        ["update", "subscription"],
    ],
)
@pytest.mark.parametrize("option", ["--expires-at", "--no-expires-at"])
def test_cli_does_not_expose_expiry(command, option):
    client = offline_client()
    captured = capture_request(client)
    help_result = CliRunner().invoke(webhook, [command[0], "--help"])
    assert help_result.exit_code == 0
    assert "expir" not in help_result.output
    result = CliRunner().invoke(webhook, [*command, option], obj=client)
    assert result.exit_code == 2
    assert "No such option" in result.output
    assert option in result.output
    assert captured == {}


def test_cli_create_options_and_secret():
    client = offline_client()
    captured = capture_request(client, b'{"id":"subscription"}')
    secret = "s" * 24
    result = CliRunner().invoke(
        webhook,
        [
            "create",
            "--url",
            "https://example.com/events",
            "--event",
            "record.write",
            "--arguments",
            '{"data_types":["Event/example"]}',
            "--secret",
            secret,
            "--delivery-format",
            "mcp",
        ],
        obj=client,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"id": "subscription", "secret": secret}
    assert captured["data"] == {
        "url": "https://example.com/events",
        "event": "record.write",
        "secret": secret,
        "arguments": {"data_types": ["Event/example"]},
        "delivery_format": "mcp",
    }


def test_cli_create_generates_secret():
    client = offline_client()
    captured = capture_request(client, b'{"id":"subscription"}')
    result = CliRunner().invoke(
        webhook,
        ["create", "--url", "https://example.com", "--event", "record.write"],
        obj=client,
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["secret"] == captured["data"]["secret"]
    assert set(captured["data"]) == {"url", "event", "secret"}


@pytest.mark.parametrize(
    "options,body",
    [
        (["--secret", "s" * 24], {"secret": "s" * 24}),
        (["--delivery-format", "mcp"], {"delivery_format": "mcp"}),
        (
            ["--secret", "s" * 24, "--delivery-format", "mcp"],
            {"secret": "s" * 24, "delivery_format": "mcp"},
        ),
    ],
)
def test_cli_update(options, body):
    client = offline_client()
    captured = capture_request(client, b'{"id":"subscription"}')
    result = CliRunner().invoke(
        webhook, ["update", "subscription", *options], obj=client
    )
    assert result.exit_code == 0, result.output
    assert captured["data"] == body
    assert json.loads(result.output) == {"id": "subscription"}


@pytest.mark.parametrize(
    "args,expected",
    [
        (["update", "subscription"], "at least one"),
        (
            [
                "create",
                "--url",
                "https://example.com",
                "--event",
                "record.write",
                "--arguments",
                "[]",
            ],
            "JSON object",
        ),
        (
            [
                "create",
                "--url",
                "https://example.com",
                "--event",
                "record.write",
                "--arguments",
                "{",
            ],
            "Invalid JSON",
        ),
        (["update", "subscription", "--secret", "short"], "24"),
    ],
)
def test_cli_invalid_input_never_writes(args, expected):
    client = offline_client()
    captured = capture_request(client)
    result = CliRunner().invoke(webhook, args, obj=client)
    assert result.exit_code != 0
    assert expected in result.output
    assert captured == {}


def test_cli_delete():
    client = offline_client()
    captured = capture_request(client, b"")
    result = CliRunner().invoke(webhook, ["delete", "subscription"], obj=client)
    assert result.exit_code == 0, result.output
    assert captured["method"] == "DELETE"


@pytest.mark.parametrize(
    "args",
    [
        ["list"],
        ["events"],
        ["create", "--url", "https://example.com", "--event", "record.write"],
        ["update", "subscription", "--delivery-format", "mcp"],
        ["rotate-secret", "subscription"],
        ["delete", "subscription"],
    ],
)
def test_cli_api_errors(args):
    client = offline_client()

    def fail(*args, **kwargs):
        raise HTTPError(
            "https://api.example.com",
            403,
            "Forbidden",
            {},
            io.BytesIO(b'{"detail":"Access denied"}'),
        )

    client.fulcra_api = fail
    result = CliRunner().invoke(webhook, args, obj=client)
    assert result.exit_code == 1
    assert "HTTP 403: Access denied" in result.output


def test_cli_rotate_secret():
    client = offline_client()
    subscription = {"id": "subscription", "delivery_format": "mcp"}
    captured = capture_request(client, json.dumps(subscription).encode())
    first = CliRunner().invoke(webhook, ["rotate-secret", "subscription"], obj=client)
    assert first.exit_code == 0, first.output
    result = json.loads(first.output)
    assert 24 <= len(result["secret"]) <= 256
    assert result == {**subscription, "secret": result["secret"]}
    assert captured["path"] == "/input/v1/webhook/subscription"
    assert captured["method"] == "PATCH"
    assert captured["data"] == {"secret": result["secret"]}
    second = CliRunner().invoke(webhook, ["rotate-secret", "subscription"], obj=client)
    assert second.exit_code == 0, second.output
    assert json.loads(second.output)["secret"] != result["secret"]


def test_cli_rotation_failure_does_not_print_generated_secret():
    client = offline_client()
    attempted = {}

    def fail(path, method="GET", data=None):
        attempted.update(data)
        raise HTTPError(
            "https://api.example.com",
            500,
            "Server Error",
            {},
            io.BytesIO(b'{"detail":"Update failed"}'),
        )

    client.fulcra_api = fail
    result = CliRunner().invoke(webhook, ["rotate-secret", "subscription"], obj=client)
    assert result.exit_code == 1
    assert "HTTP 500: Update failed" in result.output
    assert attempted["secret"] not in result.output


@pytest.mark.parametrize("command", [["list"], ["rotate-secret", "subscription"]])
def test_cli_requires_authentication(command):
    client = offline_client()
    client.fulcra_credentials = None
    result = CliRunner().invoke(webhook, command, obj=client)
    assert result.exit_code == 1
    assert "auth login" in result.output
