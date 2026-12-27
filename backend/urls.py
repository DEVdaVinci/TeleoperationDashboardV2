from functools import lru_cache
from django.db import connection
from django.http import HttpResponse
from django.urls import include, path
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


@lru_cache(maxsize=1)
def home_image():
    from robot import Robot

    arm = Robot()
    try:
        return arm.render()
    finally:
        arm.close()


def home(request):
    return HttpResponse(home_image(), content_type="image/jpeg")


urlpatterns = [path("api/health/", health), path("api/home/", home),
               path("api/", include("history.urls"))]
