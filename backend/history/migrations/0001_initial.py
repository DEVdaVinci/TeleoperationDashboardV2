import uuid

from django.db import migrations, models
from django.db.models.deletion import CASCADE


class Migration(migrations.Migration):
    initial = True
    dependencies = []
    operations = [
        migrations.CreateModel(
            name="Session",
            fields=[
                ("id", models.CharField(max_length=64, primary_key=True, serialize=False)),
                ("owner", models.CharField(db_index=True, max_length=64)),
                ("side", models.CharField(max_length=8)),
                ("source", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("closed_at", models.DateTimeField(null=True)),
                ("settings", models.JSONField(default=dict)),
                ("calibration", models.JSONField(null=True)),
            ],
        ),
        migrations.CreateModel(
            name="Event",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("at_ms", models.PositiveBigIntegerField()),
                ("payload", models.JSONField()),
                ("session", models.ForeignKey(on_delete=CASCADE, related_name="events",
                                              to="history.session")),
            ],
        ),
        migrations.CreateModel(
            name="Recording",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, primary_key=True, serialize=False)),
                ("started_at", models.DateTimeField(auto_now_add=True)),
                ("ended_at", models.DateTimeField(null=True)),
                ("state", models.CharField(default="recording", max_length=16)),
                ("reason", models.CharField(default="", max_length=64)),
                ("writer", models.UUIDField()),
                ("dropped", models.PositiveIntegerField(default=0)),
                ("size_bytes", models.PositiveBigIntegerField(default=0)),
                ("index", models.JSONField(default=list)),
                ("session", models.ForeignKey(on_delete=CASCADE, related_name="recordings",
                                              to="history.session")),
            ],
        ),
    ]
