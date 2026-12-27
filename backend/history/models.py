import uuid

from django.db import models

# One operator and one ASGI process per station. A previous process cannot
# finish writing its open recording after a restart.
WRITER = uuid.uuid4()


class Session(models.Model):
    id = models.CharField(primary_key=True, max_length=64)
    owner = models.CharField(max_length=64, db_index=True)
    side = models.CharField(max_length=8)
    source = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    closed_at = models.DateTimeField(null=True)
    settings = models.JSONField(default=dict)
    calibration = models.JSONField(null=True)


class Event(models.Model):
    session = models.ForeignKey(Session, related_name="events", on_delete=models.CASCADE)
    at_ms = models.PositiveBigIntegerField()
    payload = models.JSONField()


class Recording(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    session = models.ForeignKey(Session, related_name="recordings", on_delete=models.CASCADE)
    started_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True)
    state = models.CharField(max_length=16, default="recording")
    reason = models.CharField(max_length=64, default="")
    writer = models.UUIDField()
    dropped = models.PositiveIntegerField(default=0)
    size_bytes = models.PositiveBigIntegerField(default=0)
    index = models.JSONField(default=list)
