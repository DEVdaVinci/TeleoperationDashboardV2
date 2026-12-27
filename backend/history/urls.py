import base64

from django.conf import settings
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import path
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .archive import read_frame
from .models import Recording, Session, WRITER
from .service import owner_id


def owner(request):
    key = request.session.session_key
    if not key or not request.session.get("operator"):
        raise Http404
    return owner_id(key)


def describe(recording):
    interrupted = recording.writer != WRITER and recording.state == "recording"
    return {"id": recording.id, "started_at": recording.started_at, "ended_at": recording.ended_at,
            "state": "incomplete" if interrupted else recording.state,
            "reason": "interrupted" if interrupted else recording.reason,
            "frames": len(recording.index), "size_bytes": recording.size_bytes,
            "duration_ms": recording.index[-1]["ms"] if recording.index else 0,
            "dropped": recording.dropped}


def summary(session):
    return {"id": session.id, "side": session.side, "source": session.source,
            "created_at": session.created_at, "closed_at": session.closed_at,
            "settings": session.settings, "calibration": session.calibration,
            "recordings": [describe(r) for r in session.recordings.all()]}


@never_cache
@api_view(["GET"])
def sessions(request):
    if not request.session.get("operator"):
        return Response([])
    rows = Session.objects.filter(owner=owner(request)).prefetch_related("recordings")
    return Response([summary(row) for row in rows.order_by("-created_at")])


@never_cache
@api_view(["GET"])
def detail(request, session):
    row = get_object_or_404(Session, pk=session, owner=owner(request))
    return Response({**summary(row), "events": list(row.events.order_by("pk").values("at_ms", "payload"))})


@never_cache
@api_view(["GET"])
def replay(request, recording, index=None):
    row = get_object_or_404(Recording, pk=recording, session__owner=owner(request))
    if index is None:
        return Response({**describe(row), "index": [{"ms": i["ms"], "frame": i["frame"]}
                                                    for i in row.index]})
    if index >= len(row.index):
        raise Http404
    entry = row.index[index]
    try:
        telemetry, camera, robot = read_frame(settings.RECORDING_ROOT, row.id, entry)
    except (OSError, ValueError):
        return Response({"detail": "Saved frame incomplete or unavailable"}, status=410)

    def jpeg(data):
        return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")

    return Response({"ms": entry["ms"], "telemetry": telemetry,
                     "camera": jpeg(camera), "robot": jpeg(robot)})


urlpatterns = [
    path("sessions/", sessions),
    path("sessions/<str:session>/", detail),
    path("recordings/<uuid:recording>/", replay),
    path("recordings/<uuid:recording>/<int:index>/", replay),
]
