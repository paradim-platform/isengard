# Pinned by digest (the multi-arch index): the tag moves with every Debian or Python patch release, the digest doesn't, so two builds
# of the same commit give the same image, and a base image update is a reviewed change. Bump it with:
#   docker buildx imagetools inspect python:3.14-slim
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS builder

# Pinned: a new uv release can't change how the image is built. Bump it with the uv used to write uv.lock.
COPY --from=ghcr.io/astral-sh/uv:0.13.5@sha256:32a7bb39b496babbd997b0a39a4d66c126bdaf5661b302bf6f06abda8deca6ff /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.base \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_DEV=1

WORKDIR /app

# The image installs the versions locked in uv.lock, the ones the tests ran against, not the newest ones at build time.
COPY pyproject.toml uv.lock /app/

RUN uv sync --frozen --no-install-project

COPY manage.py README.md /app/
COPY config /app/config
COPY apps /app/apps
COPY theme /app/theme
COPY locale /app/locale
COPY docker/entrypoint.sh /app/entrypoint.sh

RUN uv sync --frozen

RUN uv run python manage.py tailwind install
RUN uv run python manage.py tailwind build \
    && uv run python manage.py collectstatic --noinput

# --- Runtime stage ---
FROM python:3.14-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f AS runner

# apache2-utils: rotatelogs, which writes the container's output to the files the fluent-bit sidecar ships (entrypoint.sh).
# upgrade: the Debian security fixes published since the pinned base image was built (an image scan reports a
# fixed HIGH or CRITICAL CVE; Docker rebuilds python:3.14-slim days after Debian ships a fix). Only the base image is pinned, then:
# the same commit built twice may differ by a security update. The layer's cache key is this line and the base image, never what
# Debian has published since: build this stage with --no-cache-filter runner, or a daemon that cached it once would
# keep its packages for good (apache2-utils 2.4.69 and CVE-2026-119618, fixed in 2.4.71, on 2026-11-12).
# pip is removed: nothing uses it at runtime (uv built /app/.venv, which has no pip), and the packages pip vendors (urllib3, msgpack,
# setuptools) are what the image scan would otherwise report.
# nginx comes from nginx.org's mainline repository, not Debian's: trixie's 1.26 lags upstream, and the institution's scan asks for
# an nginx past the CVEs of nginx.org's advisories (1.31.11 fixes those up to 1.31.10). The pin (Pin-Priority 900, what nginx.org
# documents) keeps Debian's nginx out; each build takes the latest mainline, as apt-get upgrade does for the rest, and the
# dpkg --compare-versions check fails the build below the version the scan requires. The signing key is pinned by its sum; its three
# fingerprints are those of https://nginx.org/en/linux_packages.html (8540A6F1…B49F6B46, 573BFD6B…7BD9BF62, 9E9BE90E…8D88A2B3).
ADD --checksum=sha256:55385da31d198fa6a5012d40ae98ecb272a6c4e8fffffba94719ffd3e87de37a https://nginx.org/keys/nginx_signing.key /etc/apt/keyrings/nginx.asc
RUN printf '%s\n' \
        'Types: deb' \
        'URIs: https://nginx.org/packages/mainline/debian' \
        'Suites: trixie' \
        'Components: nginx' \
        'Signed-By: /etc/apt/keyrings/nginx.asc' \
        > /etc/apt/sources.list.d/nginx.sources \
    && printf '%s\n' \
        'Package: *' \
        'Pin: origin nginx.org' \
        'Pin: release o=nginx' \
        'Pin-Priority: 900' \
        > /etc/apt/preferences.d/99nginx \
    && chmod 644 /etc/apt/keyrings/nginx.asc \
    && apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
    apache2-utils \
    nginx \
    supervisor \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' nginx)" ge 1.31.11 \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip uninstall --yes pip

# MALLOC_ARENA_MAX: glibc opens a memory arena per thread, and the threads of asyncio.to_thread and sync_to_async (ZIP, STOW-RS, ORM)
# each kept their own peak. Two arenas bound that growth, as Orthanc's MallocArenaMax does.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.prod \
    MALLOC_ARENA_MAX=2 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/manage.py /app/manage.py
COPY --from=builder /app/config /app/config
COPY --from=builder /app/apps /app/apps
COPY --from=builder /app/theme /app/theme
COPY --from=builder /app/locale /app/locale
COPY --from=builder /app/staticfiles /app/staticfiles
COPY --from=builder /app/entrypoint.sh /app/entrypoint.sh

# The license, the authors and the third-party notices (AGPL-3.0, THIRD-PARTY-NOTICES.txt), with the image that distributes them.
COPY LICENSE AUTHORS THIRD-PARTY-NOTICES.txt /usr/share/doc/isengard/

COPY docker/nginx.conf /etc/nginx/nginx.conf
COPY docker/supervisord.conf /etc/supervisor/conf.d/supervisord.conf

RUN chmod +x /app/entrypoint.sh

# Not root, as on OpenShift, which runs the container as an arbitrary UID of group 0 whatever USER says: docker-compose gets the same
# protection. Everything the container writes goes to /tmp (nginx.conf, entrypoint.sh, settings.THUMBNAILS) or to the /var/log/isengard
# volume; /app stays read-only. Numeric, so that a runAsNonRoot policy can check it without reading /etc/passwd.
RUN useradd --uid 1001 --gid 0 --no-create-home --home-dir /app --shell /usr/sbin/nologin isengard
USER 1001

EXPOSE 8080

ENTRYPOINT ["/app/entrypoint.sh"]