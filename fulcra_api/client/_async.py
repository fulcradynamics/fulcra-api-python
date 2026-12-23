"""The asynchronous Fulcra API client."""

import asyncio
from typing import Any, List, Optional, TypeVar, Union

import httpx

from ..exceptions import FulcraAuthError, FulcraError
from ..oidc import TOKEN_REQUEST_TIMEOUT, FormPost, Sleep
from ._access import FulcraDataAccessMixin
from ._base import FulcraAPIBase
from ._common import DEFAULT_TIMEOUT
from ._transport import (
    Login,
    PreparedRequest,
    Request,
    Steps,
    Upload,
    check_response,
    single,
    transport_error,
)

_T = TypeVar("_T")


class AsyncFulcraAPI(FulcraAPIBase, FulcraDataAccessMixin):
    """
    An asyncio client for the Fulcra API. Experimental.

    Takes the same arguments as `FulcraAPI`, except that `http_client` is an
    `httpx.AsyncClient`. API methods are coroutines:

    >>> async with AsyncFulcraAPI(credentials=creds) as fulcra:
    ...     info = await fulcra.fulcra_api("/user/v1alpha1/info")

    It offers the low-level `fulcra_api`, what needs no IO
    (`get_fulcra_userid`, token claims, ...), `data_updates`, and the
    namespaces both clients share: `catalog`, `connections`, `data_types`,
    `files`, `groups`, `records`, `shares`, `tags`, `user` and `webhooks`.
    Of the data-access methods it has those returning plain data
    (`metric_time_series_rows`, `sleep_agg_rows`, `metric_samples`,
    `calendars`, ...), not those returning a pandas DataFrame. It logs in
    as `FulcraAPI` does (`await fulcra.authorize()`, or
    `authorize_with_authorization_code`), or takes the credentials of one
    that has.

    Concurrent requests that find the access token expiring share a single
    refresh.
    """

    http_client: httpx.AsyncClient

    def __init__(self, *args: Any, **kwargs: Any):
        self._owns_http_client = kwargs.get("http_client") is None
        super().__init__(*args, **kwargs)
        self._refresh_lock = asyncio.Lock()

    def _default_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=DEFAULT_TIMEOUT, follow_redirects=True)

    def _oidc_http_client(self) -> httpx.Client:
        # `self.oidc`'s own login methods block; they get a client of their
        # own. This client's logins run on its async one.
        return httpx.Client(timeout=TOKEN_REQUEST_TIMEOUT)

    async def aclose(self) -> None:
        """Close the HTTP client, if this client created it."""
        if self._owns_http_client:
            await self.http_client.aclose()

    async def __aenter__(self) -> "AsyncFulcraAPI":
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.aclose()

    # --- performing requests

    async def _run(self, steps: Steps[_T]) -> _T:
        """
        Perform an API method's steps (see `Steps`) and return its result.

        Each failed request's error is thrown into the steps, which can handle
        it or let it propagate.
        """
        response: Any = None  # None for Sleep and Login
        error: Optional[Exception] = None
        while True:
            try:
                step = steps.throw(error) if error is not None else steps.send(response)
            except StopIteration as done:
                return done.value
            response, error = None, None
            if isinstance(step, Sleep):
                await asyncio.sleep(step.seconds)
                continue
            try:
                if isinstance(step, Login):
                    if self.credentials_store is None:
                        self._commit_login(step.credentials)
                    else:
                        await asyncio.to_thread(self._commit_login, step.credentials)
                else:
                    response = await self._perform(step)
            except Exception as exc:
                error = exc

    async def _perform(self, step: Union[Request, Upload, FormPost]) -> httpx.Response:
        """Send one request, refreshing the token as needed, and check it."""
        if isinstance(step, FormPost):
            return await self._post_form(step)
        if isinstance(step, Upload):
            prepared = self._prepare_upload(step)
            prepared.content = _async_content(prepared.content)
            response = await self._send(prepared)
        else:
            login_generation = self._login_generation
            # Refresh our access token if it's expired or about to be
            if step.authenticated:
                await self.refresh_if_expiring()
            sent_token = (
                self.fulcra_credentials and self.fulcra_credentials.access_token
            )
            response = await self._send(
                self._prepare(step, login_generation), step.stream
            )
            if (
                response.status_code == 401
                and step.authenticated
                and self._can_retry_unauthorized()
            ):
                # The server rejected a token we believed was valid (e.g. a
                # wrong local clock): refresh it and try once more, unless a
                # concurrent request already has.
                await response.aclose()
                async with self._refresh_lock:
                    if (
                        self._login_generation == login_generation
                        and self._logged_in().access_token == sent_token
                    ):
                        await self._refresh_credentials()
                response = await self._send(
                    self._prepare(step, login_generation), step.stream
                )
            if step.stream and not response.is_success:
                # Read the body, for the FulcraAPIError. Not only 4xx and 5xx:
                # check_response also refuses a redirect that wasn't followed.
                try:
                    await response.aread()
                except httpx.RequestError as exc:
                    raise transport_error(
                        exc, str(response.request.url), response.request.method
                    ) from exc
                finally:
                    await response.aclose()
        check_response(response)
        return response

    async def _send(
        self, prepared: PreparedRequest, stream: bool = False
    ) -> httpx.Response:
        try:
            if stream:
                request = self.http_client.build_request(**prepared.build_kwargs())
                return await self.http_client.send(
                    request, stream=True, follow_redirects=prepared.follow_redirects
                )
            return await self.http_client.request(**prepared.send_kwargs())
        except httpx.RequestError as exc:
            raise transport_error(exc, prepared.url, prepared.method) from exc

    async def _post_form(self, step: FormPost) -> httpx.Response:
        try:
            response = await self.http_client.request(
                **self.oidc.form_request(step.url, step.form)
            )
        except httpx.RequestError as exc:
            raise transport_error(exc, step.url, "POST") from exc
        self.oidc.check_form_response(response)
        return response

    async def fulcra_api(
        self,
        url_path: str,
        method: str = "GET",
        query: dict[str, Any] | None = None,
        data: dict | List[dict] | None = None,
        return_http_response: bool = False,
        content_type: str = "application/json",
        authenticated: bool = True,
    ) -> bytes | httpx.Response:
        """
        Make a call to the given url path (e.g. `/v0/data/metric_time_series?...`)
        with the specified access token. See `FulcraAPI.fulcra_api`.

        Returns:
            The raw response data (as bytes), or an `httpx.Response` when
            `return_http_response` is True.  Raises a `FulcraHTTPError` on failure.
        """
        request = Request(
            url_path,
            method=method,
            query=query,
            data=data,
            content_type=content_type,
            authenticated=authenticated,
        )
        if return_http_response:
            return await self._run(single(request, lambda response: response))
        return await self._run(single(request))

    # --- refreshing the access token

    async def refresh_access_token(self) -> bool:
        """
        Refreshes the access token using the stored refresh token.

        Returns:
            True if the token was successfully refreshed, False otherwise.

        Raises:
            Exception: If no refresh token is available.
        """
        if not self._can_retry_unauthorized():
            raise Exception("No refresh token available to refresh the access token.")
        try:
            await self.refresh_credentials()
        except Exception:
            return False
        return True

    async def refresh_credentials(self) -> None:
        """
        Replace the access token, raising if that fails. See
        `FulcraAPI.refresh_credentials`.

        Raises:
            FulcraReauthRequired: the refresh token was rejected.
            FulcraAuthUnavailable: the login service couldn't be reached.
        """
        async with self._refresh_lock:
            await self._refresh_credentials()

    async def refresh_if_expiring(self) -> None:
        """
        Refresh the access token if it expires within `REFRESH_LEEWAY`.

        A failed refresh is raised only if the token has actually expired;
        until then the current token is still worth sending.
        """
        if not self._should_refresh_before_request():
            return
        async with self._refresh_lock:
            # Another request may have refreshed it while this one waited.
            if not self._should_refresh_before_request():
                return
            try:
                await self._refresh_credentials()
            except FulcraAuthError:
                if self._logged_in().is_expired():
                    raise

    async def _refresh_credentials(self) -> None:
        """`refresh_credentials`, with the refresh lock already held."""
        if self.credentials_store is None:
            await self._exchange_refresh_token()
            return

        # The store's lock is a file lock other processes share: wait for it,
        # and read and write the file, off the event loop.
        before = self._logged_in()
        lock = self.credentials_store.lock()
        await asyncio.to_thread(lock.__enter__)
        try:
            stored = await asyncio.to_thread(self.credentials_store.load)
            if self.fulcra_credentials is not before:
                raise FulcraError("Session changed while loading credentials")
            if self._adopt_stored_credentials(stored, before.access_token):
                return
            await self._exchange_refresh_token()
            await asyncio.to_thread(self.credentials_store.save, self._logged_in())
        except BaseException as exc:
            if not await asyncio.to_thread(
                lock.__exit__, type(exc), exc, exc.__traceback__
            ):
                raise
        else:
            await asyncio.to_thread(lock.__exit__, None, None, None)

    async def _exchange_refresh_token(self) -> None:
        before = self._logged_in()
        refreshed = await self._run(self.oidc.refresh_steps(before))
        self._accept_refreshed_credentials(before, refreshed)


UPLOAD_CHUNK_SIZE = 1024 * 1024


def _async_content(content: Any) -> Any:
    """Content an `httpx.AsyncClient` can send. It refuses a (blocking) file
    object, so that is sent in chunks, each read off the event loop."""
    if not hasattr(content, "read"):
        return content

    async def chunks():
        while chunk := await asyncio.to_thread(content.read, UPLOAD_CHUNK_SIZE):
            yield chunk

    return chunks()
