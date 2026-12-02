import json
from urllib.error import HTTPError

import click

from fulcra_api.core import FulcraAPI

from .utils import (
    error_message,
    parse_iso_time,
    parse_json_object,
    pass_fulcra_api,
    requires_auth,
)


@click.group(help="Manage webhook subscriptions")
def webhook():
    pass


@webhook.command("list", short_help="List your webhook subscriptions")
@pass_fulcra_api
@requires_auth
def list_webhooks(fulcra_api: FulcraAPI):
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
    """Discover event types and JSON Schemas for their --arguments filters."""
    try:
        results = fulcra_api.get_webhook_events()
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    for event in results:
        click.echo(json.dumps(event))


@webhook.command(short_help="Create or refresh a webhook subscription")
@click.option("--url", required=True, help="HTTPS endpoint to deliver events to")
@click.option("--event", required=True, help="Event name from 'webhook events'")
@click.option("--arguments", help="Event filter arguments as a JSON object")
@click.option(
    "--secret", help="Signing secret (24–256 characters); generated if omitted"
)
@click.option(
    "--delivery-format",
    type=click.Choice(["mcp"]),
    help="Delivery format (server default: mcp)",
)
@click.option("--expires-at", help="Expiry in ISO8601 format, including timezone")
@pass_fulcra_api
@requires_auth
def create(
    fulcra_api: FulcraAPI, url, event, arguments, secret, delivery_format, expires_at
):
    """Print the subscription with its effective secret. Save it securely.

    Reusing the same URL, event and arguments refreshes the subscription and
    replaces its signing secret. List never returns secrets.
    """
    body = {"url": url, "event": event}
    if arguments is not None:
        body["arguments"] = parse_json_object(arguments, "--arguments")
    if secret is not None:
        body["secret"] = secret
    if delivery_format is not None:
        body["delivery_format"] = delivery_format
    if expires_at is not None:
        body["expires_at"] = parse_iso_time(expires_at, "expiry").isoformat()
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
@click.option("--expires-at", help="New expiry in ISO8601 format, including timezone")
@click.option("--no-expires-at", is_flag=True, help="Remove the subscription's expiry")
@pass_fulcra_api
@requires_auth
def update(
    fulcra_api: FulcraAPI,
    webhook_id,
    secret,
    delivery_format,
    expires_at,
    no_expires_at,
):
    """Change only the fields specified; all other fields stay unchanged."""
    if expires_at is not None and no_expires_at:
        raise click.UsageError("--expires-at cannot be used with --no-expires-at")
    body = {}
    if secret is not None:
        body["secret"] = secret
    if delivery_format is not None:
        body["delivery_format"] = delivery_format
    if expires_at is not None:
        body["expires_at"] = parse_iso_time(expires_at, "expiry").isoformat()
    elif no_expires_at:
        body["expires_at"] = None
    if not body:
        raise click.UsageError("Must specify at least one option to update")
    try:
        result = fulcra_api.update_webhook(webhook_id, body)
    except (HTTPError, ValueError) as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(json.dumps(result))


@webhook.command(short_help="Permanently delete a webhook subscription")
@click.argument("webhook_id")
@pass_fulcra_api
@requires_auth
def delete(fulcra_api: FulcraAPI, webhook_id):
    try:
        fulcra_api.delete_webhook(webhook_id)
    except HTTPError as exc:
        raise click.ClickException(error_message(exc)) from exc
    click.echo(f"Webhook {webhook_id} deleted successfully")
