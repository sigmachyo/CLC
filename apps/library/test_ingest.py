import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless

from django.core.exceptions import ValidationError, PermissionDenied
from django.db import connection, close_old_connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from apps.accounts.tests import SANDBOX
from apps.accounts.models import PermissionGrant
from apps.content import test_cms
from .models import ChannelAudit, Material, Source
from .ingest import configure, preview, commit
from .services import visible


@override_settings(**SANDBOX)
class IngestTests(TransactionTestCase):
    def setUp(self):
        test_cms.EditorTests.setUp(self)
        PermissionGrant.objects.create(staff=self.staff,capability="media.publish",scope_type="global",
                                       valid_from=timezone.now())
        self.channel = configure(self.key,dict(provider="youtube",identifier="demo",owner="Пример",
            kind="sermon",priority=2,expires_at=timezone.now()+timedelta(days=2)))
        self.url = f"/staff/library/channels/{self.channel.pk}/"
        self.row = dict(id="test0000000",channel="demo",title="Тестовая запись",date="2020-01-01",
                        public=True,rights=True)
        self.payload = json.dumps([self.row,self.row,dict(self.row,id="test0000001",rights=False)])

    def test_preview_commit_retry_stop(self):
        self.assertContains(self.client.get("/staff/library/channels/",secure=True),"Создать канал")
        response = self.client.post(self.url,dict(action="preview",payload=self.payload),secure=True)
        self.assertContains(response,"Будет опубликовано")
        self.assertFalse(Material.objects.exists())
        post = dict(action="import",token=response.context["token"],generation=1,confirm="on")
        self.assertEqual(self.client.post(self.url,post,secure=True).status_code,302)
        self.assertEqual(self.client.post(self.url,post,secure=True).status_code,400)
        self.assertEqual(visible().count(),1)
        self.channel.refresh_from_db()
        report,token = preview(self.key,self.channel,self.payload)
        self.assertEqual(commit(self.key,self.channel.pk,2,"import",True,token),0)
        commit(self.key,self.channel.pk,3,"stop",True)
        self.assertFalse(visible().exists())
        self.assertEqual(Source.objects.get().state,"revoked")

    def test_malformed_and_grants(self):
        for raw in ("{}", "[]",json.dumps([self.row]*31),json.dumps([dict(self.row,channel="other")]),
                    json.dumps([dict(self.row,public="true")])):
            with self.assertRaises(ValidationError):
                preview(self.key,self.channel,raw)
        _,token = preview(self.key,self.channel,self.payload)
        with self.assertRaises(ValidationError):
            commit(self.key,self.channel.pk,1,"import",True,token+"X")
        PermissionGrant.objects.filter(capability="media.publish").delete()
        with self.assertRaises(PermissionDenied):
            commit(self.key,self.channel.pk,1,"import",True,token)
        self.assertFalse(Material.objects.exists())

    @skipUnless(connection.vendor=="postgresql","row locks")
    def test_race(self):
        _,token = preview(self.key,self.channel,self.payload)
        barrier = Barrier(2)
        def run(_):
            try:
                barrier.wait(timeout=5)
                return commit(self.key,self.channel.pk,1,"import",True,token)
            except ValidationError:
                return 0
            finally:
                close_old_connections()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(run,range(2))),1)
        self.assertEqual(ChannelAudit.objects.count(),2)
        self.assertEqual(Source.objects.count(),1)
