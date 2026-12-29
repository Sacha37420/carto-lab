"""
Settings pour Carto Lab.
Les variables sensibles sont lues depuis le fichier .env via python-decouple.
"""
from decouple import config

# ── Sécurité ──────────────────────────────────────────────────────────────────
SECRET_KEY = config('SECRET_KEY', default='django-insecure-carto_lab-change-in-production')
# Clé du coffre (api/fields.py — clé Météo-France de chaque utilisateur) —
# distincte de SECRET_KEY, sans valeur par défaut : un secret chiffré ne doit
# jamais dépendre d'une clé qu'on fait tourner.
VAULT_ENCRYPTION_KEY = config('VAULT_ENCRYPTION_KEY')
DEBUG = config('DEBUG', default=False, cast=bool)
ALLOWED_HOSTS = config('ALLOWED_HOSTS', default='*').split(',')

# ── Reverse proxy (Caddy) ──────────────────────────────────────────────────────
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True
FORCE_SCRIPT_NAME = config('SCRIPT_NAME', default='')

import os
# ── Applications ──────────────────────────────────────────────────────────────
# ── Répertoires de templates ──────────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALLED_APPS = [
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.gis',        # GeoDjango — types géométriques, ORM spatial
    'rest_framework',
    'corsheaders',
    'drf_spectacular_sidecar',
    'drf_spectacular',
    'api',
]

# ── Middleware ─────────────────────────────────────────────────────────────────
MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.common.CommonMiddleware',
]

ROOT_URLCONF = 'config.urls'
WSGI_APPLICATION = 'config.wsgi.application'

# ── Base de données ────────────────────────────────────────────────────────────
# Instance PostGIS partagée du lab ('postgis' / dev-postgis, infra/docker-compose.yml),
# PAS l'instance 'postgres' partagée par les autres apps (pas de PostGIS dessus).
# Mot de passe sous POSTGIS_PASSWORD : clé distincte de DB_PASSWORD pour que
# reset_url.sh la propage sans jamais interférer avec les apps sur 'postgres'.
_DB_SCHEMA = config('DB_SCHEMA', default='carto_lab')

DATABASES = {
    'default': {
        # PostGIS : moteur spatial GeoDjango (superset du backend postgresql).
        'ENGINE': 'django.contrib.gis.db.backends.postgis',
        'HOST':     config('DB_HOST',     default='postgis'),
        'PORT':     config('DB_PORT',     default=5432, cast=int),
        'NAME':     config('DB_NAME',     default='gisdb'),
        'USER':     config('DB_USER',     default='gisuser'),
        'PASSWORD': config('POSTGIS_PASSWORD', default='devpassword'),
        'OPTIONS': {
            # Tables applicatives isolées dans le schéma dédié ; public en second
            # pour l'extension PostGIS (types/fonctions ST_*) et le schéma carto_public.
            'options': f'-c search_path={_DB_SCHEMA},public',
        },
    }
}

DB_SCHEMA = _DB_SCHEMA
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'
USE_TZ = True

# ── Rasters (Layer.raster_path) — stockage délégué à l'app storage ─────────────
# Les rasters ne sont plus servis localement (ancien MEDIA_ROOT/MEDIA_URL,
# retiré — voir CLAUDE.md racine, section stockage de fichiers partagé du lab).
# Un seul partage 'carto-lab' (required_groups='developers', même modèle
# d'accès "carte commune" que l'app elle-même), provisionné une fois via
# `manage.py create_group_share` côté storage — cf. api/storage_client.py.
STORAGE_INTERNAL_URL = config('STORAGE_INTERNAL_URL', default='http://storage-backend:8000')
STORAGE_NAMESPACE = config('STORAGE_NAMESPACE', default='carto-lab')

# ── Celery / file de tâches asynchrones ────────────────────────────────────────
CELERY_BROKER_URL = config('CELERY_BROKER_URL', default='redis://redis:6379/0')
CELERY_RESULT_BACKEND = config('CELERY_RESULT_BACKEND', default='redis://redis:6379/1')
CELERY_TASK_TRACK_STARTED = True
CELERY_ACCEPT_CONTENT = ['json']
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
# Redis pour le stockage éphémère des clés API Météo-France (jamais en base) :
# réutilise le broker Celery, base 2.
REDIS_SECRETS_URL = config('REDIS_SECRETS_URL', default='redis://redis:6379/2')

# ── Météo-France (API Données Climatologiques - DPClim) ────────────────────────
METEOFRANCE_BASE_URL = config(
    'METEOFRANCE_BASE_URL',
    default='https://public-api.meteofrance.fr/public/DPClim/v1',
)
# Portail OAuth2 : échange l'identifiant applicatif (Basic client_id:client_secret)
# contre un jeton d'accès Bearer de courte durée (~1h). DPClim n'accepte QUE ce
# jeton en Authorization: Bearer — jamais l'identifiant applicatif directement,
# et jamais en header `apikey` (vérifié en direct, cf. meteo_client.py).
METEOFRANCE_TOKEN_URL = config(
    'METEOFRANCE_TOKEN_URL',
    default='https://portail-api.meteofrance.fr/token',
)
# Espacement minimal (secondes) entre deux appels DPClim consécutifs. Vérifié en
# direct : ~58 appels rapprochés déclenchent un 429 (throttling WSO2), qui impose
# ensuite une pénalité d'attente (~45s-1min observées) avant de pouvoir rappeler —
# largement plus coûteuse que l'espacement régulier qui évite de la déclencher.
# 1.2s ≈ 50 req/min, sous le seuil observé (~58-60/min) avec marge de sécurité.
METEOFRANCE_MIN_INTERVAL = config('METEOFRANCE_MIN_INTERVAL', default=1.2, cast=float)

# ── Publication OGC API – Features / QGIS (Lot 4) ──────────────────────────────
# Schéma dédié aux couches publiables + rôle Postgres read-only strictement scopé.
CARTO_PUBLIC_SCHEMA = 'carto_public'
CARTO_READER_USER = config('CARTO_READER_USER', default='carto_reader')
CARTO_READER_PASSWORD = config('CARTO_READER_PASSWORD', default='')
if '__' in DB_SCHEMA:
    # Essai du lab (/dev-<uid>, schéma `carto_lab__…`) : carto_public et le rôle carto_reader sont ceux de
    # l'app EN SERVICE. L'essai publie dans son propre schéma et ne touche à aucun rôle (0006 ne fait rien).
    CARTO_PUBLIC_SCHEMA = DB_SCHEMA
    CARTO_READER_USER = DATABASES['default']['USER']
    CARTO_READER_PASSWORD = ''
# Chemin Caddy du service pg_featureserv (derrière oauth2-proxy) et URL publique.
OGC_SERVICE_PATH = config('OGC_SERVICE_PATH', default='carto-ogc')
DOMAIN = config('DOMAIN', default='')

# ── Limites d'upload (sécurité — cf. to_do « Uploads : valider strictement ») ──
MAX_UPLOAD_BYTES = config('MAX_UPLOAD_BYTES', default=104857600, cast=int)  # 100 Mo
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_BYTES
FILE_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_BYTES
# Nombre de champs de formulaire (un import volumineux crée beaucoup d'entités,
# mais l'upload lui-même reste un seul fichier — garde une marge raisonnable).
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10000

# ── Django REST Framework ──────────────────────────────────────────────────────
REST_FRAMEWORK = {
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'api.authentication.KeycloakJWTAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
}

# ── Keycloak ───────────────────────────────────────────────────────────────────
KEYCLOAK_ISSUER_URI = config(
    'KEYCLOAK_ISSUER_URI',
    default='http://keycloak:8080/realms/ssolab',
)
KEYCLOAK_CLIENT_ID = config('KEYCLOAK_CLIENT_ID', default='swagger-ui')
# Groupes autorisés à utiliser l'API, séparés par des virgules. Vide ⇒ toute
# personne authentifiée sur ce client passe. Renseigné par create-app-client.sh
# à partir de --require-group.
KEYCLOAK_REQUIRED_GROUPS = config('KEYCLOAK_REQUIRED_GROUPS', default='')
# Prefer building the public issuer from KEYCLOAK_PUBLIC_URL + KEYCLOAK_REALM
# (so we don't introduce a separate KEYCLOAK_PUBLIC_ISSUER_URI variable).
KEYCLOAK_PUBLIC_URL = config('KEYCLOAK_PUBLIC_URL', default=None)
KEYCLOAK_REALM = config('KEYCLOAK_REALM', default=None)

# Construct the issuer URL for the Swagger UI. If both public URL and realm are
# provided, use them to form the WAN-facing issuer (e.g. https://host:port/realms/realm).
# Otherwise fall back to the internal KEYCLOAK_ISSUER_URI value.
if KEYCLOAK_PUBLIC_URL and KEYCLOAK_REALM:
    _KEYCLOAK_ISSUER_FOR_UI = f"{KEYCLOAK_PUBLIC_URL.rstrip('/')}/realms/{KEYCLOAK_REALM}"
else:
    _KEYCLOAK_ISSUER_FOR_UI = KEYCLOAK_ISSUER_URI

SPECTACULAR_SETTINGS = {
    'TITLE': 'Carto Lab API',
    'DESCRIPTION': 'Documentation interactive OpenAPI/Swagger',
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SECURITY': [{'BearerAuth': []}],
    'COMPONENTS': {
        'securitySchemes': {
            'BearerAuth': {
                'type': 'oauth2',
                'flows': {
                    'authorizationCode': {
                        'authorizationUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/auth',
                        'tokenUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/token',
                        'scopes': {
                            'openid': 'OpenID Connect scope',
                            'profile': 'Profile scope',
                            'email': 'Email scope',
                        },
                    }
                }
            }
        }
    },
    # Swagger UI servi localement (paquet drf-spectacular-sidecar, route
    # api/docs/sidecar/ de config/urls.py) — jamais un CDN en `@latest`.
    'SWAGGER_UI_DIST': f'{FORCE_SCRIPT_NAME}/api/docs/sidecar',
    'SWAGGER_UI_FAVICON_HREF': f'{FORCE_SCRIPT_NAME}/api/docs/sidecar/favicon-32x32.png',
    'SWAGGER_UI_OAUTH2_CONFIG': {
        'clientId': KEYCLOAK_CLIENT_ID,
        'usePkceWithAuthorizationCodeGrant': True,
        'scope': 'openid profile email',
        'authorizationUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/auth',
        'tokenUrl': f'{_KEYCLOAK_ISSUER_FOR_UI}/protocol/openid-connect/token',
        'oauth2RedirectUrl': f'{FORCE_SCRIPT_NAME}/api/docs/oauth2-redirect.html',
    },
    'POSTPROCESSING_HOOKS': [
        'config.spectacular_hooks.add_bearer_security',
    ],
}

# ── CORS ───────────────────────────────────────────────────────────────────────
# En développement (DEBUG=True), toutes les origines sont autorisées.
# En production, les origines sont dérivées automatiquement depuis SERVER_URL_WAN/LAN + PORT_FRONTEND,
# ou surchargées via CORS_ALLOWED_ORIGINS (comma-separated).
CORS_ALLOW_ALL_ORIGINS = DEBUG

if not DEBUG:
    _cors_explicit = config('CORS_ALLOWED_ORIGINS', default='')
    _cors_list = [s for s in _cors_explicit.split(',') if s]
    if not _cors_list:
        _fport = config('PORT_FRONTEND', default='')
        _wan = config('SERVER_URL_WAN', default='')
        _lan = config('SERVER_URL_LAN', default='')
        _local = config('FRONTEND_URL', default='')
        for _o in [_local,
                   f"{_wan}:{_fport}" if _wan and _fport else '',
                   f"{_lan}:{_fport}" if _lan and _fport else '']:
            if _o and _o not in _cors_list:
                _cors_list.append(_o)
    CORS_ALLOWED_ORIGINS = _cors_list
else:
    CORS_ALLOWED_ORIGINS = []

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [os.path.join(BASE_DIR, 'templates')],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]
