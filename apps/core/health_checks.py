"""
Orthanc health check for django-health-check (API 4.x).

A check is a dataclass inheriting from HealthCheck that implements `run()`.
The method can be sync or async: here it's async, since the lib runs all
checks in parallel via asyncio.gather.

Reporting a failure = raising an exception:
  - ServiceUnavailable  -> the service is down
  - ServiceWarning      -> the service is running but degraded
"""

import asyncio
import dataclasses
import datetime
import time

from health_check.base import HealthCheck
from health_check.exceptions import ServiceUnavailable

from apps.core.services import orthanc

_PROCESS_START = time.monotonic()


@dataclasses.dataclass
class Uptime(HealthCheck):
    """
    Reports how long the worker has been running, in seconds.
    """

    seconds: float = dataclasses.field(default_factory=lambda: round(time.monotonic() - _PROCESS_START, 1))

    async def run(self):
        """Never raises: an uptime is not a health condition."""


@dataclasses.dataclass
class Orthanc(HealthCheck):
    """
    Checks connectivity to the Orthanc server via /system.
    """

    timeout: datetime.timedelta = dataclasses.field(default=datetime.timedelta(seconds=2), repr=False)

    async def run(self):
        seconds = self.timeout.total_seconds()
        try:
            await asyncio.wait_for(orthanc.ping(seconds), timeout=seconds)
        except TimeoutError as exc:
            raise ServiceUnavailable(f'Orthanc did not respond within {seconds}s') from exc
        except orthanc.OrthancError as exc:
            raise ServiceUnavailable(f'Orthanc unreachable ({type(exc).__name__})') from exc
