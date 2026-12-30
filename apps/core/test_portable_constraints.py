from django.apps import apps
from django.db import IntegrityError, connection, transaction
from django.test import TestCase, skipUnlessDBFeature
from django.utils import timezone

from apps.accounts.models import Account, EmailIdentity


@skipUnlessDBFeature("supports_expression_indexes")
class PortableUniquenessTests(TestCase):
    def test_scoped_indexes_are_installed_and_unique(self):
        indexes = {
            "accounts.EmailIdentity": (
                "accounts_verified_email_unique", "accounts_one_verified_email",
            ),
            "accounts.PermissionGrant": (
                "accounts_global_grant_unique", "accounts_event_grant_unique",
                "accounts_occ_grant_unique",
            ),
            "events.EventOccurrence": ("events_single_oneoff", "events_nominal_unique"),
            "events.EventRevision": ("event_one_draft", "event_one_schedule"),
            "content.PageRevision": ("one_working_page",),
            "content.PageBlock": ("homepage_section_once",),
            "content.AnnouncementRevision": ("notice_one_draft", "notice_one_schedule"),
            "content.VerseAudit": ("verse_day_revision", "verse_pool_revision"),
            "library.BroadcastAudit": ("live_one_extension",),
            "registration.RegistrationAudit": (
                "admission_version_audit", "booking_confirmation", "registration_cancel",
            ),
        }
        with connection.cursor() as cursor:
            for model, names in indexes.items():
                table = apps.get_model(model)._meta.db_table
                constraints = connection.introspection.get_constraints(cursor, table)
                for name in names:
                    with self.subTest(table=table, name=name):
                        self.assertTrue(constraints.get(name, {}).get("unique"))

    def test_pending_addresses_are_unrestricted_but_verified_addresses_are_unique(self):
        first = Account.objects.create()
        second = Account.objects.create()
        address = "reader@example.invalid"
        EmailIdentity.objects.create(account=first, email=address)
        EmailIdentity.objects.create(account=second, email=address.upper())
        now = timezone.now()
        EmailIdentity.objects.create(account=first, email=address, verified_at=now)
        with self.assertRaises(IntegrityError), transaction.atomic():
            EmailIdentity.objects.create(account=second, email=address.upper(), verified_at=now)
        with self.assertRaises(IntegrityError), transaction.atomic():
            EmailIdentity.objects.create(account=first, email="other@example.invalid", verified_at=now)
        EmailIdentity.objects.create(account=second, email="other@example.invalid", verified_at=now)
