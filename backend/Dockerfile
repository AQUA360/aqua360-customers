# Versió i commit per al NavSidebar quan la imatge es construeix al servidor (`docker compose
# build`, sense els build args de GitHub): el compose passa el `.git` del servidor com a context
# `gitdir` i aquí se'n treuen. Sense (GitHub Actions), `gitdir` és buit i el fitxer surt buit.
FROM scratch AS gitdir

FROM python:3.10-slim-bookworm AS gitinfo
# Si no es pot instal·lar git (sense accés als repositoris de Debian), el build continua: la
# imatge només porta la data del build, com abans.
RUN (apt-get update && apt-get install -y --no-install-recommends git) \
    || echo "AVÍS: no s'ha pogut instal·lar git; la imatge no portarà la versió"; \
    rm -rf /var/lib/apt/lists/*
# Una release (commit amb etiqueta) no porta branca, com les imatges de GitHub; un altre commit
# porta la darrera release i la branca (o HEAD si no n'hi ha cap que hi apunti).
RUN --mount=type=bind,from=gitdir,target=/repo.git \
    g() { git -c safe.directory='*' --git-dir=/repo.git "$@" 2>/dev/null; }; \
    : > /deploy-git.env; \
    if commit=$(g rev-parse --verify HEAD); then \
        if version=$(g describe --tags --exact-match HEAD); then branch=; \
        else \
            version=$(g describe --tags --abbrev=0 HEAD); \
            branch=$(g symbolic-ref --short -q HEAD \
                || g for-each-ref --points-at HEAD --format='%(refname:lstrip=3)' refs/remotes | grep -vx HEAD | head -n 1); \
            branch=${branch:-HEAD}; \
        fi; \
        printf 'APP_VERSION=%s\nGIT_COMMIT=%s\nGIT_COMMIT_DATE=%s\nGIT_BRANCH=%s\n' \
            "$version" "$commit" "$(g log -1 --format=%cI HEAD)" "$branch" > /deploy-git.env; \
    fi; \
    cat /deploy-git.env

FROM python:3.10-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    libcairo2-dev \
    libpango1.0-dev \
    libgdk-pixbuf-2.0-dev \
    libffi-dev \
    pkg-config \
    gettext \
    tesseract-ocr \
    tesseract-ocr-spa \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.ubuntu.txt /app/requirements.txt
# pip a una versió fixa (els paquets ja ho són a requirements): dues construccions del mateix commit
# han de donar la mateixa imatge.
RUN pip install pip==26.3 && pip install -r /app/requirements.txt

# El client de PostgreSQL (pg_dump, psql) és sempre l'últim, del repositori de PostgreSQL
# (apt.postgresql.org), no el de Debian: un pg_dump més antic que la base no la pot copiar
# («server version mismatch»), i un de més nou sí. Perquè aquesta capa no surti de la memòria cau
# amb un client vell: BUILD_DATE (el passa imatges.yml) canvia a cada build de GitHub, i l'índex del
# repositori (ADD, es torna a baixar a cada build) canvia quan s'hi publica una versió nova, també
# en els builds que es fan al servidor sense BUILD_DATE.
# Si no s'ha pogut llegir el repositori de PostgreSQL, el build falla (no es queda el de Debian).
ARG BUILD_DATE=
ADD https://apt.postgresql.org/pub/repos/apt/dists/bookworm-pgdg/InRelease /tmp/pgdg-InRelease
RUN echo "Client de PostgreSQL, build ${BUILD_DATE}" \
    && apt-get update && apt-get install -y --no-install-recommends postgresql-common \
    && /usr/share/postgresql-common/pgdg/apt.postgresql.org.sh -y \
    && apt-get install -y --no-install-recommends postgresql-client \
    && rm -rf /var/lib/apt/lists/* /tmp/pgdg-InRelease \
    && dpkg-query -W -f='${Version}' postgresql-client | grep -q pgdg \
    && pg_dump --version

COPY . /app/

RUN chmod +x /app/docker-entrypoint.sh \
    && chmod +x /app/docker-celery-worker.sh /app/docker-celery-beat.sh /app/docker-check-writable.sh

# Informació del deploy (versió, commit i data del build) per al NavSidebar. La passa
# .github/workflows/imatges.yml; el context del build no porta .git ni la imatge té git.
# Sense args (build al servidor), la versió i el commit surten de l'etapa `gitinfo`.
# Aquest pas carrega els settings sense .env: DEBUG=True només per a aquesta ordre, perquè
# no exigeixi una SECRET_KEY real (no queda a la imatge; en execució mana el .env).
ARG APP_VERSION=
ARG GIT_COMMIT=
ARG GIT_COMMIT_DATE=
ARG GIT_BRANCH=
ARG BUILD_DATE=
RUN --mount=type=bind,from=gitinfo,source=/deploy-git.env,target=/tmp/deploy-git.env \
    APP_VERSION="$APP_VERSION" GIT_COMMIT="$GIT_COMMIT" GIT_COMMIT_DATE="$GIT_COMMIT_DATE" \
    GIT_BRANCH="$GIT_BRANCH" BUILD_DATE="$BUILD_DATE" DEBUG=True \
    python -m customers.deploy_info /app/deploy_info.json /tmp/deploy-git.env

# El procés no s'executa com a root. L'usuari `app` (uid/gid 1001, fix perquè els volums del
# host hi puguin casar) només és propietari d'on l'aplicació escriu: media i staticfiles (volums
# del compose), logs (el crea settings.py en arrencar), locale (compilemessages de l'entrypoint)
# i /var/lib/celery (estat del celery-beat). El codi queda de root i només de lectura.
# Els volums muntats d'un servidor que ja funcionava com a root s'han de passar a l'usuari 1001
# abans d'arrencar aquesta imatge: `chown -R 1001 docker-data/media docker-data/static`
# (docker-check-writable.sh atura l'arrencada amb aquesta ordre si no s'ha fet).
RUN groupadd --system --gid 1001 app \
    && useradd --system --uid 1001 --gid app --home-dir /home/app --create-home \
       --shell /usr/sbin/nologin app \
    && mkdir -p /app/media /app/staticfiles /app/logs /var/lib/celery \
    && chown -R app:app /app/media /app/staticfiles /app/logs /app/locale /var/lib/celery

USER app

# Prova de salut per a qui aixequi la imatge sense la del docker-compose. La mateixa imatge corre el
# backend, el celery i el consumidor del GMAO: l'script mira quin és el procés. Les migracions de
# l'arrencada poden trigar: fins als 5 minuts els errors no compten.
HEALTHCHECK --interval=30s --timeout=5s --start-period=300s --retries=3 \
    CMD ["python", "/app/docker-healthcheck.py"]

ENTRYPOINT ["/app/docker-entrypoint.sh"]

CMD ["gunicorn", "customers.wsgi:application", "-c", "/app/gunicorn.conf.py"]


