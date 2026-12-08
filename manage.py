#!/usr/bin/env python
"""Django's command-line utility for administrative tasks."""

import multiprocessing
import os
import sys


def main():
    """Run administrative tasks."""
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings.dev')
    if sys.argv[1:2] == ['test']:
        # Django 5.2's parallel runner only knows fork and spawn, and falls back to a single process under
        # forkserver (Python 3.14's default on Linux). Spawn works the same on Linux and macOS.
        multiprocessing.set_start_method('spawn')
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Couldn't import Django. Are you sure it's installed and available on your PYTHONPATH environment variable? Did you forget to activate a virtual environment?"
        ) from exc
    execute_from_command_line(sys.argv)


if __name__ == '__main__':
    main()
