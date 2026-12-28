"""Optional synthetic print round trip. Requires poppler and zxing-cpp."""
from io import BytesIO
from subprocess import run

import zxingcpp
from PIL import Image
from django.test import TransactionTestCase, override_settings
from apps.accounts.tests import SANDBOX
from apps.registration import test_tickets


@override_settings(**SANDBOX,ENABLE_REGISTRATION_SANDBOX=True)
class PrintRoundTrip(TransactionTestCase):
    setUp=test_tickets.TicketTests.setUp
    proof=test_tickets.TicketTests.proof

    def test_print(self):
        pdf=self.guest.get(self.base+"1.pdf",secure=True).content
        qr=self.guest.get(self.base+"1.png",secure=True).content
        text=run(["pdftotext","-","-"],input=pdf,capture_output=True,check=True).stdout.decode()
        self.assertIn(self.ticket.number,text)
        self.assertIn(self.meeting.event.title,text)
        self.assertNotIn(self.email,text)
        raster=run(["pdftoppm","-singlefile","-r","150","-png","-"],input=pdf,capture_output=True,check=True).stdout
        for image in (qr,raster):
            result=zxingcpp.read_barcode(Image.open(BytesIO(image)))
            self.assertTrue(result and result.text==self.token)
        print(f"PDF {len(pdf)} bytes, PNG {len(qr)} bytes, 150 dpi decoded")
