import re
from uuid import uuid4

from django.conf import settings
from django.core.files.storage import FileSystemStorage

from files.exceptions import SelectelDeleteError, SelectelUploadError
from files.service import Storage
from files.typings import FileInfo

KEY_PREFIX = "chat-upload:"
MAX_UPLOAD_SIZE = 95 * 1024 * 1024


def is_private_chat_upload(link):
    return (
        isinstance(link, str)
        and re.fullmatch(KEY_PREFIX + r"[0-9a-f]{32}", link) is not None
    )


def private_chat_storage():
    if not settings.CHAT_PRIVATE_UPLOAD_ROOT:
        raise OSError("Закрытое хранилище вложений недоступно.")
    return FileSystemStorage(
        location=settings.CHAT_PRIVATE_UPLOAD_ROOT,
        file_permissions_mode=0o600,
        directory_permissions_mode=0o700,
    )


class PrivateChatStorage(Storage):
    def upload(self, file, user):
        if file.size > MAX_UPLOAD_SIZE:
            raise SelectelUploadError("Размер вложения не должен превышать 95 МБ.")
        try:
            file.buffer.seek(0)
            key = private_chat_storage().save(uuid4().hex, file.buffer)
        except OSError as error:
            raise SelectelUploadError("Не удалось сохранить вложение.") from error
        return FileInfo(
            url=KEY_PREFIX + key,
            name=file.name,
            extension=file.extension,
            mime_type=file.content_type,
            size=file.size,
            detected_mime_type=file.detected_mime_type,
        )

    def delete(self, link):
        if not is_private_chat_upload(link):
            raise SelectelDeleteError("Вложение недоступно.")
        try:
            private_chat_storage().delete(link.removeprefix(KEY_PREFIX))
        except OSError as error:
            raise SelectelDeleteError("Не удалось удалить вложение.") from error
