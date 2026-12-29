from datetime import date,time,timedelta
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone
from .models import Event,EventOccurrence
from .recurrence import publish_rule,materialize,local_today,cancel_occurrence
from .services import reschedule

class RecurrenceTests(TestCase):
    def setUp(self):
        self.today=local_today()
        self.start=self.today+timedelta(days=(7-self.today.weekday())%7)
        self.event=Event.objects.create(slug="series",title="Тестовая серия",kind="recurring",status="published",show_on_home=True)
    def create_rule(self,**kwargs):
        data={"effective_from":self.start,"anchor_date":self.start,"interval_weeks":1,
              "slots":[{"weekday":1,"local_start_time":time(10,30),"duration_seconds":3600}]}
        data.update(kwargs)
        return publish_rule(event_id=self.event.pk,**data)
    def test_weekly_materialization_and_utc_local(self):
        rule=self.create_rule()
        self.assertEqual(materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=30)),5)
        self.assertEqual(materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=30)),0)
        first=self.event.occurrences.order_by("effective_start_at").first()
        self.assertEqual(first.slot_key,rule.slots.get().slot_key)
        self.assertEqual(first.effective_start_at.hour,3)  # 10:30 in Krasnoyarsk is 03:30 UTC
        self.assertEqual(first.effective_start_at.minute,30)
        self.assertEqual(first.nominal_local_date,self.start)
    def test_interval_two_weeks(self):
        self.create_rule(interval_weeks=2)
        materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=30))
        self.assertEqual(self.event.occurrences.count(),3)
    def test_move_and_cancellation_survive_rematerialization(self):
        self.create_rule()
        materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=14))
        first,second=list(self.event.occurrences.order_by("nominal_local_date"))
        move=reschedule(occurrence_id=first.public_id,expected_revision=1,
            starts_at=first.effective_start_at+timedelta(days=2),ends_at=first.effective_end_at+timedelta(days=2))
        cancel_occurrence(occurrence_id=second.public_id,expected_revision=1)
        materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=14))
        first.refresh_from_db();second.refresh_from_db()
        self.assertEqual(first.effective_start_at,move.effective_start_at)
        self.assertEqual(first.nominal_local_date,self.start)
        self.assertEqual(second.schedule_state,"cancelled")
        self.assertEqual(self.event.occurrences.count(),2)
    def test_revision_keeps_stable_occurrence_id(self):
        rule=self.create_rule()
        materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=21))
        past,future,_=list(self.event.occurrences.order_by("nominal_local_date"))
        publish_rule(event_id=self.event.pk,effective_from=self.start+timedelta(days=7),anchor_date=self.start,
            interval_weeks=1,slots=[{"slot_key":rule.slots.get().slot_key,"weekday":1,
                "local_start_time":time(12),"duration_seconds":3600}])
        past.refresh_from_db()
        moved=EventOccurrence.objects.get(public_id=future.public_id)
        self.assertEqual(past.effective_start_at.hour,3)
        self.assertEqual(moved.effective_start_at.hour,5)
        self.assertEqual(moved.revision,2)
        self.assertEqual(self.event.occurrences.count(),3)
    def test_bounded_and_no_oneoff_rules(self):
        self.create_rule()
        with self.assertRaises(ValidationError):
            materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=91))
        with self.assertRaises(ValidationError):
            materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=31))
        self.event.kind="one_off";self.event.save()
        with self.assertRaises(ValidationError):
            materialize(event_id=self.event.pk,start=self.start,end=self.start+timedelta(days=10))
