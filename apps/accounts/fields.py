from django.db import models


class CredentialIDField(models.BinaryField):
    """Keep the original bytes indexable on MySQL."""

    def db_type(self, connection):
        if connection.vendor == "mysql":
            return f"varbinary({self.max_length})"
        return super().db_type(connection)
