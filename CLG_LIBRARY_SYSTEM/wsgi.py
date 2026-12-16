"""Production entry point:   gunicorn wsgi:app --workers 1 --threads 4"""
from app import create_app

app = create_app()
