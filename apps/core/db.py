from functools import wraps
from time import sleep

from django.db import OperationalError, connection


def retry_mysql_deadlock(operation):
    """Retry a database-only operation that owns its transaction."""
    @wraps(operation)
    def run(*args, **kwargs):
        if connection.vendor != "mysql" or connection.in_atomic_block:
            return operation(*args, **kwargs)
        for attempt in range(3):
            try:
                return operation(*args, **kwargs)
            except OperationalError as error:
                if error.args[:1] != (1213,) or attempt == 2:
                    raise
                sleep(0.01 * (attempt + 1))

    return run
