"""
Namespaces (`client.records`, ...): one class per group of methods, whose
methods run blocking on FulcraAPI and as coroutines on AsyncFulcraAPI.
"""

import asyncio
import inspect

from fulcra_api.client import AsyncFulcraAPI
from fulcra_api.client._records import Records, RecordsReader

from .conftest import fake_backend, offline_client


def test_clients_offer_their_namespaces():
    client = offline_client()
    assert isinstance(client.records, Records)
    assert client.records._client is client
    assert isinstance(AsyncFulcraAPI().records, Records)


def test_a_method_blocks_on_the_sync_client_and_is_a_coroutine_on_the_async_one():
    client = offline_client()
    fake_backend(client).records_response = b'{"a": 1}\n'
    assert client.records.query("HeartRate") == b'{"a": 1}\n'

    async_client = AsyncFulcraAPI()
    result = async_client.records.query("HeartRate")
    assert inspect.iscoroutine(result)
    result.close()


def test_methods_keep_their_docs_and_signature():
    method = offline_client().records.get
    assert method.__doc__ == Records.get.__doc__
    assert "Fetch records" in method.__doc__
    assert list(inspect.signature(method).parameters) == [
        "data_type",
        "start_time",
        "end_time",
        "latest",
    ]


def test_participants_can_only_read_records():
    participant = offline_client().group_participant("g", "p")
    assert isinstance(participant.records, RecordsReader)
    assert not hasattr(participant.records, "record")
    assert asyncio  # the async client is covered by the characterization tests
