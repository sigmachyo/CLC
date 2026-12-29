"""Non-binding duplicate hint within the requester's existing access scope."""
from django.db.models import Q

from .models import Registration
from .recovery import owned


def possible_duplicate(proof, people, browser, account, pending=None):
    if not proof.admission.named:
        return False

    def name(person):
        return tuple(person[key].strip().casefold() for key in ("first_name", "last_name"))

    names = {name(person) for person in people}
    if len(names) < len(people):
        return True
    # Never look up other people's orders by email or by unrestricted name.
    matches = Q()
    for person in people:
        matches |= Q(first_name__iexact=person["first_name"], last_name__iexact=person["last_name"])
    if Registration.objects.filter(matches, cancelled_at=None, booking__admission=proof.admission,
                                   booking__in=owned(browser, account)).exists():
        return True
    if pending is not None:
        candidates = pending.filter(admission=proof.admission, state__in=["pending", "review"])
        for group in candidates.values_list("participants", flat=True).iterator(chunk_size=20):
            if any(name(person) in names for person in group):
                return True
    return False
