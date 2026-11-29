import os

from .base import *  # noqa: F401,F403


DEBUG = os.getenv("DJANGO_DEBUG", "true").lower() in {"1", "true", "yes"}
