"""
Namespaces: the client's methods, grouped by what they're about
(``client.records``, ...), and written once for both clients.

A namespace's method is written as `Steps` (see `_transport`) and decorated
with `operation`. Calling it runs the steps on the namespace's client, so
the same class serves `FulcraAPI` and `AsyncFulcraAPI`, and type checkers
see the right result for each::

    class Records(Namespace[C]):
        @operation
        def get(self, data_type: dict) -> Steps[list[dict]]:
            response = yield Request(...)
            return parse(response)

    FulcraAPI().records.get(entry)             # list[dict]
    await AsyncFulcraAPI().records.get(entry)  # list[dict]

To reuse another operation's steps inside one, call them through the class:
``yield from Records.validate.steps(self, ...)``.

A namespace is declared once, on `FulcraAPIBase`, as a plain ``property``
returning ``Records[Self]`` (with `functools.cached_property`, pyright
loses the type).

An operation can also be a method of the client itself, for what belongs to
no namespace (``client.data_updates``, and the data-access methods of
`_access`): its steps get the client (or group participant) as ``self``.
"""

from __future__ import annotations

import functools
import inspect
import re
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Concatenate,
    Coroutine,
    Generic,
    ParamSpec,
    TypeVar,
    get_args,
    get_origin,
    overload,
)

from ._transport import Steps

if TYPE_CHECKING:
    from ._async import AsyncFulcraAPI
    from ._base import FulcraAPIBase
    from ._group_participant import FulcraGroupParticipant
    from ._sync import FulcraAPI

_T = TypeVar("_T")
_P = ParamSpec("_P")
# The client a namespace runs on.
C = TypeVar("C", bound="FulcraAPIBase", covariant=True)
# The same, for a namespace a group participant offers too (reading what the
# participant shares): it runs steps on its own client, scoped to the
# participant's shared data.
AnyC = TypeVar("AnyC", bound="FulcraAPIBase | FulcraGroupParticipant", covariant=True)


class Namespace(Generic[AnyC]):
    """A group of API methods, run on `_client`'s `_run`."""

    def __init__(self, client: AnyC):
        self._client = client


class operation(Generic[_P, _T]):
    """A method of a namespace (or of the client), written once as `Steps`,
    that runs on the client: blocking on `FulcraAPI` (or a group
    participant), a coroutine on `AsyncFulcraAPI`."""

    def __init__(self, steps: Callable[Concatenate[Any, _P], Steps[_T]]):
        self.steps = steps
        self.__doc__ = steps.__doc__
        self.__name__ = steps.__name__
        self.__wrapped__ = steps

    @overload
    def __get__(self, obj: None, owner: type) -> operation[_P, _T]: ...
    @overload
    def __get__(self, obj: Namespace[FulcraAPI], owner: type) -> Callable[_P, _T]: ...
    @overload
    def __get__(
        self, obj: Namespace[FulcraGroupParticipant], owner: type
    ) -> Callable[_P, _T]: ...
    @overload
    def __get__(
        self, obj: Namespace[AsyncFulcraAPI], owner: type
    ) -> Callable[_P, Coroutine[Any, Any, _T]]: ...
    @overload
    def __get__(self, obj: FulcraAPI, owner: type) -> Callable[_P, _T]: ...
    @overload
    def __get__(self, obj: FulcraGroupParticipant, owner: type) -> Callable[_P, _T]: ...
    @overload
    def __get__(
        self, obj: AsyncFulcraAPI, owner: type
    ) -> Callable[_P, Coroutine[Any, Any, _T]]: ...
    def __get__(self, obj: Any, owner: Any = None) -> Any:
        if obj is None:
            return self
        steps = self.steps
        client = obj._client if isinstance(obj, Namespace) else obj

        @functools.wraps(steps)
        def run(*args: Any, **kwargs: Any) -> Any:
            return client._run(steps(obj, *args, **kwargs))

        # What help() shows: the parameters after self, and what the steps
        # return (``Steps[T]`` shows as T; on the async client, awaited).
        signature = inspect.signature(steps)
        setattr(
            run,
            "__signature__",
            signature.replace(
                parameters=list(signature.parameters.values())[1:],
                return_annotation=_result(signature.return_annotation),
            ),
        )
        return run


def _result(annotation: Any) -> Any:
    """The T of a ``Steps[T]`` return annotation (or its string)."""
    if isinstance(annotation, str):
        match = re.fullmatch(r"Steps\[(.*)\]", annotation.strip())
        return match.group(1) if match else annotation
    args = get_args(annotation)
    return (
        args[2] if get_origin(annotation) is not None and len(args) == 3 else annotation
    )
