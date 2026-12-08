import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.prod')

django_application = get_asgi_application()

from apps.core.services import orthanc  # noqa: E402  (needs the settings loaded by get_asgi_application)


async def application(scope, receive, send):
    """Django, plus the ASGI lifespan Django does not handle: the worker's Orthanc client is closed at shutdown."""
    if scope['type'] != 'lifespan':
        return await django_application(scope, receive, send)
    while True:
        message = await receive()
        if message['type'] == 'lifespan.startup':
            await send({'type': 'lifespan.startup.complete'})
        elif message['type'] == 'lifespan.shutdown':
            await orthanc.aclose()
            await send({'type': 'lifespan.shutdown.complete'})
            return
