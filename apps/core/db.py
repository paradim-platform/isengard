from asgiref.sync import sync_to_async
from django.db import close_old_connections


async def release_db_connection() -> None:
    """Gives the request's database connection back now (to the pool in production), as Django does once the response is sent.

    For streamed responses: a WADO-RS retrieve or a ZIP download can relay Orthanc data for minutes, and would otherwise keep a
    pooled connection the whole time, leaving the worker's other requests waiting for one. A later query takes a connection again.
    """
    await sync_to_async(close_old_connections)()
