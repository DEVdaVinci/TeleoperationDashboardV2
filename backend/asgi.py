import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")
http = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter
from channels.security.websocket import OriginValidator
from channels.sessions import SessionMiddlewareStack
from django.urls import path

from media import Camera
from station import Operator, Preview

sockets = URLRouter([
    path("ws/control/", Operator.as_asgi()),
    path("ws/camera/", Camera.as_asgi()),
    path("ws/preview/", Preview.as_asgi()),
])
application = ProtocolTypeRouter({
    "http": http,
    "websocket": OriginValidator(SessionMiddlewareStack(sockets),
                                 ["http://localhost:5173", "http://127.0.0.1:5173"]),
})
