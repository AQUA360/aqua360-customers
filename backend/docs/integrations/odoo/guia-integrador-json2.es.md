# Guía para el integrador — Aqua360 → Odoo por JSON-2

Esta guía explica cómo preparar un Odoo para recibir facturas, rectificativas y pagos de Aqua360 mediante la API externa **JSON-2** de Odoo, y cómo serán las peticiones que enviaremos. Es válida para cualquier proveedor que tenga Odoo 19 (u otra versión con JSON-2) y no pueda instalar el conector `aqua360_connector`.

El contenido de los documentos (campos, tipos y reglas) es el del [contrato de datos](data-contract.es.md). Aquí solo cambia el transporte. Resumen del perfil: [`perfil-saas.es.md`](perfil-saas.es.md).

> Las referencias a la API de Odoo vienen de su documentación pública («External JSON-2 API», Odoo 19). Si algún punto no coincide con vuestra versión, avisadnos antes de montarlo.

---

## 1 · Qué necesitamos de vuestra parte

| Dato | Para qué |
|------|----------|
| Versión de Odoo y tipo de instalación (Online, Odoo.sh, propia) | Confirmar que JSON-2 está disponible (Odoo 19 o superior) |
| URL base de la instancia, por ejemplo `https://<instancia>.odoo.com` | Destino de las peticiones |
| Nombre de la base de datos | Solo si el servidor tiene varias bases y no se resuelve por el dominio |
| Clave API (API key) del usuario técnico | Autenticación. **Por un canal seguro, nunca por correo** |
| Código de cada diario, producto, impuesto y modo de pago (sección 3) | Tienen que existir antes del primer envío |

---

## 2 · Cómo enviamos

### Resumen

- Aqua360 agrupa las facturas, rectificativas y pagos en lotes (hasta 1.000 documentos). Cada lote se envía a Odoo **en grupos de documentos**: por defecto 50 por petición, configurable.
- Por cada grupo hacemos dos llamadas: una consulta para saber cuáles ya existen y un único `create` con los documentos nuevos (`vals_list` con varios elementos). Si un grupo falla, lo reenviamos documento a documento (ver «Si un grupo falla»).
- El resultado de cada documento se cierra en local con las respuestas de Odoo. No esperamos ningún webhook ni consultamos el estado del lote: cada respuesta es síncrona.
- Orden: primero facturas y rectificativas, después pagos.
- No enviamos compromisos de pago en este perfil.

### Cabeceras

```http
Authorization: Bearer <API_KEY>
Content-Type: application/json
User-Agent: Aqua360-Customers/odoo-json2
X-Odoo-Database: <base_de_datos>   # solo si nos la indicáis
```

### Paso 1 — comprobar cuáles del grupo ya existen

```http
POST /json/2/x_aqua_invoice/search_read
```

```json
{
  "domain": [["x_aqua_id", "in", ["2026Q3-000123", "2026Q3-000124", "2026Q3-000125"]]],
  "fields": ["x_aqua_id"]
}
```

Respuesta esperada: una lista con los que ya existen, por ejemplo `[{"id": 42, "x_aqua_id": "2026Q3-000123"}]`, o `[]` si ninguno existe. Los que ya existen no se vuelven a crear y se dan por recibidos (`duplicate_ignored`). El modelo de pagos es `x_aqua_payment`. Si el grupo es de un solo documento, usamos `search` con `limit: 1`, que devuelve solo ids.

### Paso 2 — crear los documentos nuevos del grupo

```http
POST /json/2/x_aqua_invoice/create
```

El cuerpo lleva un elemento de `vals_list` por documento nuevo. Aquí, uno:

```json
{
  "vals_list": [
    {
      "x_aqua_id": "2026Q3-000123",
      "x_aqua_json": {
        "aqua_id": "2026Q3-000123",
        "move_type": "out_invoice",
        "name": "FA2026/000123",
        "invoice_date": "2026-07-15",
        "invoice_date_due": "2026-08-15",
        "partner_id": { "aqua_id": "CTR-004521", "name": "Joan Puig Vidal", "vat": "ABON-004521" },
        "journal_id": { "aqua_id": "VENT-AGUA", "name": "Facturación agua" },
        "payment_mode_id": { "id": "SEPA-DOM", "name": "Domiciliación SEPA" },
        "invoice_line_ids": [ { "...": "..." } ],
        "amount_untaxed": 25.00,
        "amount_tax": 2.50,
        "amount_total": 27.50
      }
    }
  ]
}
```

- `x_aqua_id` es el `aqua_id` del documento: es la clave de idempotencia.
- `x_aqua_json` contiene el JSON del contrato de datos, tal cual (ejemplos completos de factura, rectificativa y pago en [`data-contract.es.md`](data-contract.es.md)).
- La rectificativa usa el mismo modelo que la factura: `move_type` es `out_refund` y añade `reversed_aqua_id`.
- Un pago va a `x_aqua_payment`, con el JSON de pago del contrato (`amount` negativo en una devolución; `reconcile.invoice_aqua_id` vacío si no hay factura).

Respuesta esperada: la lista de ids creados **en el mismo orden** que `vals_list`, por ejemplo `[42, 43, 44]`. Si la lista no tiene tantos ids como documentos enviados, no damos el grupo por bueno y lo reenviamos documento a documento.

### Si un grupo falla

Cada llamada de Odoo es una transacción: si un documento del grupo falla, el `create` completo se deshace y no queda nada guardado. Entonces Aqua360 vuelve a procesar ese grupo **documento a documento** (con su consulta y su `create`), de modo que cada documento tiene su propio resultado: los correctos se crean y los incorrectos quedan con su mensaje de error. Dentro de un mismo lote, un `x_aqua_id` repetido se marca como error.

Un grupo con un solo documento incorrecto cuesta, por tanto, hasta 50 llamadas más. Conviene que los errores de configuración (diario, producto, impuesto o modo de pago que faltan) se corrijan en Odoo antes de enviar un lote grande.

### Respuestas y errores

Todo código HTTP que no sea 2xx lo tratamos como error de ese documento; el resto del lote continúa. Según la documentación de Odoo, el error llega como JSON con `name` y `message` (y otros campos de depuración que no guardamos). Guardamos solo `name` y `message`, por lo que **el texto de `message` es lo que verá el usuario de Aqua360**: tiene que decir con claridad qué falta o qué no cuadra (por ejemplo «Modo de pago 'CASH' no encontrado»).

| Situación | Qué hacemos |
|-----------|-------------|
| 2xx con los ids del grupo | Documentos creados |
| La consulta devuelve un id | `duplicate_ignored`, no se vuelve a crear |
| 4xx / 5xx en el `create` de un grupo | Se reenvía el grupo documento a documento; cada error queda con el mensaje de Odoo y se puede corregir y reenviar |
| Sin respuesta (timeout) | Se puede repetir: el paso 1 evita duplicados |

---

## 3 · Qué hay que preparar en Odoo

### 3.1 Usuario técnico y clave API

- Un usuario dedicado a la integración, con los derechos mínimos: **leer y crear** en `x_aqua_invoice` y `x_aqua_payment` (la consulta de existentes usa `search_read`). Las llamadas se ejecutan con los permisos del dueño de la clave.
- Una clave API de ese usuario (se muestra una sola vez al crearla, con caducidad limitada según la documentación de Odoo; hay que renovarla antes de que venza y comunicárnosla por un canal seguro).

### 3.2 Los dos modelos personalizados

Cada uno con estos campos:

| Modelo | Campo | Tipo | Notas |
|--------|-------|------|-------|
| `x_aqua_invoice` | `x_aqua_id` | Texto | **Único** y con índice. Clave de idempotencia |
| `x_aqua_invoice` | `x_aqua_json` | JSON | Recibe el objeto del contrato |
| `x_aqua_payment` | `x_aqua_id` | Texto | Único y con índice |
| `x_aqua_payment` | `x_aqua_json` | JSON | Recibe el objeto del contrato |

> Enviamos `x_aqua_json` como un **objeto JSON**, no como texto. Si vuestra instalación no permite un campo de tipo JSON, decídnoslo y lo enviamos como cadena de texto.

### 3.3 La acción automatizada (la que crea el asiento)

`create` solo guarda el JSON. Para que se cree la factura o el pago real hace falta una **acción automatizada al crear el registro**, que:

1. Lee `x_aqua_json`.
2. Resuelve o crea el cliente (`partner_id`) a partir de `partner_id.aqua_id`, `name` y `vat`.
3. Localiza, sin crearlos, el diario, los productos, los impuestos y el modo de pago por su código (sección 3.4). Si falta alguno, **rechaza el documento con un error claro**.
4. Crea el `account.move` (`out_invoice` o `out_refund`) respetando `name` tal cual, sin renumerar, o el `account.payment` con su conciliación.
5. Comprueba que los totales cuadran con `amount_untaxed`, `amount_tax` y `amount_total`; si no cuadran, rechaza.

**Importante:** la acción tiene que ejecutarse dentro de la misma transacción del `create` y lanzar un error (por ejemplo, un `UserError`) cuando haya un problema. Así la llamada falla, no queda ningún registro a medias y Aqua360 muestra el motivo real. Si la acción corre de forma asíncrona o ignora los errores, nosotros veremos «creado» aunque la factura no exista. Según la documentación de Odoo, cada llamada JSON-2 es una transacción propia: se confirma si todo va bien y se descarta si hay error.

### 3.4 Datos maestros que tienen que existir antes

Con el mismo código que usa Aqua360 (token):

- **Diarios**: uno por cada serie de facturación (`journal_id.aqua_id`) y por cada banco (`journal_id.aqua_id` en pagos).
- **Productos** (`product_id.aqua_id`).
- **Impuestos** (`tax_ids`).
- **Modos de pago** (`payment_mode_id.id`).

El cliente (`partner_id`) se crea al vuelo a partir del JSON.

### 3.5 Agrupación contable (opcional)

Enviamos un registro por factura y por movimiento; el asiento resumen lo hace Odoo, con lo que ya viaja:

- Facturas: `journal_id.aqua_id` + año-mes de `invoice_date`.
- Rectificativas: mismo diario y año-mes, en un asiento aparte (`reversed_aqua_id` enlaza con la original, no decide el grupo).
- Pagos: `journal_id.aqua_id` + año-mes de `date`.

---

## 4 · Pruebas recomendadas

Con la clave API del usuario técnico, antes de conectar Aqua360:

```bash
# 1. ¿Responde y autentica? (debe devolver [])
curl -s -X POST "https://<instancia>/json/2/x_aqua_invoice/search" \
  -H "Authorization: Bearer $ODOO_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"domain": [["x_aqua_id", "=", "PRUEBA-1"]], "limit": 1}'

# 2. Crear una factura de prueba (factura.json con el cuerpo de la sección 2)
curl -s -X POST "https://<instancia>/json/2/x_aqua_invoice/create" \
  -H "Authorization: Bearer $ODOO_API_KEY" \
  -H "Content-Type: application/json" \
  --data-binary @factura.json
```

Casos que hay que probar, y qué esperamos:

| Prueba | Resultado esperado |
|--------|--------------------|
| Factura correcta | `[id]` y factura creada en Odoo |
| Mismo `x_aqua_id` otra vez | La consulta devuelve el id; no se duplica |
| Grupo de varias facturas correctas | `[id1, id2, ...]` en el orden enviado, todas creadas |
| Grupo con una factura incorrecta | El grupo no deja nada guardado; después se reenvía una a una y solo la incorrecta falla |
| Modo de pago o diario inexistente | Error con mensaje claro; nada creado |
| Totales que no cuadran | Error; nada creado |
| Rectificativa con `reversed_aqua_id` | Abono enlazado con la factura original |
| Pago con factura / sin factura / devolución | Conciliado, en bolsa del cliente, o importe negativo |
| Clave API incorrecta | 401 |

---

## 5 · Configuración en Aqua360 (lo hacemos nosotros)

```env
ODOO_TRANSPORT=json2
ODOO_BASE_URL=https://<instancia>.odoo.com
ODOO_API_KEY=            # la clave que nos comuniquéis, nunca en el repositorio
ODOO_DATABASE=           # opcional: cabecera X-Odoo-Database
ODOO_JSON2_BATCH_SIZE=50 # documentos por petición en los lotes
ODOO_TIMEOUT=30
```
