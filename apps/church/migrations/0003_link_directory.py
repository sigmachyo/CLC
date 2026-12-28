from django.db import migrations


def link(apps, schema_editor):
    Entry = apps.get_model("church", "DirectoryEntry")
    for model, field in (("ContactPoint", "contact_id"), ("Location", "location_id")):
        ids = apps.get_model("church", model).objects.values_list("pk", flat=True).iterator()
        for pk in ids:
            Entry.objects.get_or_create(**{field: pk}, defaults={"generation": 1})


class Migration(migrations.Migration):
    dependencies = [("church", "0002_directoryentry_directoryaudit_and_more")]
    operations = [migrations.RunPython(link, migrations.RunPython.noop)]
