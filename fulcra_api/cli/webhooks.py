import json
from urllib.error import HTTPError

import click

from fulcra_api.core import FulcraAPI

from .utils import (
    error_message,
    parse_json_object,
    pass_fulcra_api,
    requires_auth,
)


@click.group()
def webhook():
    """Manage webhook subscriptions.

    Start with 'webhook events' to choose an event and inspect its arguments
    schema. Use that event name and a matching JSON object with 'webhook create'.
    Use 'webhook list' to find subscription IDs for update, rotate-secret or delete.
    """


@webhook.command("list", short_help="List your webhook subscriptions")
@pass_fulcra_api
@requires_auth
def list_webhooks(fulcra_api: FulcraAPI):
    """Print one subscription per JSON line, including its ID but never its secret.

    Use an ID from this output as WEBHOOK_ID for update, rotate-secret or delete.
    """
    try:
        results = fulcra_api.get_webhooks()
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    for subscription in results:
        click.echo(json.dumps(subscription))


@webhook.command(short_help="List subscribable events and their filter schemas")
@pass_fulcra_api
@requires_auth
def events(fulcra_api: FulcraAPI):
    """Print one event per JSON line, with its name, description and arguments schema.

    Pass the event field to 'webhook create --event'. The arguments field is a
    JSON Schema describing valid filter fields and types for that event. Build
    a JSON object matching that schema and pass it to 'webhook create --arguments';
    do not pass the schema itself. Different events may accept different fields.

    This lists event definitions, not past events or webhook deliveries.
    """
    try:
        results = fulcra_api.get_webhook_events()
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    for event in results:
        click.echo(json.dumps(event))


@webhook.command(short_help="Create or refresh a webhook subscription")
@click.option("--url", required=True, help="HTTPS endpoint to deliver events to")
@click.option("--event", required=True, help="Event name from 'webhook events'")
@click.option(
    "--arguments",
    help="Filter JSON object matching the selected event's arguments schema from 'webhook events'",
)
@click.option(
    "--secret", help="Signing secret (24–256 characters); generated if omitted"
)
@click.option(
    "--delivery-format",
    type=click.Choice(["mcp"]),
    help="Delivery format (server default: mcp)",
)
@pass_fulcra_api
@requires_auth
def create(fulcra_api: FulcraAPI, url, event, arguments, secret, delivery_format):
    """Create a subscription and print its JSON, including the effective secret.

    First run 'webhook events'. Choose an event and inspect its arguments JSON
    Schema, then supply --event and, if needed, --arguments with a matching JSON
    object. Quote the JSON for your shell. The API validates event-specific
    fields and permissions; validation errors are shown by the CLI.

    Save the returned secret securely: list never returns it. Reusing the same
    URL, event and arguments refreshes the subscription and replaces its secret.
    """
    body = {"url": url, "event": event}
    if arguments is not None:
        body["arguments"] = parse_json_object(arguments, "--arguments")
    if secret is not None:
        body["secret"] = secret
    if delivery_format is not None:
        body["delivery_format"] = delivery_format
    try:
        result = fulcra_api.create_webhook(body)
    except (HTTPError, ValueError) as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(json.dumps(result))


@webhook.command(short_help="Update a webhook subscription")
@click.argument("webhook_id")
@click.option("--secret", help="New signing secret (24–256 characters)")
@click.option(
    "--delivery-format", type=click.Choice(["mcp"]), help="New delivery format"
)
@pass_fulcra_api
@requires_auth
def update(fulcra_api: FulcraAPI, webhook_id, secret, delivery_format):
    """Update a subscription using WEBHOOK_ID from 'webhook list'.

    Only secret and delivery format can change. Omitted fields stay unchanged.
    To change URL, event or arguments, create a new subscription and delete
    the old one.
    """
    body = {}
    if secret is not None:
        body["secret"] = secret
    if delivery_format is not None:
        body["delivery_format"] = delivery_format
    if not body:
        raise click.UsageError("Must specify at least one option to update")
    try:
        result = fulcra_api.update_webhook(webhook_id, body)
    except (HTTPError, ValueError) as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(json.dumps(result))


@webhook.command(short_help="Generate and set a new signing secret")
@click.argument("webhook_id")
@pass_fulcra_api
@requires_auth
def rotate_secret(fulcra_api: FulcraAPI, webhook_id):
    """Rotate the signing secret using WEBHOOK_ID from 'webhook list'.

    Generate a secure secret and update only that field. On success, print
    the subscription JSON with its new secret. Save it securely: subsequent
    reads never return it.

    Update the receiving endpoint to use the new secret too; otherwise its
    signature verification will fail. The old secret is replaced immediately.
    """
    try:
        result = fulcra_api.rotate_webhook_secret(webhook_id)
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(json.dumps(result))


@webhook.command(short_help="Permanently delete a webhook subscription")
@click.argument("webhook_id")
@pass_fulcra_api
@requires_auth
def delete(fulcra_api: FulcraAPI, webhook_id):
    """Permanently remove a subscription using WEBHOOK_ID from 'webhook list'.

    Deletion takes effect without a confirmation prompt and cannot be undone.
    """
    try:
        fulcra_api.delete_webhook(webhook_id)
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(f"Webhook {webhook_id} deleted successfully")
