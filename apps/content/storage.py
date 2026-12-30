"""One private local sandbox volume. Writers and orphan checks share a lease."""
import errno
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import connection

from .models import EditorialImage

NAME = re.compile(r"([0-9a-f]{32})\.jpg|\.stage-[a-zA-Z0-9_]{8}")
LIMIT = 2048


@contextmanager
def volume():
    if connection.in_atomic_block:
        raise ValidationError("Хранилище требует отдельной транзакции.")
    root = Path(settings.EDITORIAL_STORAGE)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (root / ".lease").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if not isinstance(exc, BlockingIOError) and (os.name != "nt" or exc.errno != errno.EACCES):
                raise
            raise ValidationError("Хранилище занято. Повторите позже.") from exc
        yield root


def inventory(root):
    with os.scandir(root) as files:
        for index, entry in enumerate(files):
            if index >= LIMIT + 1:
                raise ValidationError("Превышено число объектов. Нужна проверка хранилища.")
            if entry.name != ".lease" and entry.is_file(follow_symlinks=False):
                yield entry


@contextmanager
def reserve():
    with volume() as root:
        sizes = [entry.stat(follow_symlinks=False).st_size for entry in inventory(root)]
        if len(sizes) >= LIMIT or sum(sizes) + 1_500_000 > settings.EDITORIAL_QUOTA_BYTES:
            raise ValidationError("Недостаточно места для новой обложки.")
        yield


def orphans(apply=False):
    cutoff = time.time() - 86400
    candidates = []
    with volume() as root:
        for entry in inventory(root):
            match = NAME.fullmatch(entry.name)
            if match and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                candidates.append((entry.name, match.group(1)))
        tracked = {key.hex for key in EditorialImage.objects.filter(
            file_key__in=[key for _,key in candidates if key]).values_list("file_key",flat=True)}
        unused = [name for name,key in candidates if key not in tracked]
        if apply:
            for name in unused:
                (root / name).unlink(missing_ok=True)
    return len(unused)
