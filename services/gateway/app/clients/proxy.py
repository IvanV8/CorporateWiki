import asyncio
import time

import anyio
import httpx
import structlog
from fastapi.responses import Response, StreamingResponse
from starlette.requests import ClientDisconnect

from app.errors import GatewayError

log = structlog.get_logger()
HOP = {'connection', 'keep-alive', 'proxy-authenticate', 'proxy-authorization',
       'te', 'trailer', 'transfer-encoding', 'upgrade'}


class ProxyStream(StreamingResponse):
    def __init__(self, *args, upstream, trace_id, **kwargs):
        super().__init__(*args, **kwargs)
        self.upstream, self.trace_id = upstream, trace_id

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        except (ClientDisconnect, OSError, asyncio.CancelledError):
            log.info('sse_client_disconnected', trace_id=self.trace_id)
            raise
        finally:
            # Also handles disconnect before the iterator starts, and ASGI 2.4 send failures.
            with anyio.CancelScope(shield=True):
                await self.body_iterator.aclose()
                await self.upstream.aclose()


def clean_headers(headers):
    blocked = HOP | {v.strip().lower() for v in headers.get('connection', '').split(',')}
    return {k: v for k, v in headers.items() if k.lower() not in blocked}


def tracing(request):
    headers = {'X-Request-Id': request.state.request_id}
    for key in ('traceparent', 'tracestate', 'X-Correlation-Id'):
        if key in request.headers:
            headers[key] = request.headers[key]
    return headers


async def proxy(request, route, token):
    settings = request.app.state.settings
    http = request.app.state.http
    base = getattr(settings, route['upstream'] + '_url').rstrip('/')
    headers = clean_headers(request.headers)
    for key in list(headers):
        if key.lower() in {'host', 'cookie', 'authorization', 'x-act-token', 'x-dev-user',
                           'forwarded', 'x-forwarded-for', 'x-forwarded-host', 'x-forwarded-proto'}:
            del headers[key]
    headers.update(tracing(request))
    headers['X-Act-Token'] = token
    headers['accept-encoding'] = 'identity'
    timeout = route.get('timeout_ms', 5000) / 1000
    idle = route.get('idle_timeout_ms', route.get('timeout_ms', 5000)) / 1000
    # Preserve bytes and query ordering, while constructing only a fixed configured upstream URL.
    raw_path = request.scope.get('raw_path', request.url.path.encode())
    url = httpx.URL(base).copy_with(raw_path=raw_path +
                                  (b'?' + request.scope['query_string'] if request.scope['query_string'] else b''))
    upstream_request = http.build_request(request.method, url, headers=headers,
                                         content=request.stream(), timeout=httpx.Timeout(timeout, read=idle))
    upstream = await http.send(upstream_request, stream=True)
    response_headers = clean_headers(upstream.headers)
    # The BFF owns browser cookies; domain services never set them.
    response_headers.pop('set-cookie', None)
    is_sse = upstream.headers.get('content-type', '').split(';')[0] == 'text/event-stream'
    if is_sse and upstream.is_success and route.get('streaming'):
        response_headers.update({'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache, no-transform'})
        response_headers.pop('content-length', None)

        async def chunks():
            deadline = time.monotonic() + timeout
            iterator = upstream.aiter_raw().__aiter__()
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    try:
                        async with asyncio.timeout(min(idle, remaining)):
                            chunk = await anext(iterator)
                    except StopAsyncIteration:
                        break
                    yield chunk
            except asyncio.CancelledError:
                log.info('sse_client_disconnected', trace_id=request.state.trace_id)
                raise
            except (TimeoutError, httpx.HTTPError):
                log.info('sse_upstream_timeout_or_disconnect', trace_id=request.state.trace_id)
            finally:
                # Cancellation must not interrupt connection cleanup.
                with anyio.CancelScope(shield=True):
                    await upstream.aclose()
        return ProxyStream(chunks(), status_code=upstream.status_code, upstream=upstream,
                           trace_id=request.state.trace_id,
                           headers=response_headers, media_type='text/event-stream')
    try:
        body = (upstream.content if upstream.is_stream_consumed else
                b''.join([chunk async for chunk in upstream.aiter_raw()]))
    finally:
        await upstream.aclose()
    if upstream.is_error and not upstream.headers.get('content-type', '').startswith('application/problem+json'):
        raise GatewayError(upstream.status_code, 'UPSTREAM_ERROR')
    return Response(body, status_code=upstream.status_code, headers=response_headers)
