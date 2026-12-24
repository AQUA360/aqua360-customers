# API de l'Oficina Virtual (OV) — documentació OpenAPI

Especificació OpenAPI 3.0 dels endpoints de l'Oficina Virtual, per a integradors.
Es pot importar a [Swagger Editor](https://editor.swagger.io), Postman o Redoc.

| Idioma | Fitxer |
|---|---|
| Castellà | [`openapi.yaml`](openapi.yaml) |
| Català | [`openapi.ca.yaml`](openapi.ca.yaml) |

## Mantenir les dues versions

**Qualsevol canvi a l'API de l'OV s'ha de fer a les dues versions** en el mateix
canvi: endpoints, paràmetres, esquemes, respostes, exemples i textos.

- Només es tradueixen els textos (`description`, `summary`, `title`, la introducció
  d'`info` i els noms de les etiquetes). Les claus, rutes, noms de camps, enums i
  exemples són idèntics a les dues versions: els exemples reprodueixen literalment
  el que retorna l'API.
- [`test_openapi_consistency.py`](test_openapi_consistency.py) ho comprova a les
  proves del backend: a cada versió, la taula de resum ha de quadrar amb `paths:`, i
  les dues versions han de tenir exactament la mateixa estructura. Si s'afegeix un
  endpoint o un camp només a una de les dues, el test falla.

## Talls públics (`GET /ov/supply-cuts/`)

Publica els talls planificats i accidentals (llei SAC) amb un criteri de «només el que és públic»:

- **Una sola font** (`service/utils/supply_cut_public_service.py`) per a l'endpoint i per a
  l'exportació a Excel de la pantalla de talls: mateixos talls i mateixes columnes.
- **Quins talls:** de Giswater, vius, amb motiu temporal, que afecten més d'un punt de Customers o
  més d'una connexió segons Giswater, i iniciats en els últims 30 dies (`PUBLIC_SUPPLY_CUTS_DAYS`)
  o futurs.
- **Quines dades:** motiu, estat, dates, explotacions, carrers amb rang de números i números dels
  contractes vigents afectats. Cap titular, identificador de punt ni coordenada. Els números de
  contracte identifiquen abonats: l'OV no els ha de mostrar a tothom, només fer-los servir per saber
  si el contracte d'un usuari està afectat. Si l'Excel es publica, cal treure'n abans la columna
  de contractes i totes les de la seva dreta (les llistes llargues continuen en columnes sense
  capçalera).
- **Accés:** com la resta de l'OV (token del grup `ov`, signatura segons el mode i límit general
  de peticions). Que un tall sigui públic vol dir que l'OV el pot mostrar, no que l'API sigui oberta.

El detall de paràmetres, criteris i camps és a l'especificació OpenAPI.

## Signatura de les peticions (X-OV-Client / X-OV-Signature)

Aquesta secció és autosuficient: no cal llegir el codi del backend per implementar el client.

Segons `OV_SECURITY_MODE` (`false`, `debug` o `true`), les peticions de l'OV a `/ov/...` han de dur,
a més del token (`Authorization: Token <token>`), dues capçaleres. `/auth/login/` **no** porta
signatura i no es veu afectat per cap mode.

### Capçaleres

- `X-OV-Client`: identificador de l'abonat. 1 a 64 caràcters `[A-Za-z0-9._:@-]` (pot ser una IP
  IPv4 o IPv6). Es signa **tal com s'envia**: és sensible a majúscules i minúscules, i s'ha d'enviar
  exactament el mateix valor que s'ha signat.
- `X-OV-Signature`: `<ts>.<hmac>`.
  - `ts`: segons Unix, **enter** (no mil·lisegons ni decimals: es rebutgen). La diferència amb
    l'hora del servidor ha de ser com a molt ±60 s (passat i futur); amb la vora exacta de 60 s el
    resultat depèn dels mil·lisegons, així que cal signar amb l'hora actual i tenir els dos servidors
    sincronitzats amb NTP.
  - `hmac`: HMAC-SHA256 en hexadecimal minúscules (64 caràcters), amb clau el secret compartit, del
    missatge `METHOD\nruta\nclient\nts` (separats per salts de línia `\n`, sense salt final).

### Què es signa exactament

- `METHOD`: en majúscules (`GET`, `POST`...).
- `ruta`: la ruta de la URL **descodificada** (la que veu el servidor; p. ex. `%20` es signa com a
  espai), **sense query string** i **sense el prefix `/api`**, sempre de la forma `/ov/...`. Els
  paràmetres de la query no es signen.
  - Si el desplegament té `API_URL_PREFIX=True`, les peticions es fan a `/api/ov/...`, però es
    signa `/ov/...`. Signar `/api/ov/...` es rebutja.
  - Cal fer servir la URL **amb la barra final** (`/ov/dictionary/contract-statuses/`). Sense la
    barra el servidor respon `301` cap a la URL amb barra, abans de mirar la signatura; si el client
    segueix la redirecció ha de tornar a signar la ruta nova (amb la barra).
- El **cos** de la petició (JSON, multipart o formulari) i el `Content-Type` **no es signen**.
- `client` i `ts`: els mateixos valors que van a les capçaleres.

### Exemple (valors inventats)

```text
secret   = secret-d-exemple-no-usar
missatge = "GET\n/ov/contracts/\n203.0.113.7\n1767225600"
X-OV-Client:    203.0.113.7
X-OV-Signature: 1767225600.03a7d66db99779b1ed56506f04bc3c3f013ba8747346d31cce54e67ffa956e33
```

```python
import hashlib, hmac, time
ts = int(time.time())
msg = f"GET\n/ov/contracts/\n203.0.113.7\n{ts}"
sig = hmac.new(b"secret-d-exemple-no-usar", msg.encode(), hashlib.sha256).hexdigest()
headers = {"X-OV-Client": "203.0.113.7", "X-OV-Signature": f"{ts}.{sig}"}
```

### Modes (`OV_SECURITY_MODE`)

| Valor | Comportament |
|---|---|
| `false` (per defecte; també si la variable no hi és o és buida) | No es mira cap capçalera ni s'escriu cap log. No hi ha límit per abonat: es compta per compte, com sempre. |
| `debug` | Es valida i es registra amb el logger `ov.signature` de forma explícita (motiu exacte, mètode, ruta rebuda i signada, client, timestamp i decalatge, i els 6 primers caràcters de la signatura rebuda i de l'esperada). **La signatura mai bloqueja.** No es registra mai el secret, el token ni la signatura esperada sencera. En `debug` no hi ha límit per abonat: només compta el compte, com en `false`. |
| `true` | Estricte: sense signatura vàlida, `403 Forbidden`. Logs mínims: `ov.signature: ok` / `ov.signature: rejected`. |

Un valor desconegut s'interpreta com `false` (amb un avís). Si el mode no és `false` i no hi ha
secret configurat, en `true` es respon `403` a totes les peticions de `/ov/` (log d'error) i en
`debug` es registra que falta. S'aplica a tots els usuaris OV, superusuaris inclosos.

### Codis HTTP en mode `true`

| Cas | Codi |
|---|---|
| Signatura i token correctes | el de l'endpoint (`200`, `404`...) |
| Token absent o invàlid (encara que la signatura sigui bona) | `401` (es comprova **abans** que la signatura) |
| Falta una capçalera, `X-OV-Client` mal format, format de signatura invàlid | `403` |
| `ts` no enter (ms, decimals), fora de ±60 s | `403` |
| Signatura que no coincideix (secret, mètode, ruta o client diferents) | `403` |
| Usuari autenticat que no és del grup `ov` | `403` |
| Secret no configurat al servidor | `403` |

### Rotació del secret

El client signa **sempre amb el secret nou**. El servidor té el nou a `OV_SHARED_SECRET` i l'anterior
a `OV_SHARED_SECRET_PREVIOUS`, i accepta signatures fetes amb qualsevol dels dos; quan el client ja
signa amb el nou, es buida el `PREVIOUS`.

### Desplegament: false → debug → true

1. Desplegar amb `OV_SECURITY_MODE=false` (sense canvis) i fixar `OV_SHARED_SECRET` (el mateix a l'OV).
2. Passar a `debug`: l'OV envia les capçaleres; revisar els logs `ov.signature` i corregir
   desquadraments (timestamps, ruta, client, secret) fins que tot surti OK.
3. Passar a `true` un cop tot quadra.

### Límits per abonat

Quan la signatura és vàlida **en mode `true`** hi ha dos comptadors: un **per abonat**
(compte + `X-OV-Client`) amb el 20 % de la taxa (`OV_CLIENT_THROTTLE_RATIO`; p. ex. 30/min si
l'endpoint admet 150/min, 120/min si en admet 600/min) i un **sostre per compte** amb la taxa
completa. Un abonat que esgota el seu límit rep `429` sense bloquejar els altres, fins que entre tots
arriben al sostre del compte. En mode `false` i `debug`, o sense signatura vàlida, només hi ha el comptador per
compte, com abans.

Sense `OV_THROTTLE_REDIS_URL` cada procés del servidor (worker) té els seus comptadors, de manera
que el límit efectiu pot arribar a ser `taxa × nombre de workers` (amb 2 workers, fins al doble).
En mode `true` **es recomana molt Redis**: sense ell, els comptadors per abonat comparteixen la
memòria cau local (1.000 entrades) amb el sostre del compte i, amb molts abonats actius, el poden
desplaçar abans que acabi la finestra.
Amb Redis els comptadors es comparteixen entre processos; amb moltes peticions simultànies del mateix
comptador el recompte pot quedar lleugerament per sota del real.

## Segona validació: document de la persona (`X-OV-Document`)

Les consultes d'un contracte i les accions de dades de facturació (canvi de dades i d'IBAN,
cancel·lació de la domiciliació) admeten a més la capçalera `X-OV-Document`: l'HMAC-SHA256 en
hexadecimal (64 caràcters, majúscules o minúscules) del DNI/NIF de la persona identificada a
l'OV, amb el secret compartit (`OV_SHARED_SECRET`, o l'anterior durant una rotació). Abans de
calcular-lo, el DNI es normalitza: es treuen espais, guions i punts i es passa a majúscules.

Valen el DNI del titular del contracte i el del pagador actual (tant el DNI del compte de
domiciliació com el de la persona vinculada al compte). A les
rutes d'una factura o d'un pagament (`/ov/invoice/`, `/ov/invoice/{token}/detail/`,
`/ov/invoice-pdf/`, `/ov/invoices/download/` i `/ov/payment-receipt/`) també el titular o
pagador que consta en aquella factura o pagament; a la descàrrega en lot, a totes les factures
demanades. Representants, propietari i llogater no compten. Un DNI genèric no val mai.

A `consumptions/`, `consumption/{id}/download/` i `consumptions/download/` amb el filtre `dni`,
també val el document d'aquell mateix DNI si consta com a titular o pagador en alguna factura
del contracte; només veu les lectures que el filtre ja limita.

Mode `OV_DOCUMENT_CHECK_MODE`, independent d'`OV_SECURITY_MODE`: `false` (per defecte,
s'ignora), `debug` (es valida i es registra, mai bloqueja) o `true`: si la capçalera falta o no
coincideix, cada endpoint respon exactament igual que si el recurs no existís (el seu `400` o
`404` habitual). En `true` sense secret configurat es rebutja tot.

Signatura: si la petició porta `X-OV-Document`, `X-OV-Signature` es pot calcular sobre
`METHOD\nRUTA\nCLIENT\nTS\nDOCUMENT`, on `DOCUMENT` és el valor de la capçalera tal com
s'envia. El format sense document se segueix acceptant excepte amb
`OV_DOCUMENT_CHECK_MODE=true`, on una petició amb la capçalera s'ha de signar amb el format nou
(val per a qualsevol ruta `/ov/`). Sense capçalera, sempre el format anterior.

Les rutes afectades: `contract-detail`, `contract/{token}`, `contract/by-nic/{nic}`, `billing-data`
(GET i POST), `billing-data/update-iban`, `contact-data`, `invoices`, `invoices/download`,
`invoice`, `invoice/{token}/detail`, `unpayed-invoices`, `billed-consumptions`, `invoice-pdf`,
`payment-receipt`, `consumptions`, `consumption/{id}/download`, `consumptions/download`,
`billing-periods`, `meter/{contract_token}`, `procedures/{contract_token}/sepa-signed` i
`procedures/{contract_token}/cancel-direct-debit`. La resta no la comproven. Les comprovacions de
DNI que ja feien alguns endpoints (`dni`, `holder_dni`) es mantenen.

Exemple (valors inventats):

```python
dni = "<DNI>"  # ja normalitzat
document = hmac.new(secret.encode(), dni.encode(), hashlib.sha256).hexdigest()
msg = f"GET\n/ov/invoices/\n{client}\n{ts}\n{document}"
```

Desplegament: primer `debug` (logs `ov.document`, sense DNI ni hash) i, quan l'OV enviï la
capçalera a totes les rutes i la signi amb el format nou (en `debug`, el logger `ov.signature`
avisa quan no la cobreix), `true`.
