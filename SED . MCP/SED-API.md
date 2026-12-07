# API del SED – Poder Judicial de Salta (relevamiento 09/11/2026)

Plataforma **IURIX / IOL**. Interfaz Angular en `/iol-ui/`, API REST en `/iol-api/api/`.

- **Base:** `https://plataforma.justiciasalta.gov.ar/iol-api/api/`
- **Fechas:** milisegundos epoch (ej. `1794308400000`), salvo en escritos y cédulas, que vienen como texto `"2026-07-27 15:44:01.472"`.
- **Paginación:** estilo Spring (`page` desde 0, `size`; la respuesta trae `content`, `totalElements` y `totalPages`).
- **Filtros:** van como JSON *serializado* dentro de un parámetro `filtro` (GET) o de un campo `filter` (POST).

## Autenticación (Keycloak)

| Dato | Valor |
|---|---|
| Realm | `iol` |
| Cliente | `iol-ui` (público, sin secreto) |
| Token endpoint | `https://plataforma.justiciasalta.gov.ar/auth/realms/iol/protocol/openid-connect/token` |
| Auth endpoint | `…/auth/realms/iol/protocol/openid-connect/auth` |
| Grants anunciados por el realm | authorization_code, implicit, refresh_token, **password**, client_credentials |
| Vida del access token | **10 minutos** → hay que renovarlo con `refresh_token` |
| Cabecera | `Authorization: bearer <access_token>` |

Plan de login del MCP:
1. Intentar `grant_type=password` con `client_id=iol-ui`, `username=<CUIT>` y `password`. Todavía no está verificado si el cliente lo tiene habilitado.
2. Si falla, usar el flujo authorization_code + PKCE completando el formulario HTML de Keycloak con httpx.
3. Renovar el token con `grant_type=refresh_token` antes de que venza.

## Endpoints de lectura verificados

### Listado y búsqueda de causas
`POST expedientes/lista` (JSON)
```json
{"filter":"{\"causas\":\"1\"}","tipoBusqueda":"CAU","page":0,"size":10}
```
- `causas:"1"` = solo Mis Causas (250).
- Búsqueda: `{"identificador":"800497"}` o `{"identificador":"17-00800497-0"}` (acepta número o CUIJ).
- El filtro por estado **no** se aplica del lado del servidor, así que hay que filtrar en local.
- Cada ítem trae `expId`, `caratula`, `codigoOrganismoRadActual` y `fechaFavorito`.

`expId` es el identificador interno, de 21 dígitos, que usan todos los demás endpoints.

### Datos de una causa (GET `?expId=…`)
| Endpoint | Devuelve |
|---|---|
| `expedientes/encabezado` | tipoExpediente, **cuij**, numero, anio, caratula, **estadoAdministrativo**, esPrivado, jueztramite, organismoRadActual, codigoOrganismoRadActual, fuero, esParteActiva |
| `expedientes/ficha` | radicaciones (1ª/2ª instancia, secretaría), objetosJuicio, ubicacion (organismo, dependencia), **fechaInicio**, **ultimoMovimiento**, **tieneSentencia**, orgOrigen |
| `expedientes/ultimaAccion` | `{fecha, tipo}` (ej. "PUBLICACION DE LISTA") |
| `expedientes/ultimoMovimiento` | `{ultimoMovimientoDescr}` |
| `expedientes/orgRadicacionActual` | `{codigoOrganismoRadActual}` |
| `expedientes/causa` | tipo, cuij, número y año |
| `expedientes/partes?…&page&size` | sujetos, vínculo y representantes (abogados, fiscalía) |
| `expedientes/relacionados?…&page&size` | causas relacionadas |
| `expedientes/movimientos?…&page&size` | descripcion, fecha, tipo, motivo, tiempo, origenDescr, destinoDescr |
| `expedientes/escritos?…&page&size` | **mis escritos**: numero, titulo, estado (ACEPTADO…), envio, cargo, presenta, id |
| `cedula/getMisCedulas?…&page&size` | mis cédulas: numero, titulo, estado, presenta, electronica, fechaLectura |
| `expedientes/cedulas?…&page&size` | cédulas del expediente |

### Actuaciones (lo central para resoluciones y presentaciones)
`GET expedientes/actuaciones?filtro={"cedulas":true,"escritos":true,"despachos":true,"expId":"…"}&page=0&size=N`

Campos de cada actuación: `actId`, `numero`, `titulo`, **`tipo`**, `esDespacho`, `esEscrito`, `esCedula`, `firmantes`, `organismo`, `fechaFirma`, `fechaPublicacion`, `fechaPub`, `estadoNotificacion`, `poseeAdjunto`, `cuij`.

Valores de `tipo` observados: **RESOLUCION**, **DECRETO**, ACTUACION GENERICA, ESCRITOS, CEDULA. Con eso se separan las resoluciones de las providencias simples sin tener que leer el PDF.

### Documentos (PDF)
| Endpoint | Uso |
|---|---|
| `expedientes/actuaciones/pdf?actId=…&org=<CC0109>&expId=…` | PDF de la actuación ✔ probado (application/pdf) |
| `expedientes/actuaciones/adjuntos?actId=…&preExpId=…` | lista de adjuntos |
| `expedientes/escritos/pdf?escritoId=…` | PDF de un escrito propio |
| `expedientes/escritos/comprobante?escritoId=…` | comprobante de presentación |
| `cedula/getPdf` | PDF de la cédula |
| `expedientes/descargar?expId=…` | descarga del expediente completo |

### Vistas transversales
| Endpoint | Pantalla |
|---|---|
| `POST expedientes/listaDespacho` body `{"orden":"actual","filter":"{\"fechaDesde\":<ms>,\"lDiariaFechaDefault\":true,\"horaLDiaria\":\"14:00\",\"perfilUsuario\":\"ABC\"}","tipoBusqueda":"DES","page":0,"size":10,"causas":"1"}` | **Lista Diaria**: actuaciones publicadas desde una fecha, en todas tus causas |
| `GET expedientes/listadoMovimientos?filtro={"orden":"actual","causas":"1","fechaDesde":<ms>,"fechaHasta":<ms>}&page&size` | Nota |
| `GET expedientes/listadoVistas?filtro={"orden":"actual","causas":"0"}&page&size` | Vistas y préstamos |
| `GET novedad/getNovedades`, `novedad/cantidadNovedades` | novedades (campanita) |
| `GET ui/getDistritoFuero?orgCod=…`, `ui/fueros`, `ui/tribunales`, `ui/jueces` | catálogos |

## Endpoints que el MCP NO debe usar (escriben o modifican)
`escrito/firmarEscrito*`, `escrito/deleteEscrito*`, `cedula/firmarCedula`, `cedula/deleteCedula`, `cedula/contestarCedula`, `nota/dejarNota`, `novedad/marcarLeida`, `novedad/todasLeidas`, `usuario/agregarFavorito`, `usuario/eliminarFavorito`, `usuario/modificar`, `expedientes/autovincularse`, `*/adjuntarAdjunto`, `ui/uploadFileSelected`.

## Observaciones
- `estadoNotificacion` aparece como "NO LEÍDA" incluso en actuaciones viejas, así que no sirve para saber qué es nuevo. Para eso conviene una base local con la marca "ya visto".
- La interfaz pide, por cada causa, unas 15 consultas de permisos (`acceso*`). El MCP puede saltearlas y usar directamente `encabezado`, `ficha` y `actuaciones`.
- `expedientes/fuero` devuelve error 1000 y no hace falta.
- La API devuelve `ultimoMovimiento` en `ficha`, y `fechaPub` y `fechaFirma` en cada actuación. Con eso se calcula la inactividad sin recorrer movimientos.
