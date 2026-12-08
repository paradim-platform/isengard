#!/bin/sh
set -e  # Exit immediately if a command exits with a non-zero status.

# When the pod shares /var/log/isengard with a fluent-bit sidecar, everything this container
# prints also goes there: the sidecar ships it to Parseable, and keeps doing so after this container has crashed. rotatelogs echoes it
# to the container's output too (oc logs), and reuses three files of 20 MB in turn (-n 3), emptying each one it goes back to (-T).
if [ -d /var/log/isengard ]; then
    rm -f /tmp/isengard-log.fifo
    mkfifo /tmp/isengard-log.fifo
    rotatelogs -e -n 3 -T /var/log/isengard/isengard.log 20M < /tmp/isengard-log.fifo &
    logger=$!
    exec > /tmp/isengard-log.fifo 2>&1
    # A failing command below ends this shell, the container's first process, whose end stops rotatelogs at once: let it write the
    # error first. Not run once supervisord replaces the shell (exec).
    trap 'status=$?; exec > /dev/null 2>&1; wait "$logger"; exit "$status"' EXIT
fi

# No migrate here: every pod the HPA adds would run it. The deploy runs it once, in a migrate job
# (the migrate service in docker-compose.yaml).

# The nginx directives that send the DICOMweb frames straight from Orthanc, included by nginx.conf: empty unless ORTHANC_NGINX_FRAMES.
python manage.py write_nginx_dicomweb_conf /tmp/nginx

# gunicorn worker processes, read by supervisord.conf. Each holds its own copy of the application in memory.
export GUNICORN_WORKERS="${GUNICORN_WORKERS:-4}"

echo "Starting Supervisor (Nginx + Isengard)..."
exec /usr/bin/supervisord -c /etc/supervisor/conf.d/supervisord.conf
