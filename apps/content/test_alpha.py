from datetime import timedelta

from django.core.exceptions import ValidationError
from django.test import TransactionTestCase,override_settings
from django.utils import timezone
from apps.accounts.tests import SANDBOX
from apps.events.services import create_one_off,reschedule
from . import test_cms
from .editorial import change


@override_settings(**SANDBOX)
class AlphaTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        self.start=timezone.now()+timedelta(days=2)
        self.meeting=create_one_off(slug="course",title="Открытый набор",status="published",
            registration_mode="free",starts_at=self.start,ends_at=self.start+timedelta(hours=1))
        self.data.update(alpha_event_id=self.meeting.event_id)

    def test_ssr_and_state(self):
        url="/staff/pages/alpha/"
        form=dict(self.data,action="save",generation=0)
        form.pop("blocks")
        form.update({"blocks-TOTAL_FORMS":1,"blocks-INITIAL_FORMS":0})
        self.assertEqual(self.client.post(url,form,secure=True).status_code,302)
        self.assertNotContains(self.client.get("/alpha/"),"Открытый набор")
        self.assertContains(self.client.get(url+"1/",secure=True),"Открытый набор")
        change(self.key,"alpha",1,"publish",version=1)
        result=self.client.get("/alpha/")
        self.assertContains(result,f"/events/course/?occurrence={self.meeting.public_id}")
        self.assertContains(result,"Присоединиться")
        reschedule(occurrence_id=self.meeting.public_id,expected_revision=self.meeting.revision,
            starts_at=self.start+timedelta(days=1),ends_at=self.start+timedelta(days=2))
        self.assertContains(self.client.get("/alpha/"),"Перенесено")
        self.meeting.schedule_state="cancelled"
        self.meeting.save(update_fields=["schedule_state"])
        self.assertNotContains(self.client.get("/alpha/"),"Присоединиться")

    def test_private_or_wrong_page(self):
        with self.assertRaises(ValidationError):
            change(self.key,"about",0,"save",data=self.data)
        change(self.key,"alpha",0,"save",data=self.data)
        self.meeting.event.status="hidden"
        self.meeting.event.save(update_fields=["status"])
        with self.assertRaises(ValidationError):
            change(self.key,"alpha",1,"publish",version=1)
        self.assertNotContains(self.client.get("/staff/pages/alpha/1/",secure=True),"Открытый набор")
