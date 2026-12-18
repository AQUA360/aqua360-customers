# Aqua360 Customers — API HTTP per a GMAO

[Català](http-api.md) | [Español](http-api.es.md)

Guia per al proveïdor d'un GMAO que s'integra amb Aqua360 Customers per HTTP (REST + JSON).

## 1. Com funciona

Totes les crides les inicia el GMAO. Aqua360 no es connecta a cap endpoint del GMAO (excepte per baixar les fotos dels informes, vegeu [§5.2](#52-canvi-destat-i-informes)).

| Sentit | Què | Crida |
|---|---|---|
| Aqua360 → GMAO | Recollir les novetats (ordres noves, canvis d'estat, observacions, anul·lacions) | `GET /gmao/v1/events/` |
| Aqua360 → GMAO | Confirmar les novetats ja processades | `POST /gmao/v1/events/ack/` |
| GMAO → Aqua360 | Crear una ordre nascuda al GMAO | `POST /gmao/v1/orders/` |
| GMAO → Aqua360 | Canviar l'estat d'una ordre i enviar informes | `POST /gmao/v1/orders/status/` |
| GMAO → Aqua360 | Afegir una observació a una ordre | `POST /gmao/v1/orders/observations/` |
| Consulta | Cercar immobles i adreces | `GET /gmao/v1/properties/?search=<text>` |

Les ordres s'identifiquen sempre pel seu `order_token`. **Pot contenir `/`** (p. ex. `261216/SP9/CM137`): per això va al cos JSON i no a la URL. Tracteu-lo com un text opac.

## 2. Connexió i autenticació

Aqua360 us facilitarà per a cada instal·lació la URL base (p. ex. `https://client.example.com/api`), un usuari i una contrasenya. Les rutes d'aquest document pengen de la URL base.

```bash
curl -X POST "$BASE/gmao/v1/auth/login/" \
  -H "Content-Type: application/json" \
  -d '{"username": "gmao", "password": "…"}'
```

```json
{"username": "gmao", "token": "9944b0…", "expires_at": "2026-12-31T10:00:00Z"}
```

A la resta de crides:

```
Authorization: Token 9944b0…
Content-Type: application/json
```

- **Reutilitzeu el token**; no feu login a cada crida. El login està limitat per IP i els intents fallits bloquegen temporalment l'usuari (`429`).
- El token caduca a `expires_at` (15 dies per defecte) i no s'allarga en usar-lo. Quan rebeu un `401`, torneu a fer login i repetiu la crida.
- L'usuari només té accés a les rutes `/gmao/`.

## 3. Errors

```json
{"error": "Order not found", "code": "order_not_found"}
```

| HTTP | `code` | Significat | Cal reintentar? |
|---|---|---|---|
| `400` | `invalid_payload`, `invalid_limit` | Falta un camp o té un format incorrecte | No, corregiu la petició |
| `401` | — | Token absent o caducat | Sí, després de fer login |
| `403` | — | L'usuari no és l'usuari de la integració | No |
| `404` | `order_not_found` | No existeix cap ordre amb aquest `order_token` | No |
| `404` | — | L'API HTTP no està activada en aquesta instal·lació, o la URL és incorrecta | No, contacteu amb Aqua360 |
| `413` | `payload_too_large` | El cos supera 1 MB | No, dividiu la petició |
| `422` | `processing_failed` | La petició és correcta però no s'ha pogut aplicar (p. ex. falta configuració a Aqua360) | No automàticament; contacteu amb Aqua360 |
| `5xx` | — | Error temporal | Sí, amb espera creixent |

Els errors `401`, `403` i els `404` sense `code` tenen el format `{"detail": "…"}`.

## 4. Aqua360 → GMAO: esdeveniments

### 4.1 Recollir

```bash
curl "$BASE/gmao/v1/events/?limit=100" -H "Authorization: Token $TOKEN"
```

`limit`: de 1 a 500 (100 per defecte). Retorna els esdeveniments pendents, del més antic al més nou:

```json
{
  "pending": 2,
  "results": [
    {
      "event_id": "0b8f6a52-6f0e-4a43-9a57-0f3a3b0d5c11",
      "key": "order.status.changed",
      "created_at": "2026-12-16T11:30:01.887205Z",
      "payload": { "…": "…" }
    },
    {
      "event_id": "7d2b1e90-2c4d-4a6f-8a11-5b9c2e7f4a22",
      "key": "observation.created",
      "created_at": "2026-12-16T11:31:12.102938Z",
      "payload": { "…": "…" }
    }
  ]
}
```

`pending` és el total pendent (pot ser més gran que el nombre de `results`).

### 4.2 Confirmar

```bash
curl -X POST "$BASE/gmao/v1/events/ack/" -H "Authorization: Token $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"event_ids": ["0b8f6a52-6f0e-4a43-9a57-0f3a3b0d5c11"]}'
```

```json
{"acknowledged": 1}
```

Fins a 500 ids per crida. Repetir la confirmació d'un id ja confirmat no és cap error (compta `0`).

### 4.3 Cicle recomanat

1. Cada minut (o l'interval que us convingui), `GET /events/`.
2. Processeu els `results` **en l'ordre rebut** i deseu-los al vostre sistema.
3. `POST /events/ack/` amb els `event_id` que heu desat.
4. Si `pending` era més gran que els `results` rebuts, repetiu sense esperar.

Un esdeveniment es continua retornant **fins que el confirmeu**. Si el vostre procés cau entre el pas 2 i el 3, el tornareu a rebre: feu servir `event_id` per ignorar duplicats. Feu servir **un sol procés** per recollir.

Si un esdeveniment no el podeu processar mai, registreu-lo i confirmeu-lo igualment. Ignoreu (i confirmeu) els valors de `key` que no conegueu, i ignoreu els camps nous que no conegueu.

### 4.4 Tipus d'esdeveniment

Tots els `payload` inclouen `key` i, segons la instal·lació, `instance_uid`.

#### `order.created` — ordre nova per executar

```json
{
  "key": "order.created",
  "event_id": "order:1234:created",
  "order_id": 1234,
  "order_token": "261216/SP9/CM137",
  "description": "Revisar fuita al comptador",
  "status": "Enviada",
  "status_token": "-5",
  "type": "Canvi de comptador",
  "type_token": "CM",
  "reason": "Avaria",
  "reason_token": "AV",
  "priority": "high",
  "address_str": "Carrer Major 12, 08500 Vic",
  "supply_point_address": "Carrer Major 12, 08500 Vic",
  "connection_address": null,
  "connection_request_address": null,
  "contract_token": "C000123",
  "exploitation_token": "VIC",
  "due_date": "2026-12-20",
  "form_structure_name": "Canvi de comptador",
  "form_structure": [],
  "long": "2.2549",
  "lat": "41.9301",
  "gmao_department_token": "DEP1",
  "additional_info": [
    {"key": "customer_name", "text": "Nom Cognom"},
    {"key": "customer_phone", "text": "600000000"},
    {"key": "supply_point_meter_code", "text": "A12345678"}
  ]
}
```

- Qualsevol camp pot ser `null`. `gmao_department_token` només hi és si el tipus d'ordre en té.
- `payload.event_id` és una referència de l'ordre; per confirmar l'esdeveniment feu servir l'`event_id` **exterior** (l'UUID).
- `form_structure` és el formulari que ha d'omplir l'operari; les respostes es retornen a `form_submission` (§5.2).
- `additional_info` és una llista de parelles `key` / `text`. Claus possibles:
  - Generals: `created_by`, `customer_name`, `customer_email`, `customer_phone`, `contract_token`, `incident_token`, `incident_description`, `claim_request_token`, `claim_request_description`
  - Escomesa: `connection_use_type`, `connection_supply_type_name`, `connection_material_name`, `connection_diameter_name`, `connection_valve_type_name`, `connection_installation_at`, `connection_dma_name`
  - Sol·licitud d'escomesa: `connection_request_token`, `connection_request_use_type`, `connection_request_type_name`, `connection_request_installation_type`, `connection_request_material_name`, `connection_request_diameter_name`, `connection_request_valve_type_name`, `connection_request_dma_name`
  - Punt de subministrament: `supply_point_token`, `supply_point_name`, `supply_point_cadastral`, `supply_point_installation_at`, `supply_point_type_name`, `supply_point_status_name`, `supply_point_supply_type_name`, `supply_point_is_potable`
  - Comptador: `supply_point_meter_token`, `supply_point_meter_code`, `supply_point_meter_caliber`, `supply_point_meter_manufacturer`, `supply_point_meter_model`, `supply_point_meter_installation_at`, `supply_point_meter_status_name`
  - Darrera lectura real: `last_reading_value`, `last_reading_date`, `last_reading_consumption`

#### `order.status.changed` — l'estat ha canviat a Aqua360

```json
{
  "key": "order.status.changed",
  "order_token": "261216/SP9/CM137",
  "status_token": "-1",
  "status_name": "Anul·lada",
  "gmao_status": "cancelled",
  "previous_status_token": "-5",
  "previous_status_name": "Enviada",
  "reason": null
}
```

- `gmao_status` és el valor equivalent de la taula d'estats (§5.2), o `null` si l'estat d'Aqua360 no en té cap. Si diversos valors corresponen al mateix estat, s'envia el primer (`5` → `in_progress`).
- `reason` porta text quan el canvi és automàtic (p. ex. per una baixa de contracte).
- Els canvis d'estat que feu vosaltres **no** us tornen com a esdeveniment.

#### `observation.created` — nova observació escrita a Aqua360

```json
{
  "key": "observation.created",
  "order_token": "261216/SP9/CM137",
  "message": "El client només hi és a la tarda",
  "created_at": "2026-12-16T11:30:01.887205+00:00"
}
```

#### `order.invalidated` — l'ordre s'ha invalidat a Aqua360

```json
{"key": "order.invalidated", "order_token": "261216/SP9/CM137"}
```

#### `order.deleted` — l'ordre s'ha eliminat a Aqua360

Cancel·leu o descarteu la tasca i no hi envieu cap operari.

```json
{"key": "order.deleted", "order_token": "261216/SP9/CM137"}
```

## 5. GMAO → Aqua360

### 5.1 Crear una ordre

Només per a ordres **nascudes al GMAO**. Les que heu rebut amb `order.created` ja existeixen.

`POST /gmao/v1/orders/`

```json
{
  "order_token": "O-GMAO-202612-001",
  "order_title": "Reparació extra de fuita",
  "order_description": "Detectada fuita secundària durant la inspecció.",
  "due_date": "2026-12-20T14:00:00Z",
  "parent_order_token": "261216/SP9/CM137",
  "address": "Carrer Major 12, 08500 Vic",
  "status_token": "pending",
  "reports": []
}
```

| Camp | Obligatori | Descripció |
|---|---|---|
| `order_token` | Sí | Identificador únic que assigneu vosaltres (màx. 255). Us recomanem un prefix propi |
| `order_title` | No | Màx. 255 caràcters |
| `order_description` | No | Màx. 5.000 caràcters |
| `due_date` | No | Data ISO 8601. Se'n desa només el dia |
| `parent_order_token` | No | Ordre d'origen. Si existeix, la nova n'hereta contracte, punt de subministrament, adreça, tipus, motiu i prioritat |
| `address` | No | Text lliure (màx. 500). Sense ordre d'origen, s'intenta localitzar el punt de subministrament per l'adreça |
| `status_token` | No | Vegeu la taula d'estats. Si falta o no es reconeix, s'usa l'estat inicial |
| `reports` | No | Informes, amb el mateix format que a §5.2 |

`201 Created`:

```json
{
  "success": true,
  "created": true,
  "order_token": "O-GMAO-202612-001",
  "linking_tier": "parent",
  "parent_order_token": "261216/SP9/CM137",
  "supply_point_token": "SP9",
  "contract_token": "C000123",
  "status_token": "1",
  "reports_processed": 0,
  "report_ids": []
}
```

`linking_tier` indica com s'ha vinculat: `parent` (per l'ordre d'origen), `address` (per l'adreça) o `orphan` (no s'ha pogut vincular; es crea igualment i queda marcada per a revisió manual).

**Idempotent**: si ja existeix una ordre amb aquest `order_token` no es crea ni es modifica res, i la resposta és `200` amb `{"success": true, "created": false, "idempotent": true, "order_token": "…"}`. Podeu reintentar sense risc.

### 5.2 Canvi d'estat i informes

`POST /gmao/v1/orders/status/`

```json
{
  "order_token": "261216/SP9/CM137",
  "status_token": "completed",
  "reports": [
    {
      "report_token": "GM-REP-98765",
      "start_at": "2026-12-16T11:10:00+01:00",
      "end_at": "2026-12-16T13:10:00+01:00",
      "description": "Comptador substituït",
      "username": "operari1",
      "user_first_name": "Nom",
      "user_last_name": "Cognom",
      "photos": ["/media/reports/foto1.jpg"],
      "form_submission": [
        {"token": "pressio", "name": "Pressió", "type": "text", "response": "55"},
        {"token": "foto", "name": "Foto final", "type": "photo", "response": "/media/reports/foto2.jpg"}
      ]
    }
  ]
}
```

| Camp | Obligatori | Descripció |
|---|---|---|
| `order_token` | Sí | Ordre existent |
| `status_token` | Sí | Vegeu la taula. Un valor desconegut **no canvia l'estat** (resposta `200` amb `status_updated: false`), però els informes es processen |
| `reports` | No | Fins a 50 informes per crida |

Camps de cada informe:

| Camp | Obligatori | Descripció |
|---|---|---|
| `username` | Sí | Operari: lletres, xifres i `_ . @ + -`, màx. 100. **Un informe sense `username` vàlid es descarta** |
| `report_token` | Molt recomanat | Identificador únic de l'informe (màx. 100). Si ja existeix, no es torna a crear. **Sense aquest camp, un reintent duplica l'informe** |
| `start_at`, `end_at` | No | ISO 8601 |
| `description` | No | Màx. 5.000 caràcters |
| `user_first_name`, `user_last_name` | No | Màx. 100 |
| `photos` | No | Fins a 20 fitxers (vegeu més avall) |
| `form_submission` | No | Fins a 100 respostes: `token` (obligatori), `response`, i opcionalment `name`, `type`, `required`. Per a una foto, `type: "photo"` i la ruta del fitxer a `response` |

Estats (valors per defecte; es poden ajustar per instal·lació):

| `status_token` | Estat a Aqua360 |
|---|---|
| `pending` | `1` |
| `in_progress` | `5` |
| `completed` | `5` |
| `finalized` | `2` |
| `cancelled` | `-1` |

`200 OK`:

```json
{
  "success": true,
  "order_token": "261216/SP9/CM137",
  "status_updated": true,
  "new_status_token": "5",
  "reports_processed": 1,
  "report_ids": [42]
}
```

**Comproveu `reports_processed`**: un informe descartat (sense `username` vàlid, `report_token` ja existent o error en desar-lo) no fa fallar la petició.

#### Fotos i fitxers

Els fitxers no viatgen dins la petició: s'envia la ruta i Aqua360 els baixa amb un `GET` mentre processa la crida. Condicions:

- Han d'estar al servidor del GMAO que ens hàgiu indicat en donar d'alta la integració (un únic esquema + host + port). S'accepta una ruta (`/media/…`) o la URL completa d'aquest mateix servidor.
- Accessibles **sense autenticació, sense paràmetres a la URL i sense redireccions**, com a mínim fins que rebeu la resposta.
- `jpg`, `jpeg`, `png`, `gif`, `webp` o `pdf`, amb el contingut corresponent a l'extensió, de 10 MB com a màxim.
- Cada baixada té un temps límit de 10 segons. Si porteu moltes fotos, repartiu els informes en diverses crides.
- Un fitxer que no es pot baixar o no compleix les condicions s'omet; l'informe es crea igualment.

### 5.3 Afegir una observació

`POST /gmao/v1/orders/observations/`

```json
{
  "order_token": "261216/SP9/CM137",
  "username": "operari1",
  "user_first_name": "Nom",
  "user_last_name": "Cognom",
  "message": "No s'ha pogut accedir al comptador"
}
```

`order_token`, `username` i `message` són obligatoris. `message`: màx. 5.000 caràcters.

`201 Created`:

```json
{
  "success": true,
  "order_token": "261216/SP9/CM137",
  "observation_id": 321,
  "operator_token": "GMAO_operari1"
}
```

**No és idempotent**: cada crida crea una observació. Reintenteu només si sabeu que l'anterior no va arribar.

## 6. Què necessitem de vosaltres

1. El servidor (esquema + host + port) des d'on servireu les fotos dels informes.
2. Les IP de sortida, si la instal·lació filtra per IP.
3. Si els vostres estats no encaixen amb la taula de §5.2, la llista d'estats i a quin correspon cadascun.
