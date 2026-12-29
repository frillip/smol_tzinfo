"""Production WSGI entry point for the SmolTzinfo web service."""

from smol_tzinfo.app import create_app

app = create_app()
