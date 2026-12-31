"""Temporaeres Test-Settings: nutzt SQLite statt der Prod-MySQL, damit
`manage.py test` ohne DB-Privilegien / MySQL-Netzwerk laeuft."""
from .settings import *  # noqa: F401,F403

DATABASES = {
    'default': {
        'ENGINE': 'django.db.backends.sqlite3',
        'NAME': ':memory:',
    }
}

PASSWORD_HASHERS = ['django.contrib.auth.hashers.MD5PasswordHasher']
EMAIL_BACKEND = 'django.core.mail.backends.locmem.EmailBackend'

# Nie mit echten Schlüsseln aus der .env testen
STRIPE_SECRET_KEY = STRIPE_PUBLIC_KEY = STRIPE_WEBHOOK_SECRET = ''
WORKBENCH_API_KEY = WORKBENCH_OUTBOUND_API_KEY = MCP_API_KEY = ''
OIDC_RP_CLIENT_SECRET = ''
