from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from hashlib import sha256
from uuid import uuid4

from django.core.management import call_command, CommandError
from django.test import TestCase, override_settings
from django.utils import timezone
from apps.accounts.tests import SANDBOX
from .covers import path
from .models import EditorialImage


@override_settings(**SANDBOX)
class IntegrityTests(TestCase):
    def test_batch_and_corruption(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(override_settings(EDITORIAL_STORAGE=Path(root)))
        def create():
            image = EditorialImage.objects.create(size=3,digest=sha256(b"abc").hexdigest(),width=1,height=1,
                creator=uuid4(),alt="Тест",rights_ref="TEST")
            path(image).write_bytes(b"abc")
            return image
        first, second, third = create(),create(),create()
        path(second).write_bytes(b"xyz")
        path(third).unlink()
        out = StringIO()
        call_command("verify_covers",limit=1,stdout=out)
        self.assertIn(f"verified=1 skipped=0 invalid=0 after={first.pk}",out.getvalue())
        with self.assertRaises(CommandError) as error:
            call_command("verify_covers",after=first.pk,stdout=out)
        self.assertIn("invalid=2 after=end",out.getvalue())
        self.assertNotIn(root,str(error.exception))
        self.assertNotIn(str(second.file_key),str(error.exception))
        EditorialImage.objects.exclude(pk=first.pk).update(withdrawn_at=timezone.now(),withdrawn_by=uuid4())
        call_command("verify_covers",stdout=out)
        self.assertIn("verified=1 skipped=2 invalid=0",out.getvalue())
        with self.assertRaises(CommandError):
            call_command("verify_covers",limit=101,stdout=out)
