# Aqua360 Customers

Aplicació web de facturació i gestió d’abonats d’aigua. Aquest repositori conté tot el codi necessari per instal·lar-la i executar-la (API, tasques en segon pla, interfície d’usuari i serveis de suport).

## Requisits

- [Docker](https://docs.docker.com/get-docker/) i Docker Compose (inclòs a Docker Desktop).

## Guia ràpida: arrencar amb Docker

### 1. Directori del projecte

```bash
cd /path/al/projecte/aqua360-customers
```

### 2. Variables d’entorn (`.env`)

El `docker-compose.yml` carrega el fitxer `.env` (`env_file`) als serveis `backend`, `celery-worker`, `celery-beat` i `gmao-consumer`, així que **ha d’existir** a l’arrel del projecte:

```bash
cp env.docker.example .env
```

Canvia `SECRET_KEY` per una clau llarga i aleatòria (es pot generar amb `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`): és obligatòria i el `docker compose` no arrenca sense; amb `DEBUG=False` el backend tampoc arrenca amb la clau de l’exemple. `DEBUG` és `False` per defecte; posa `DEBUG=True` només per desenvolupar.

Edita `.env` si cal. Per exemple, si el port **5432** ja el fa servir un PostgreSQL del sistema, defineix `POSTGRES_PORT=5433` (només el port a la màquina host).

Qualsevol variable del `.env` (p. ex. `EMAIL_*`, `MSGRAPH_*`, `DOMAIN_MEDIA`, `CSRF_TRUSTED_ORIGINS`) arriba als contenidors. Les variables de connexió a la BD i a Redis (`DATABASE_*`, `CELERY_BROKER_URL`) les fixa el propi compose, i la resta tenen valor per defecte a `docker-compose.yml`. `ENV` i `LANGUAGE` s’apliquen al build i a l’execució del frontend. El `frontend` no carrega el `.env` sencer (no ha de rebre els secrets del backend): només rep les variables que llista el seu bloc `environment` del `docker-compose.yml`, i una variable nova que llegeixi en engegar s’hi ha d’afegir.

### 3. Construir i arrencar tots els serveis

Abans d’arrencar Compose, tant en un servidor nou com en una instal·lació existent, prepara els volums des del directori del projecte. Executa aquestes ordres com a root (o amb `sudo`); el backend s’executa amb UID/GID `1001:1001`. El canvi recursiu de propietari també cobreix fitxers i subdirectoris creats pels contenidors antics que s’executaven com a root.

```bash
sudo mkdir -p docker-data/media docker-data/static docker-data/sync-control
sudo chown -R 1001 docker-data/media docker-data/static docker-data/sync-control
```

Primera vegada o després de canvis als Dockerfiles o dependències:

```bash
docker compose up --build
```

La primera construcció pot trigar força (imatges base, `pip`, `npm run build`).

Per executar en segon pla:

```bash
docker compose up --build -d
docker compose logs -f
```

### 3.b Si només ha canviat el `.env`

No cal reconstruir imatges si no has tocat Dockerfiles ni dependències.

```bash
docker compose up -d --force-recreate
```

Això recrea els contenidors perquè agafin els nous valors de variables d’entorn.

Si has canviat `NUXT_PUBLIC_API_HOST` (variable usada al build del frontend), llavors si que cal rebuild:

```bash
docker compose up -d --build frontend
```

### 4. Estat dels contenidors

```bash
docker compose ps
```

Tots els serveis haurien d’estar en execució (i `healthy` on correspongui). Tots tenen `restart: unless-stopped`, excepte `gmao-consumer` (`on-failure`: surt sense error si RabbitMQ està desactivat).

| Servei | Funció |
|---|---|
| `db` | PostgreSQL 16 |
| `redis` | Broker de Celery |
| `backend` | API Django |
| `celery-worker` | Tasques en segon pla |
| `celery-beat` | Tasques programades |
| `gmao-consumer` | Consumidor GMAO (`manage.py run_gmao_consumer`). Només amb `COMPOSE_PROFILES=gmao` al `.env` |
| `frontend` | Interfície Nuxt |

### 5. Administració i dades de prova

Amb els serveis en marxa, en un altre terminal (des de l’arrel del projecte no cal fer `cd` al backend si uses `exec` com a sota).

**Entorn de demostració amb Prometeo** — el script `backend/prometeo/reset_db.sh` regenera un món de prova (explotacions, contractes, lectures, etc.):

```bash
docker compose exec backend bash prometeo/reset_db.sh
```

Això executa `flush` sobre la base de dades: **esborra totes les dades** i torna a carregar el conjunt generat per Prometeo. També crea un superusuari i token mitjançant la comanda de gestió `create_superuser_and_token` (vegeu el propi script si voleu canviar credencials).

**Només un superusuari** (sense buidar ni regenerar el món):

```bash
docker compose exec backend python manage.py createsuperuser
```

Per executar el mateix script sense Docker, cal estar dins de `backend/` amb l’entorn Python actiu; vegeu els comentaris al capdamunt de `prometeo/reset_db.sh`.

### 6. URLs

| Què obres              | URL                          |
|------------------------|------------------------------|
| Interfície d’usuari    | http://localhost:3000        |
| Panell d’administració | http://localhost:8000/admin/ |

La interfície web usa l’URL de l’API definida per `NUXT_PUBLIC_API_HOST` (per defecte `http://localhost:8000`). Si la canvies, cal **reconstruir** la imatge corresponent del compose.

### 7. Aturar

```bash
docker compose down
```

Les dades de PostgreSQL es guarden al volum Docker i es conserven entre arrencades. Per eliminar també els volums:

```bash
docker compose down -v
```

## Desplegament a producció (resum)

### Flux recomanat

```bash
git pull
sudo mkdir -p docker-data/media docker-data/static docker-data/sync-control
sudo chown -R 1001 docker-data/media docker-data/static docker-data/sync-control
docker compose build frontend backend celery-worker celery-beat gmao-consumer
docker compose up -d backend
docker compose exec backend python manage.py migrate --noinput
docker compose up -d celery-worker celery-beat gmao-consumer
docker compose up -d frontend
```

### Imatges construïdes a GitHub

En publicar una release, l’acció `.github/workflows/imatges.yml` construeix les imatges del backend i del frontend i les puja a `ghcr.io/aqua360/aqua360-customers-backend` i `ghcr.io/aqua360/aqua360-customers-frontend` amb l’etiqueta de la release (per exemple, `v1.135.00`) i la del commit. Les imatges només porten el codi d’aquest repositori: la configuració de cada client (`.env`) es llegeix en engegar el contenidor.

Per fer servir una versió sense construir res al servidor, posar-la al `.env` i:

```bash
# .env: CUSTOMERS_VERSION=v1.135.00
docker compose pull
sudo mkdir -p docker-data/media docker-data/static docker-data/sync-control
sudo chown -R 1001 docker-data/media docker-data/static docker-data/sync-control
docker compose up -d
```

> **Abans d'actualitzar un desplegament servit només per HTTP** (sense HTTPS, p. ex. xarxa interna per IP), afegiu `HTTPS_ONLY=False` al seu `.env` existent *abans* de recrear els contenidors. Amb `DEBUG=False`, `HTTPS_ONLY` està actiu per defecte (galetes Secure i HSTS) i el navegador no desaria les galetes de sessió per HTTP. Els desplegaments amb HTTPS no necessiten cap canvi.

Tornar enrere és posar la versió anterior i repetir-ho (les migracions no es desfan). Sense `CUSTOMERS_VERSION`, o amb `up --build`, es construeix al servidor com sempre (etiqueta `local-<stack>`, una per stack perquè els stacks d’un mateix servidor no comparteixin imatge).

### Desplegament automatitzat (Ansible)

Els servidors es desplieguen amb el playbook `playbooks/AquaCustomersDocker` del repositori `aqua360-customers-deploy` (`99-all.yaml` els executa tots en ordre, amb l’inventari del client):

| Playbook | Què fa |
|---|---|
| `00-users-workdir` | Usuaris i directori de treball `/var/www/<exploitation>` |
| `01-compose-env` | Copia `docker-compose.yml`, genera el `.env` des de l’inventari i crea `backups/`, `docker-data/`, `backend/` i `frontend/` |
| `02-git-clone` | Clona el codi i executa `docker compose up --build -d` |
| `03-nginx-docker-cloudflare` | Certificats Cloudflare Origin i llocs Nginx cap als ports Docker |
| `04-backup-db` | `backup_db.sh` (`pg_dump` dins el contenidor `db`) i cron de backups |
| `05-copy-backup-to-test` | Còpia diària del darrer backup al servidor de test |
| `06-restore` | `restore.sh` i neteja de BD antigues (retenció de 3 dies). Al servidor de test també crea `docker-data/sync-control/`: els administradors poden desactivar la sincronització nocturna des de l'etiqueta TEST/STAGING i llavors `restore.sh` no restaura |
| `07-readonly-db-user` | Usuari PostgreSQL de només lectura |

Als servidors, els ports del host no són els per defecte (`POSTGRES_PORT=5433`, `REDIS_PORT=6380`, `BACKEND_PORT=8001`, `FRONTEND_PORT=3001`) i es poden canviar per client a l’inventari (`docker_*_port`) perquè diverses explotacions comparteixin servidor. El `docker-compose.yml` d’aquest repositori és el mateix que desplega el playbook.

### Tall de servei: què esperar

- `docker compose build ...` **no** talla servei: només construeix imatges.
- `docker compose up -d ...` pot provocar **microtall** en recrear contenidors (en un sol host i una sola rèplica per servei).
- Durant el `up`, el servei vell pot seguir uns instants, però en el moment del reemplaç hi pot haver uns segons de no disponibilitat.
- Si cal gairebé zero downtime, s’ha de fer blue/green o rolling updates amb reverse proxy/orquestrador.

## Documentació addicional

- Servidor i entorn de desenvolupament sense Docker: `backend/README.md`
- Interfície (Nuxt): `frontend/README.md`
