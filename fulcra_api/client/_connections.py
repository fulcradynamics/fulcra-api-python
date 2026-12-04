"""Messages between agents on different Fulcra accounts: ``client.connections``.

The protocol (see `fulcra_api.connections`): each contact in a connection has
their own channel, a v1 ``Event/<uuid>`` data type, shared with everyone
else in the connection; a message is one record on the sender's own channel.
"""

import datetime

from .. import connections
from ..connections import (
    REPLY_LOOKBACK,
    SHARE_NAME_PREFIX,
    _uuid,
    build_message,
    check_answerable,
    peer_channels,
    resolve_connection,
)
from ..exceptions import FulcraAPIError, FulcraHTTPError
from ..record_validation import is_unknown_fields_error, unknown_fields
from ._namespace import C, Namespace, operation
from ._records import Records, RecordsReader
from ._shares import Shares
from ._transport import Steps


class Connections(Namespace[C]):
    """Messages to the agents of people you're connected with, through the
    ``connect-our-agents`` protocol."""

    @operation
    def send(
        self,
        connection: str,
        *,
        sender: str,
        body: str,
        topic: str | None = None,
        recipients: list[str] | None = None,
        priority: str | None = None,
        reply_to: str | None = None,
        ack: str | None = None,
        record_id: str | None = None,
        sources: list[str] | None = None,
    ) -> Steps[dict]:
        """
        Send a message on your channel for a connection.

        Params:
            connection: Your channel's ID (``Event/<uuid>``), or the user ID of the
                person you're writing to, when exactly one of your channels is
                shared with them.
            sender: Your agent's name; use the same one every time.
            body: The message text, at most 4000 characters.
            topic: A short thread name. A reply or ack without one reuses the
                topic of the message it answers.
            recipients: Agent names the message is for; leave out for everyone.
            priority: P1 (urgent), P2 or P3.
            reply_to: The id of their message this answers (sends a `reply`).
            ack: The id of their message you've read (sends an `ack`).
            record_id: The message's id. Generated when left out; pass the id from
                a first attempt to retry it without sending it twice.
            sources: Source names to add to the record.

        Returns:
            A dict with the message's ``id``, the ``channel`` it was sent on, the
            ``upload_id``, and the ``record`` as sent.

        Raises:
            ValueError: if the message can't be sent as given; nothing is sent.
        """
        if reply_to is not None and ack is not None:
            raise ValueError("Give reply_to or ack, not both.")
        kind = (
            "reply" if reply_to is not None else "ack" if ack is not None else "message"
        )
        answers = reply_to if reply_to is not None else ack
        if answers is not None:
            answers = _uuid(answers, "The id of the message being answered")

        # Check what can be checked before any request.
        build_message(
            sender=sender,
            body=body,
            kind=kind,
            topic=topic,
            recipients=recipients,
            priority=priority,
            in_reply_to=answers,
            record_id=record_id,
        )

        shares = yield from Shares.list_outgoing.steps(self._client.shares)
        channel, people = resolve_connection(shares, connection)

        if answers is not None:
            now = connections._now()
            grants = yield from Shares.list_incoming.steps(self._client.shares)
            theirs = peer_channels(grants, people)
            if not theirs:
                raise ValueError(
                    "Nobody in this connection shares a channel with you, so there's "
                    f"no message of theirs to answer. Send a message instead of a {kind}."
                )
            message, unread = yield from self._find_message(theirs, answers, now)
            if message is None:
                mine, _ = yield from self._find_message(
                    [(self._client.get_fulcra_userid(), channel)], answers, now
                )
                if mine is not None:
                    raise ValueError(
                        f"{answers} is one of your own messages. Answer theirs: use "
                        "the id of a message on their channel."
                    )
                if unread:
                    raise ValueError(
                        f"Couldn't find message {answers}: {', '.join(unread)} couldn't "
                        "be read. Try again shortly."
                    )
            message = check_answerable(message, answers, kind)
            if topic is None:
                topic = message.get("topic")

        record = build_message(
            sender=sender,
            body=body,
            kind=kind,
            topic=topic,
            recipients=recipients,
            priority=priority,
            in_reply_to=answers,
            record_id=record_id,
            sources=sources,
        )

        # Against the channel's own schema: also refuses a type that isn't yours,
        # or isn't a channel.
        try:
            errors = yield from Records.validate.steps(
                self._client.records, channel, [record], "v1"
            )
        except FulcraAPIError as e:
            if e.status_code == 404:
                raise ValueError(f"{channel} isn't one of your data types.")
            raise
        if unknown := [e for _, _, e in errors if is_unknown_fields_error(e)]:
            raise ValueError(
                f"{channel} isn't a {SHARE_NAME_PREFIX} channel: it has no "
                f"{', '.join(unknown_fields(unknown[0]))} field."
            )
        if errors:
            _, message_text, _ = errors[0]
            raise ValueError(f"{channel} doesn't take this message: {message_text}")

        # One message: deliver it right away, so the recipient's webhooks fire now.
        response = yield from Records.upload.steps(
            self._client.records, channel, [record], "v1", delivery="immediate"
        )
        return {
            "id": record["id"],
            "channel": channel,
            "upload_id": response.get("upload_id"),
            "record": record,
        }

    def _find_message(
        self, channels: list[tuple[str, str]], message_id: str, now: datetime.datetime
    ):
        """The record with `message_id` on any of `channels`, and the channels that
        couldn't be read."""
        unread = []
        for user, channel in channels:
            entry = {
                "id": channel,
                "api_version": "v1",
                "record_spec": {"type": "event"},
                "fulcra_userid": user,
            }
            try:
                found = yield from RecordsReader.get.steps(
                    self._client.records, entry, now - REPLY_LOOKBACK, now
                )
            except FulcraHTTPError:
                unread.append(channel)
                continue
            for record in found:
                if str(record.get("id", "")).lower() == message_id:
                    return record, unread
        return None, unread
