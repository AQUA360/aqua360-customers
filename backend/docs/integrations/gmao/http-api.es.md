# Aqua360 Customers — API HTTP para GMAO

[Català](http-api.md) | [Español](http-api.es.md)

Guía para el proveedor de un GMAO que se integra con Aqua360 Customers por HTTP (REST + JSON).

## 1. Cómo funciona

Todas las llamadas las inicia el GMAO. Aqua360 no se conecta a ningún endpoint del GMAO (excepto para descargar las fotos de los informes, véase [§5.2](#52-cambio-de-estado-e-informes)).

| Sentido | Qué | Llamada |
|---|---|---|
| Aqua360 → GMAO | Recoger las novedades (órdenes nuevas, cambios de estado, observaciones, anulaciones) | `GET /gmao/v1/events/` |
| Aqua360 → GMAO | Confirmar las novedades ya procesadas | `POST /gmao/v1/events/ack/` |
| GMAO → Aqua360 | Crear una orden nacida en el GMAO | `POST /gmao/v1/orders/` |
| GMAO → Aqua360 | Cambiar el estado de una orden y enviar informes | `POST /gmao/v1/orders/status/` |
| GMAO → Aqua360 | Añadir una observación a una orden | `POST /gmao/v1/orders/observations/` |
| Consulta | Buscar inmuebles y direcciones | `GET /gmao/v1/properties/?search=<texto>` |

Las órdenes se identifican siempre por su `order_token`. **Puede contener `/`** (p. ej. `261216/SP9/CM137`): por eso va en el cuerpo JSON y no en la URL. Tratadlo como un texto opaco.

## 2. Conexión y autenticación

Aqua360 os facilitará para cada instalación la URL base (p. ej. `https://cliente.example.com/api`), un usuario y una contraseña. Las rutas de este documento cuelgan de la URL base.

```bash
curl -X POST "$BASE/gmao/v1/auth/login/" \
  -H "Content-Type: application/json" \
  -d '{"username": "gmao", "password": "…"}'
```

```json
{"username": "gmao", "token": "9944b0…", "expires_at": "2026-12-31T10:00:00Z"}
```

En el resto de llamadas:

```
Authorization: Token 9944b0…
Content-Type: application/json
```

- **Reutilizad el token**; no hagáis login en cada llamada. El login está limitado por IP y los intentos fallidos bloquean temporalmente al usuario (`429`).
- El token caduca en `expires_at` (15 días por defecto) y no se alarga al usarlo. Cuando recibáis un `401`, volved a hacer login y repetid la llamada.
- El usuario solo tiene acceso a las rutas `/gmao/`.

## 3. Errores

```json
{"error": "Order not found", "code": "order_not_found"}
```

| HTTP | `code` | Significado | ¿Reintentar? |
|---|---|---|---|
| `400` | `invalid_payload`, `invalid_limit` | Falta un campo o tiene un formato incorrecto | No, corregid la petición |
| `401` | — | Token ausente o caducado | Sí, después de hacer login |
| `403` | — | El usuario no es el de la integración | No |
| `404` | `order_not_found` | No existe ninguna orden con ese `order_token` | No |
| `404` | — | La API HTTP no está activada en esta instalación, o la URL es incorrecta | No, contactad con Aqua360 |
| `413` | `payload_too_large` | El cuerpo supera 1 MB | No, dividid la petición |
| `422` | `processing_failed` | La petición es correcta pero no se ha podido aplicar (p. ej. falta configuración en Aqua360) | No automáticamente; contactad con Aqua360 |
| `5xx` | — | Error temporal | Sí, con espera creciente |

Los errores `401`, `403` y los `404` sin `code` tienen el formato `{"detail": "…"}`.

## 4. Aqua360 → GMAO: eventos

### 4.1 Recoger

```bash
curl "$BASE/gmao/v1/events/?limit=100" -H "Authorization: Token $TOKEN"
```

`limit`: de 1 a 500 (100 por defecto). Devuelve los eventos pendientes, del más antiguo al más nuevo:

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

`pending` es el total pendiente (puede ser mayor que el número de `results`).

### 4.2 Confirmar

```bash
curl -X POST "$BASE/gmao/v1/events/ack/" -H "Authorization: Token $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"event_ids": ["0b8f6a52-6f0e-4a43-9a57-0f3a3b0d5c11"]}'
```

```json
{"acknowledged": 1}
```

Hasta 500 ids por llamada. Repetir la confirmación de un id ya confirmado no es un error (cuenta `0`).

### 4.3 Ciclo recomendado

1. Cada minuto (o el intervalo que os convenga), `GET /events/`.
2. Procesad los `results` **en el orden recibido** y guardadlos en vuestro sistema.
3. `POST /events/ack/` con los `event_id` que habéis guardado.
4. Si `pending` era mayor que los `results` recibidos, repetid sin esperar.

Un evento se sigue devolviendo **hasta que lo confirmáis**. Si vuestro proceso cae entre el paso 2 y el 3, lo volveréis a recibir: usad `event_id` para ignorar duplicados. Usad **un solo proceso** para recoger.

Si un evento no lo podéis procesar nunca, registradlo y confirmadlo igualmente. Ignorad (y confirmad) los valores de `key` que no conozcáis, e ignorad los campos nuevos que no conozcáis.

### 4.4 Tipos de evento

Todos los `payload` incluyen `key` y, según la instalación, `instance_uid`.

#### `order.created` — orden nueva para ejecutar

```json
{
  "key": "order.created",
  "event_id": "order:1234:created",
  "order_id": 1234,
  "order_token": "261216/SP9/CM137",
  "description": "Revisar fuga en el contador",
  "status": "Enviada",
  "status_token": "-5",
  "type": "Cambio de contador",
  "type_token": "CM",
  "reason": "Avería",
  "reason_token": "AV",
  "priority": "high",
  "address_str": "Carrer Major 12, 08500 Vic",
  "supply_point_address": "Carrer Major 12, 08500 Vic",
  "connection_address": null,
  "connection_request_address": null,
  "contract_token": "C000123",
  "exploitation_token": "VIC",
  "due_date": "2026-12-20",
  "form_structure_name": "Cambio de contador",
  "form_structure": [],
  "long": "2.2549",
  "lat": "41.9301",
  "gmao_department_token": "DEP1",
  "additional_info": [
    {"key": "customer_name", "text": "Nombre Apellido"},
    {"key": "customer_phone", "text": "600000000"},
    {"key": "supply_point_meter_code", "text": "A12345678"}
  ]
}
```

- Cualquier campo puede ser `null`. `gmao_department_token` solo está si el tipo de orden tiene uno.
- `payload.event_id` es una referencia de la orden; para confirmar el evento usad el `event_id` **exterior** (el UUID).
- `form_structure` es el formulario que debe rellenar el operario; las respuestas se devuelven en `form_submission` (§5.2).
- `additional_info` es una lista de pares `key` / `text`. Claves posibles:
  - Generales: `created_by`, `customer_name`, `customer_email`, `customer_phone`, `contract_token`, `incident_token`, `incident_description`, `claim_request_token`, `claim_request_description`
  - Acometida: `connection_use_type`, `connection_supply_type_name`, `connection_material_name`, `connection_diameter_name`, `connection_valve_type_name`, `connection_installation_at`, `connection_dma_name`
  - Solicitud de acometida: `connection_request_token`, `connection_request_use_type`, `connection_request_type_name`, `connection_request_installation_type`, `connection_request_material_name`, `connection_request_diameter_name`, `connection_request_valve_type_name`, `connection_request_dma_name`
  - Punto de suministro: `supply_point_token`, `supply_point_name`, `supply_point_cadastral`, `supply_point_installation_at`, `supply_point_type_name`, `supply_point_status_name`, `supply_point_supply_type_name`, `supply_point_is_potable`
  - Contador: `supply_point_meter_token`, `supply_point_meter_code`, `supply_point_meter_caliber`, `supply_point_meter_manufacturer`, `supply_point_meter_model`, `supply_point_meter_installation_at`, `supply_point_meter_status_name`
  - Última lectura real: `last_reading_value`, `last_reading_date`, `last_reading_consumption`

#### `order.status.changed` — el estado ha cambiado en Aqua360

```json
{
  "key": "order.status.changed",
  "order_token": "261216/SP9/CM137",
  "status_token": "-1",
  "status_name": "Anulada",
  "gmao_status": "cancelled",
  "previous_status_token": "-5",
  "previous_status_name": "Enviada",
  "reason": null
}
```

- `gmao_status` es el valor equivalente de la tabla de estados (§5.2), o `null` si el estado de Aqua360 no tiene ninguno. Si varios valores corresponden al mismo estado, se envía el primero (`5` → `in_progress`).
- `reason` lleva texto cuando el cambio es automático (p. ej. por una baja de contrato).
- Los cambios de estado que hacéis vosotros **no** os vuelven como evento.

#### `observation.created` — nueva observación escrita en Aqua360

```json
{
  "key": "observation.created",
  "order_token": "261216/SP9/CM137",
  "message": "El cliente solo está por la tarde",
  "created_at": "2026-12-16T11:30:01.887205+00:00"
}
```

#### `order.invalidated` — la orden se ha invalidado en Aqua360

```json
{"key": "order.invalidated", "order_token": "261216/SP9/CM137"}
```

#### `order.deleted` — la orden se ha eliminado en Aqua360

Cancelad o descartad la tarea y no enviéis a ningún operario.

```json
{"key": "order.deleted", "order_token": "261216/SP9/CM137"}
```

## 5. GMAO → Aqua360

### 5.1 Crear una orden

Solo para órdenes **nacidas en el GMAO**. Las que habéis recibido con `order.created` ya existen.

`POST /gmao/v1/orders/`

```json
{
  "order_token": "O-GMAO-202612-001",
  "order_title": "Reparación extra de fuga",
  "order_description": "Detectada fuga secundaria durante la inspección.",
  "due_date": "2026-12-20T14:00:00Z",
  "parent_order_token": "261216/SP9/CM137",
  "address": "Carrer Major 12, 08500 Vic",
  "status_token": "pending",
  "reports": []
}
```

| Campo | Obligatorio | Descripción |
|---|---|---|
| `order_token` | Sí | Identificador único que asignáis vosotros (máx. 255). Os recomendamos un prefijo propio |
| `order_title` | No | Máx. 255 caracteres |
| `order_description` | No | Máx. 5.000 caracteres |
| `due_date` | No | Fecha ISO 8601. Se guarda solo el día |
| `parent_order_token` | No | Orden de origen. Si existe, la nueva hereda contrato, punto de suministro, dirección, tipo, motivo y prioridad |
| `address` | No | Texto libre (máx. 500). Sin orden de origen, se intenta localizar el punto de suministro por la dirección |
| `status_token` | No | Véase la tabla de estados. Si falta o no se reconoce, se usa el estado inicial |
| `reports` | No | Informes, con el mismo formato que en §5.2 |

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

`linking_tier` indica cómo se ha vinculado: `parent` (por la orden de origen), `address` (por la dirección) u `orphan` (no se ha podido vincular; se crea igualmente y queda marcada para revisión manual).

**Idempotente**: si ya existe una orden con ese `order_token` no se crea ni se modifica nada, y la respuesta es `200` con `{"success": true, "created": false, "idempotent": true, "order_token": "…"}`. Podéis reintentar sin riesgo.

### 5.2 Cambio de estado e informes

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
      "description": "Contador sustituido",
      "username": "operario1",
      "user_first_name": "Nombre",
      "user_last_name": "Apellido",
      "photos": ["/media/reports/foto1.jpg"],
      "form_submission": [
        {"token": "presion", "name": "Presión", "type": "text", "response": "55"},
        {"token": "foto", "name": "Foto final", "type": "photo", "response": "/media/reports/foto2.jpg"}
      ]
    }
  ]
}
```

| Campo | Obligatorio | Descripción |
|---|---|---|
| `order_token` | Sí | Orden existente |
| `status_token` | Sí | Véase la tabla. Un valor desconocido **no cambia el estado** (respuesta `200` con `status_updated: false`), pero los informes se procesan |
| `reports` | No | Hasta 50 informes por llamada |

Campos de cada informe:

| Campo | Obligatorio | Descripción |
|---|---|---|
| `username` | Sí | Operario: letras, cifras y `_ . @ + -`, máx. 100. **Un informe sin `username` válido se descarta** |
| `report_token` | Muy recomendado | Identificador único del informe (máx. 100). Si ya existe, no se vuelve a crear. **Sin este campo, un reintento duplica el informe** |
| `start_at`, `end_at` | No | ISO 8601 |
| `description` | No | Máx. 5.000 caracteres |
| `user_first_name`, `user_last_name` | No | Máx. 100 |
| `photos` | No | Hasta 20 archivos (véase más abajo) |
| `form_submission` | No | Hasta 100 respuestas: `token` (obligatorio), `response`, y opcionalmente `name`, `type`, `required`. Para una foto, `type: "photo"` y la ruta del archivo en `response` |

Estados (valores por defecto; se pueden ajustar por instalación):

| `status_token` | Estado en Aqua360 |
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

**Comprobad `reports_processed`**: un informe descartado (sin `username` válido, `report_token` ya existente o error al guardarlo) no hace fallar la petición.

#### Fotos y archivos

Los archivos no viajan dentro de la petición: se envía la ruta y Aqua360 los descarga con un `GET` mientras procesa la llamada. Condiciones:

- Tienen que estar en el servidor del GMAO que nos hayáis indicado al dar de alta la integración (un único esquema + host + puerto). Se acepta una ruta (`/media/…`) o la URL completa de ese mismo servidor.
- Accesibles **sin autenticación, sin parámetros en la URL y sin redirecciones**, como mínimo hasta que recibáis la respuesta.
- `jpg`, `jpeg`, `png`, `gif`, `webp` o `pdf`, con el contenido correspondiente a la extensión, de 10 MB como máximo.
- Cada descarga tiene un tiempo límite de 10 segundos. Si lleváis muchas fotos, repartid los informes en varias llamadas.
- Un archivo que no se puede descargar o no cumple las condiciones se omite; el informe se crea igualmente.

### 5.3 Añadir una observación

`POST /gmao/v1/orders/observations/`

```json
{
  "order_token": "261216/SP9/CM137",
  "username": "operario1",
  "user_first_name": "Nombre",
  "user_last_name": "Apellido",
  "message": "No se ha podido acceder al contador"
}
```

`order_token`, `username` y `message` son obligatorios. `message`: máx. 5.000 caracteres.

`201 Created`:

```json
{
  "success": true,
  "order_token": "261216/SP9/CM137",
  "observation_id": 321,
  "operator_token": "GMAO_operario1"
}
```

**No es idempotente**: cada llamada crea una observación. Reintentad solo si sabéis que la anterior no llegó.

## 6. Qué necesitamos de vosotros

1. El servidor (esquema + host + puerto) desde el que serviréis las fotos de los informes.
2. Las IP de salida, si la instalación filtra por IP.
3. Si vuestros estados no encajan con la tabla de §5.2, la lista de estados y a cuál corresponde cada uno.
