
"""Uvicorn entry point for the standalone material checklist gateway."""
from checklist.app import create_app


app = create_app()
