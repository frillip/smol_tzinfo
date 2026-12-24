"""Production WSGI entry point for the smol_tzinfo web service."""

from smol_tzinfo.app import create_app

app = create_app()
