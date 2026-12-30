from django.db.models import Case, When


def conditional_key(condition, value):
    """Return NULL outside the scope so a unique index ignores those rows."""
    return Case(When(condition, then=value))
