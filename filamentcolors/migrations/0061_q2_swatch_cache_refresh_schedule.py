from django.db import migrations
from django.utils import timezone

SCHEDULE_NAME = "FilamentColors published swatch cache refresh"
TASK_FUNCTION = "filamentcolors.tasks.refresh_published_swatch_caches"


def create_cache_refresh_schedule(apps, schema_editor):
    schedule_model = apps.get_model("django_q", "Schedule")
    schedule_model.objects.using(schema_editor.connection.alias).update_or_create(
        name=SCHEDULE_NAME,
        defaults={
            "func": TASK_FUNCTION,
            "hook": None,
            "args": None,
            "kwargs": None,
            "schedule_type": "H",
            "minutes": None,
            "repeats": -1,
            "next_run": timezone.now(),
            "cron": None,
            "task": None,
            "cluster": None,
            "intended_date_kwarg": None,
        },
    )


def remove_cache_refresh_schedule(apps, schema_editor):
    schedule_model = apps.get_model("django_q", "Schedule")
    schedule_model.objects.using(schema_editor.connection.alias).filter(
        name=SCHEDULE_NAME,
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("django_q", "0019_alter_task_options_alter_ormq_key_alter_ormq_lock_and_more"),
        ("filamentcolors", "0060_sociallink_variant"),
    ]

    operations = [
        migrations.RunPython(
            create_cache_refresh_schedule,
            remove_cache_refresh_schedule,
        ),
    ]
