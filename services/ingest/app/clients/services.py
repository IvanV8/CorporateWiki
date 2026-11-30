import asyncio
import hashlib
from typing import Protocol
from urllib.parse import quote, urlparse

import boto3
import httpx

from app.domain.errors import PipelineError


class ObjectStore(Protocol):
    async def fetch(self, payload: dict) -> bytes: ...

class S3ObjectStore:
    def __init__(self, settings):
        self.settings = settings
        self.client = boto3.client('s3', endpoint_url=settings.s3_endpoint_url,
                                  aws_access_key_id=settings.s3_access_key,
                                  aws_secret_access_key=settings.s3_secret_key,
                                  region_name=settings.s3_region)

    async def fetch(self, payload):
        uri = urlparse(payload.get('source_uri', ''))
        if uri.scheme != 's3' or uri.netloc != self.settings.s3_bucket:
            raise PipelineError('PARSE_FAILED', 'Missing or invalid source_uri')
        def read():
            response = self.client.get_object(Bucket=uri.netloc, Key=uri.path.lstrip('/'))
            body = response['Body']
            try:
                if response['ContentLength'] > self.settings.max_file_bytes:
                    raise PipelineError('QUOTA_EXCEEDED', 'File exceeds size limit')
                return body.read(self.settings.max_file_bytes + 1)
            finally:
                body.close()
        data = await asyncio.to_thread(read)
        if len(data) > self.settings.max_file_bytes or len(data) != payload['size_bytes']:
            raise PipelineError('PARSE_FAILED', 'File size mismatch')
        if hashlib.sha256(data).hexdigest() != payload['sha256']:
            raise PipelineError('PARSE_FAILED', 'File checksum mismatch')
        return data

class ServiceClients:
    def __init__(self, settings, http=None):
        self.settings = settings
        self.http = http or httpx.AsyncClient(timeout=120, follow_redirects=False)
        self.semaphore = asyncio.Semaphore(settings.embed_concurrency)

    def headers(self, target, space):
        headers = {}
        token = getattr(self.settings, target + '_token')
        if token:
            headers['X-Act-Token'] = token
        if self.settings.auth_dev_mode:
            headers['X-Dev-Service'] = 'ingest'
            headers['X-Dev-User'] = f'ingest:admin:{space}'
        return headers

    async def request(self, target, method, path, space, body=None):
        response = await self.http.request(method, getattr(self.settings, target + '_url') + path,
                                           headers=self.headers(target, space), json=body)
        response.raise_for_status()
        return response.json() if response.content else {}

    async def embed(self, chunks, model, space):
        async def batch(items):
            async with self.semaphore:
                result = await self.request('models', 'POST', '/v1/embeddings', space,
                                            {'model': model, 'input': [c['text'] for c in items], 'normalize': True})
                rows = sorted(result['data'], key=lambda x: x['index'])
                if [r['index'] for r in rows] != list(range(len(items))):
                    raise PipelineError('EMBEDDING_UNAVAILABLE', 'Invalid embedding batch response')
                for c, row in zip(items, rows, strict=True):
                    vector = row['embedding']
                    if not 256 <= len(vector) <= 4096:
                        raise PipelineError('EMBEDDING_UNAVAILABLE', 'Invalid embedding dimension')
                    c['embedding'] = vector
                return sum(bool(r['cached']) for r in rows)
        results = await asyncio.gather(*(batch(chunks[i:i+32]) for i in range(0, len(chunks), 32)), return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return sum(results)

    async def content(self, job, parsed, chunks):
        anchors = [{k: c[k] for k in ('chunk_id', 'heading_path', 'anchor', 'page_from', 'page_to', 'char_start', 'char_end')} for c in chunks]
        await self.request('documents', 'PUT',
                           f'/internal/v1/documents/{quote(job.document_id, safe="")}/versions/{job.payload["version_no"]}/content',
                           job.space_id, {**parsed, 'chunk_anchors': anchors})

    async def namespaces(self, space, alias=None):
        path = '/v1/index/namespaces'
        if alias is not None:
            path += '?alias=' + quote(alias, safe='')
        return (await self.request('retrieval', 'GET', path, space))['items']

    async def create_namespace(self, space, generation):
        return await self.request('retrieval', 'POST', '/v1/index/namespaces', space,
                                  {'space_id': space, 'generation': generation, 'mode': 'staging'})

    async def upsert(self, namespace, space, chunks, model):
        required_fields = {
            'chunk_id', 'document_id', 'version_id', 'space_id', 'ordinal',
            'heading_path', 'text', 'anchor', 'content_hash', 'embedding',
        }
        # Optional ChunkInput fields must be absent rather than null, including on replay.
        payload_chunks = [
            {key: value for key, value in chunk.items()
             if value is not None or key in required_fields}
            for chunk in chunks
        ]
        return await self.request('retrieval', 'POST', '/v1/index/namespaces/' + quote(namespace, safe='') + '/chunks:batchUpsert',
                                  space, {'chunks': payload_chunks, 'embedding_model': model})

    async def swap(self, namespace, space, alias):
        return await self.request('retrieval', 'POST', '/v1/index/namespaces/' + quote(namespace, safe='') + ':swap', space, {'alias': alias})

    async def reindex_acl(self, document_id, space, acl):
        return await self.request('retrieval', 'POST', '/v1/index/reindex-hint', space,
                                  {'document_id': document_id, 'space_id': space, 'acl': acl})

    async def delete_document(self, document_id, space):
        result = await self.request('retrieval', 'GET', '/v1/index/namespaces', space)
        for ns in result['items']:
            if ns['space_id'] == space:
                await self.request('retrieval', 'POST', f'/v1/index/namespaces/{quote(ns["namespace"], safe="")}/chunks:delete', space, {'document_id': document_id})
