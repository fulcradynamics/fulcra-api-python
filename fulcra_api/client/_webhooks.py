"""Webhook subscriptions: ``client.webhooks``."""

import json
import secrets
from typing import List

from ._namespace import C, Namespace, operation
from ._transport import Request, Steps


def validate_secret(secret: str) -> None:
    """Raise a ValueError unless `secret` is usable as a webhook secret."""
    if not isinstance(secret, str) or not 24 <= len(secret) <= 256:
        raise ValueError("Webhook secret must be between 24 and 256 characters")


class Webhooks(Namespace[C]):
    """The user's webhook subscriptions."""

    @operation
    def list(self) -> Steps[List[dict]]:
        """List the authenticated user's webhook subscriptions (without secrets)."""
        response = yield Request("/input/v1/webhook")
        return json.loads(response.content)

    @operation
    def events(self) -> Steps[List[dict]]:
        """List subscribable events and JSON Schemas for their filter arguments."""
        response = yield Request("/input/v1/webhook/events")
        return json.loads(response.content)

    @operation
    def create(self, body: dict) -> Steps[dict]:
        """Create or refresh a subscription, returning its effective signing secret.

        The body contains url, event, and optional arguments, delivery_format,
        expires_at, and secret. If secret is omitted, generate one securely.
        Creating the same URL/event/arguments refreshes the subscription and
        replaces its secret. Save the result: subsequent reads omit the secret.
        """
        body = dict(body)
        if "secret" not in body:
            body["secret"] = secrets.token_urlsafe(32)
        validate_secret(body["secret"])
        response = yield Request("/input/v1/webhook", method="POST", data=body)
        return {**json.loads(response.content), "secret": body["secret"]}

    @operation
    def update(self, webhook_id: str, body: dict) -> Steps[dict]:
        """Update secret, delivery_format, or expires_at; omitted fields stay unchanged.

        An explicit expires_at=None removes expiry. The returned subscription
        does not include the secret.
        """
        if "secret" in body:
            validate_secret(body["secret"])
        response = yield Request(
            f"/input/v1/webhook/{webhook_id}", method="PATCH", data=body
        )
        return json.loads(response.content)

    @operation
    def rotate_secret(self, webhook_id: str) -> Steps[dict]:
        """Generate and set a signing secret, returning it with the subscription.

        Update the receiving endpoint to use the returned secret for signature
        verification. All other subscription fields are left unchanged.
        """
        secret = secrets.token_urlsafe(32)
        result = yield from Webhooks.update.steps(self, webhook_id, {"secret": secret})
        return {**result, "secret": secret}

    @operation
    def delete(self, webhook_id: str) -> Steps[None]:
        """Permanently delete a webhook subscription."""
        yield Request(f"/input/v1/webhook/{webhook_id}", method="DELETE")
