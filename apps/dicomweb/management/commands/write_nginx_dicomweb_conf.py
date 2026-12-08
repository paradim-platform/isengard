import os

from django.core.management.base import BaseCommand

from apps.dicomweb import nginx
from apps.external_viewer import nginx as external_viewer_nginx


class Command(BaseCommand):
    help = (
        'Write the nginx directives that send the frames of the album tokens and of the external viewer straight from Orthanc '
        '(apps/dicomweb/nginx.py, apps/external_viewer/nginx.py), included by docker/nginx.conf.'
    )

    def add_arguments(self, parser):
        parser.add_argument('directory')

    def handle(self, *args, directory, **options):
        os.makedirs(directory, exist_ok=True)
        for name, content in ((nginx.HTTP_CONF, nginx.http_conf()), (nginx.SERVER_CONF, nginx.server_conf() + external_viewer_nginx.server_conf())):
            # It holds Orthanc's credentials: readable by the container's user only.
            fd = os.open(os.path.join(directory, name), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w') as conf:
                conf.write(content)
        self.stdout.write(f'Wrote {nginx.HTTP_CONF} and {nginx.SERVER_CONF} in {directory}.')
