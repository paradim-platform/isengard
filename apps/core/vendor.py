"""The third-party front-end libraries served by Isengard itself, from ``apps/core/static/vendor/`` (whitenoise).

No page loads a script or a stylesheet from a CDN (``unpkg.com``, ``cdn.jsdelivr.net``): a CDN compromise, a DNS or BGP hijack, or a
change of the content published under the same version would run foreign code on every signed-in page. Swagger UI comes from
django-ninja's own static files (``ninja`` is in INSTALLED_APPS). ``test_static_assets`` checks that the pages load nothing from a
third-party host and that each vendored file still matches the hash recorded here.

To upgrade a library:

1. download the new file from its source URL, under its versioned name, into ``apps/core/static/vendor/``
   (``curl -sSLo apps/core/static/vendor/htmx-<version>.min.js https://unpkg.com/htmx.org@<version>/dist/htmx.min.js``);
   a minified file that ends with a ``sourceMappingURL`` comment needs its ``.map`` next to it, under the very name the comment gives,
   or ``collectstatic`` (manifest storage) fails;
2. record its hash: ``openssl dgst -sha384 -binary <file> | openssl base64 -A``, and update MANIFEST (name, source URL, ``sha384-…``);
3. point the template at the new name (``theme/templates/base.html``, ``theme/templates/allauth/layouts/base.html``,
   ``apps/albums/templates/partials/tomselect_users.html``), and remove the previous version;
4. run ``uv run python manage.py test apps.core.tests.test_static_assets``.
"""

# name under static/vendor/ → (source URL, subresource integrity hash of the file as published there)
MANIFEST: dict[str, tuple[str, str]] = {
    'htmx-2.0.4.min.js': (
        'https://unpkg.com/htmx.org@2.0.4/dist/htmx.min.js',
        'sha384-HGfztofotfshcF7+8n44JQL2oJmowVChPTg48S+jvZoztPfvwD79OC/LTtG6dMp+',
    ),
    'tom-select-2.4.3.complete.min.js': (
        'https://cdn.jsdelivr.net/npm/tom-select@2.4.3/dist/js/tom-select.complete.min.js',
        'sha384-A4TlP4zHVPP9oVIQ8pTVaV6MhvBkDx1sRpmEUfAlO5e7xpodrdr6uNmUV7alXAWW',
    ),
    'tom-select-2.4.3.min.css': (
        'https://cdn.jsdelivr.net/npm/tom-select@2.4.3/dist/css/tom-select.min.css',
        'sha384-EIA8J01pb+PXiVYnDYseaCki0ke5k3Z/QNbhj0nU+Uso0kvSYdFnQB3G6ia7lU+Y',
    ),
    # The source maps the two tom-select files name in their last line, under that very name (not versioned: the comment is not).
    'tom-select.complete.min.js.map': (
        'https://cdn.jsdelivr.net/npm/tom-select@2.4.3/dist/js/tom-select.complete.min.js.map',
        'sha384-+fbnAYPBlRFg4udRLgEycIHMzN8DzCpFqqRWh/5BQEFQnRNpjtfjPZnrbVkMPfdE',
    ),
    'tom-select.min.css.map': (
        'https://cdn.jsdelivr.net/npm/tom-select@2.4.3/dist/css/tom-select.min.css.map',
        'sha384-RFvBWTzaLm9IGAPxSpEgiMbP56g41e1mHvUaJGxY4ZX7mnIWTZaUNnn4cor3ngXf',
    ),
}
