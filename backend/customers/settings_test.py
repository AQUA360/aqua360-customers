from .settings import *
from decouple import config

DEBUG = False

# Els límits de l'OV compten en memòria a les proves, encara que hi hagi OV_THROTTLE_REDIS_URL:
# així `cache.clear()` els reinicia i no es toca cap Redis compartit.
CACHES.pop("throttle", None)

# Mateix PostgreSQL de sempre. Si TEST_SCHEMA_FILE apunta a un .sql ja migrat,
# customers.test_db el restaura i es salta l'històric de migracions.
DATABASES["default"] = {
        'ENGINE': 'customers.test_db',
        'NAME': config('DATABASE_NAME_TEST', default='test_db'),
        'USER': config('DATABASE_USER', default='user_test'),
        'PASSWORD': config('DATABASE_PASSWORD', default='password_test'),
        'HOST': config('DATABASE_HOST', default='localhost'),
        'PORT': config('DATABASE_PORT', cast=int, default=5432),
    }
# Control d'accés per dispositiu i adreça: desactivat a les proves en general (molts tests fan
# login repetit sense dispositiu); els seus tests l'activen amb override_settings.
LOGIN_ACCESS_CONTROL = False
