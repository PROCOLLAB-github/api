import requests
from asgiref.sync import sync_to_async
from django.core.handlers.asgi import ASGIRequest
from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.utils.http import content_disposition_header

from files.exceptions import SelectelUploadError
from files.chat_storage import KEY_PREFIX, is_private_chat_upload, private_chat_storage
from files.service import SelectelSwiftStorage, is_storage_url


def download_filename(file):
    name = file.name + (f".{file.extension}" if file.extension else "")
    name = "".join(
        char if char not in "/\\" and ord(char) >= 32 and ord(char) != 127 else "_"
        for char in name
    ).strip(" .")
    return name or "Вложение"


class DownloadBody:
    def __init__(self, resource, chunks):
        self.resource = resource
        self.chunks = chunks

    def __iter__(self):
        return iter(self.chunks())

    async def iter_async(self):
        # Django buffers synchronous iterators under ASGI. Pull one chunk at a time.
        next_chunk = sync_to_async(next, thread_sensitive=False)
        chunks = iter(self.chunks())
        while (chunk := await next_chunk(chunks, None)) is not None:
            yield chunk

    def close(self):
        self.resource.close()


def download_stored_file(request, file):
    if is_private_chat_upload(file.link):
        return download_private_chat_file(request, file)
    if not is_storage_url(file.link):
        raise Http404("Вложение недоступно.")
    try:
        upstream = requests.get(
            file.link,
            headers={
                "X-Auth-Token": SelectelSwiftStorage._get_auth_token(),
                "Accept-Encoding": "identity",
            },
            stream=True,
            timeout=(5, 15),
            allow_redirects=False,
        )
    except (requests.RequestException, SelectelUploadError, KeyError):
        return storage_unavailable()

    if upstream.status_code != 200:
        upstream.close()
        if upstream.status_code == 404:
            raise Http404("Файл не найден в хранилище.")
        return storage_unavailable()

    length = upstream.headers.get("Content-Length", "")
    if (
        not length.isascii()
        or not length.isdecimal()
        or upstream.headers.get("Content-Encoding")
    ):
        length = None
    return attachment_response(
        request,
        file,
        DownloadBody(upstream, lambda: upstream.iter_content(chunk_size=64 * 1024)),
        length,
    )


def download_private_chat_file(request, file):
    try:
        stream = private_chat_storage().open(file.link.removeprefix(KEY_PREFIX), "rb")
    except FileNotFoundError as error:
        raise Http404("Файл не найден в хранилище.") from error
    except OSError:
        return storage_unavailable()
    body = DownloadBody(stream, lambda: iter(lambda: stream.read(64 * 1024), b""))
    return attachment_response(request, file, body, file.size)


def attachment_response(request, file, body, length):
    raw_request = getattr(request, "_request", request)
    content_type = "application/octet-stream"
    if raw_request.method == "HEAD":
        body.close()
        response = HttpResponse(content_type=content_type)
    else:
        if isinstance(raw_request, ASGIRequest):
            body = AsyncDownloadBody(body)
        response = StreamingHttpResponse(body, content_type=content_type)
    response["Content-Disposition"] = content_disposition_header(
        as_attachment=True, filename=download_filename(file)
    )
    if length is not None:
        response["Content-Length"] = length
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


class AsyncDownloadBody:
    def __init__(self, body):
        self.body = body

    def __aiter__(self):
        return self.body.iter_async()

    def close(self):
        self.body.close()


def storage_unavailable():
    response = HttpResponse(
        "Не удалось скачать файл. Повторите попытку.",
        status=502,
        content_type="text/plain; charset=utf-8",
    )
    response["Cache-Control"] = "private, no-store"
    return response
