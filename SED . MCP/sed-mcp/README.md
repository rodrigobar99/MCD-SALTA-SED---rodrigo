# sed-mcp: MCP del Sistema de Expediente Digital de Salta

Servidor MCP de **solo lectura** para consultar tus causas del SED
(`plataforma.justiciasalta.gov.ar`) desde Claude: causas, actuaciones, resoluciones,
últimas presentaciones, inactividad, Lista Diaria, vistas y texto de los PDF.

No presenta, firma, borra ni marca nada como leído. El cliente HTTP tiene una lista cerrada de
endpoints de lectura (`sed_mcp/client.py`) y rechaza cualquier otro.

## Instalación (Windows)

Desde la carpeta `sed-mcp`, en PowerShell:

```powershell
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -e .
```

### Credenciales
Se guardan en el **Administrador de credenciales de Windows**, no en archivos:

```powershell
.venv\Scripts\python -m sed_mcp credenciales
```

También se pueden pasar con las variables `SED_CUIT` y `SED_PASSWORD`.

### Probar y cargar la base

```powershell
.venv\Scripts\python -m sed_mcp probar
.venv\Scripts\python -m sed_mcp sincronizar
```

La primera sincronización lee las ~250 causas: unas 4 consultas por causa, con una pausa de 0,35 s
entre consultas, así que tarda alrededor de 5 a 8 minutos. Las siguientes solo traen las causas con
publicaciones nuevas en la Lista Diaria.

### Conectarlo a Claude
**Claude Code** (reemplazá la ruta por la tuya):

```powershell
claude mcp add sed-salta -- "C:\ruta\sed-mcp\.venv\Scripts\python.exe" -m sed_mcp
```

**Claude Desktop**: en `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "sed-salta": {
      "command": "C:\\ruta\\sed-mcp\\.venv\\Scripts\\python.exe",
      "args": ["-m", "sed_mcp"]
    }
  }
}
```

## Herramientas

| Herramienta | Para qué |
|---|---|
| `estado` | Causas en la base, última sincronización |
| `sincronizar` | Actualiza la base (`auto` o `completo`) |
| `listar_causas` | Filtra por estado, texto, fuero, reservadas |
| `buscar_causa` | Busca cualquier causa por número, CUIJ o carátula |
| `ficha_causa` | Ficha, inactividad y últimas actuaciones (opcional: partes) |
| `actuaciones` | Actuaciones de una causa por clase y fecha |
| `ultimas_presentaciones` | Tus escritos de los últimos N días |
| `resoluciones` | Sentencias y autos interlocutorios (opcional: providencias) |
| `causas_sin_movimiento` | Causas quietas hace N días, ordenadas |
| `lista_diaria` | Publicaciones en tus causas desde una fecha (en vivo) |
| `movimientos` | Pases internos de una causa (en vivo) |
| `mis_escritos_y_cedulas` | Estado de tus escritos y cédulas (en vivo) |
| `vistas_y_prestamos` | Vistas y préstamos a tu nombre (en vivo) |
| `leer_documento` | Texto del PDF de una actuación |
| `resumen_cartera` | Totales por estado, fuero, juzgado y actividad del mes |

Ejemplos de pedidos: *"¿qué resoluciones salieron esta semana?"*,
*"causas en trámite sin actos hace más de 4 meses"*, *"leé la última resolución de 737170/21"*.

## Cómo clasifica

Cada actuación del SED trae un `tipo` (RESOLUCION, DECRETO, ACTUACION GENERICA, ESCRITOS, CEDULA)
y marcas de despacho, escrito o cédula. Con eso el MCP arma una **clase**:

- **resolucion**: tipo RESOLUCION, o títulos con sentencia, interlocutorio, homologa o regula
  honorarios. Se excluyen los de trámite, como "llamado de autos para…".
- **providencia**: el resto de los despachos.
- **escrito**: las presentaciones. Se marca `propio` si el firmante coincide con tu nombre del SED.
- **cedula**: las cédulas.

## Inactividad

`causas_sin_movimiento` y `ficha_causa` muestran:

- el último acto procesal (cualquier actuación), con sus días corridos y sus **días hábiles aproximados**;
- el último escrito propio, el último despacho y la última resolución;
- el último movimiento interno (pases de mesa o casilla, que **no** impulsan el proceso).

Los días hábiles descuentan fines de semana, la feria de enero y los feriados de
`%LOCALAPPDATA%\sed-mcp\feriados.json`. Ese archivo se crea en el primer uso y hay que completarlo
con los feriados móviles, la feria de julio de cada año y los días inhábiles por acordada.
**El cómputo de caducidad (art. 310 y ss. CPCC Salta) lo verifica el abogado.**

## Datos y privacidad

- La base vive en `%LOCALAPPDATA%\sed-mcp\sed.db` (podés cambiar la ruta con `SED_DB`). Contiene
  datos de causas reservadas, así que conviene que la carpeta esté en un disco cifrado (BitLocker).
- `SED_OCULTAR_RESERVADAS=1` reemplaza la carátula de las causas reservadas en los listados.
- El token de sesión dura 10 minutos, vive solo en memoria y se renueva solo.

## Pendiente de verificar con tu cuenta
- Login: primero intenta el login directo y, si Keycloak no lo permite para este cliente, completa
  el formulario. Ya se verificó que Keycloak acepta los parámetros y devuelve el formulario
  (campos `username` y `password`).
- Filtro de fecha de la Lista Diaria (`lDiariaFechaDefault: false`). `probar` muestra si se respeta.

Detalle de la API relevada: `../SED-API.md`.
