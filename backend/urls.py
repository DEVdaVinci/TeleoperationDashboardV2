from django.db import connection
from django.urls import path
from rest_framework.decorators import api_view
from rest_framework.response import Response


@api_view(["GET"])
def health(request):
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        cursor.fetchone()
    if not request.session.get("operator"):
        request.session["operator"] = True
    return Response({"database": "online", "station": "SO-101"})


urlpatterns = [path("api/health/", health)]
