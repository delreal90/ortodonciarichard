# Ortodoncia Richard — Resumen del proyecto (LÉEME PRIMERO)

Mapa general para retomar o construir algo NUEVO relacionado, sin leer todo el
`CLAUDE.md` (que tiene el detalle fino de cada sistema y bug). Cuando necesites
profundizar en un sistema, salta a su sección en `CLAUDE.md`.

> Última actualización: **2026-12-11**, al pasar de la cuenta personal de Claude del
> Dr. Alberto a la cuenta de la clínica. Cubre lo construido hasta el buscador de casos
> tratados y los estudios de ortodoncia (2026-12-10).

## Qué es
Clínica de ortodoncia en Las Condes, Santiago. El proyecto tiene 4 piezas:
1. **Sitio web** estático (HTML/CSS/JS puro) — GitHub Pages, dominio
   `ortodonciarichard.cl` (DNS Cloudflare). Repo `github.com/delreal90/ortodonciarichard`.
   Optimizado para SEO y búsqueda por IA (2026-07-24): schema.org JSON-LD
   (Dentist + 4 doctores como Physician, con credenciales y N° de registro de la
   Superintendencia de Salud), meta OG/canonical/geo, `robots.txt` (permite crawlers
   de IA: GPTBot/ClaudeBot/PerplexityBot/etc.) y `sitemap.xml`. Desde el 2026-10-07,
   **páginas citables** (4 de doctores, 5 guías para pacientes, `tecnologia.html`,
   `llms.txt`) generadas por `tools/generar_paginas.py` — se edita el script, nunca el
   `.html` generado. Search Console + Bing Webmaster + IndexNow en cada push.
   Banner de cookies y casillas de consentimiento por la **Ley 21.719** (vigente desde el
   1-dic-2026).
2. **Backend Flask** (`admin/`) — en **Render** (plan Starter, siempre activo).
   **Deploy = `git push`** (Render redespliega solo desde el mismo repo).
3. **Extensión F2** (`dentidesk-assistant/`, Manifest V3) — asistente que la
   secretaria invoca con F2 sobre `app.dentidesk.cl`. Proyecto **separado, pensado
   para comercializarse**; carpeta compartida entre los PC de la clínica.
4. **Sub-apps** servidas por el mismo backend: panel admin, agendamiento online,
   consentimientos, seguros complementarios, compras/stock (`/compras`), tareas del
   personal (`/tareas`), informe de evaluación (`/informe-pc`), PSQ y tamizaje (`/psq`,
   `/tamizaje`).

Alrededor del repo, en `Claude Code Playground\`, hay **sistemas que no viajan por
`git push`** (ver "Fuera de este repo", al final).

## Infra y convenciones (importantes)
- **Deploy backend:** `cd ortodonciarichard && git add . && git commit && git push`.
- 🔒 **El repo es PÚBLICO** (sirve el sitio por GitHub Pages). Ningún dato personal puede
  quedar versionado: exports de pacientes, fechas de nacimiento, credenciales y tokens van
  siempre a `.gitignore` + disco persistente. Revisar `git status` antes de un `git add .`.
  ⚠️ **Dejarlo privado no es la solución**: sin GitHub Pro eso **apaga GitHub Pages** (el
  sitio cayó así el 2026-10-08). Lo que evita que Pages publique `CLAUDE.md` o el código es
  `_config.yml` (raíz): una carpeta o archivo interno nuevo en la raíz va a su lista.
- Render tiene `rootDir: admin`: **un push que no toca `admin/` no reinicia el backend**
  (el sitio se puede publicar de día sin cortar la agenda).
- **Nada de producción usa Claude** (verificado el 2026-12-11): sitio, Render, agenda, panel,
  F2, WhatsApp de Meta y correos funcionan con cualquier cuenta de Claude, o sin ninguna. Lo
  que sí corre con la cuenta de Claude del PC ESTUDIO3D: la mesa de ayuda (`soporte-clinica`,
  con su llave `claude setup-token`), la revisión diaria de evoluciones (tarea programada +
  Claude en Chrome) y las tareas programadas locales. Lista de verificación del cambio de
  cuenta: `Claude Code Playground\respaldo-cuenta-claude\LEEME.md`.
- **Secretos:** SIEMPRE como env vars en Render (`DENTIDESK_*`, `ADMIN_TOKEN`,
  `KIOSK_TOKEN`, `WA_TOKEN`/`WA_*`, `SMTP_USER`/`SMTP_PASS`, `CONSENT_SECRET`,
  `SEGUROS_SECRET`, `GOOGLE_SERVICE_ACCOUNT_JSON`, `PRINT_TOKEN`, `COMPRAS_SEED_*`).
  En local viven en `admin/scheduling_secrets.json` (gitignored). Nunca en git.
- **Persistencia:** JSON en disco persistente de Render, rutas derivadas de
  `PATIENT_INDEX_PATH` (patrón: cada módulo define sus paths con `os.environ.get`).
  Los `*.json` de runtime están gitignored. **Excepciones (SQLite):** Compras
  (`compras.db`) y la base analítica del proyecto (`clinica.db`).
- 🗄️ **El proyecto TIENE una base de datos: `clinica.db`** (desde el 2026-09-10;
  `admin/basedatos.py` es su dueño, con `kpi.py` y `clinico.py` encima). Agenda completa de
  5 años + registro clínico + pacientes + tabla `eventos` con el rastro de los otros ocho
  sistemas. Es donde se cruza cualquier dato con cualquier otro.
  ⚠️ **"Usarla" no es escribirle directo:** el estado operativo de cada sistema sigue en su
  JSON (regla 2) y llega a la base por un **adaptador** en `clinico.ADAPTADORES`. Un sistema
  nuevo necesita las dos cosas. Ver la **regla 9** del `CLAUDE.md`.
- **Auth del backend:** header `X-Admin-Token` vs env `ADMIN_TOKEN`
  (`_check_admin_token()` en server.py; sin token seteado = dev local permite todo).
  Hay tokens de menor alcance: `KIOSK_TOKEN` (tablet), `PRINT_TOKEN` (agente de
  impresión), y Compras tiene su propio login por usuario/rol (`X-Compras-Token`).
- 🕐 **Zona horaria — regla dura:** Render corre en **UTC**, 3-4 h ADELANTE de Chile.
  **NUNCA usar `datetime.now()` ni `date.today()`.** Siempre `fechas.ahora_chile()` /
  `fechas.hoy_chile()` (`admin/fechas.py`, único lugar; zoneinfo `America/Santiago`,
  paquete `tzdata` en requirements). Había 4 copias del helper y a `scheduling.py` le
  faltaba: la agenda online **le escondía horas válidas al paciente** todos los días.
  Los módulos con nombre propio (`consentimientos.ahora_chile`, `seguros.ahora_chile`,
  `stats._ahora_cl`, `compras.ahora_cl`, `cumpleanos.ahora_chile`) ahora delegan en él.
- 🧪 **Pruebas:** `cd admin && python test_todo.py` → **1.580 pruebas, 50 suites** (2026-12-11), cero red,
  cero correo, cero WhatsApp, cero DentiDesk. Se puede correr en cualquier momento, aun con
  producción andando. Correrlas antes de cada push. El número que manda es el que imprime
  `test_todo.py` al terminar, no el que diga un `.md`.
- 🔑 **Auth — no se olvide:** el control de acceso se escribe a mano en cada handler
  (121 copias de `if not _check_admin_token()`). `test_seguridad.py` recorre TODAS las
  rutas y **falla si agregas una sin llave** y sin declararla pública con su razón. Si
  falla, no agregues tu ruta a la lista sin pensarlo antes.
- 🚫 **Rutas de administración:** van al set `RUTAS_SOLO_LOCAL` de `server.py`, **nunca**
  un `if EN_RENDER` suelto dentro de la función. Tener dos mecanismos fue lo que dejó
  `/api/upload` abierto en producción.
- **Paciente de prueba:** Alberto Del Real — RUT `&lt;RUT_PACIENTE_PRUEBA&gt;`,
  `&lt;EMAIL_PACIENTE_PRUEBA&gt;`, celular `&lt;CELULAR_PACIENTE_PRUEBA&gt;`. Autorizado crear
  citas de prueba. ⚠️ NUNCA escribir a `&lt;CELULAR_TERCERO_NO_ESCRIBIR&gt;` (difiere en un
  dígito del anterior y es de un tercero real).
- 🔑 **Los valores reales de esos marcadores `&lt;ASI&gt;` viven en `DATOS-PRIVADOS.md`**
  (gitignored, en la raíz del proyecto). Este archivo y `CLAUDE.md` son PÚBLICOS —
  no volver a escribir en ellos un RUT, celular, email o ID de Meta/Drive.
- Sin frameworks front (HTML/CSS/JS vanilla, intencional). Python 3.11.

## DentiDesk — hechos duros (la clave de casi todo)
`app.dentidesk.cl`. **La API oficial solo tiene 6 endpoints** (authentication,
getAgendaDay, updateAgenda, getAgendaStatus, createAgenda, getAvailableHours) y
**NO expone**: búsqueda de paciente por RUT, ficha clínica, evoluciones, ni boletas.
- **JWT de un solo uso** (cada consulta = 2 round-trips; no cachear el token).
- `getAgendaDay` **sí** trae `IdStatus` numérico y `BookedBy` (con el literal
  `'Agendado via web'`), y devuelve agenda de **hace 5 años** — verificado 2026-08-21.
  Lo que NO trae es `IdReason`. La clínica **no agenda los sábados**.
- **Dedup de pacientes por RUT+EMAIL** (email que no coincide → ficha duplicada).
  Por eso existe la base local `pacientes.py` (`patient_index.json`).
- IDs reales: **IdLocation 408**; profesionales **Octavio 9412 / Rodrigo 8452 /
  Alberto 639 / Patricio 9308**. IdStatus: 2120 nueva, 40968 confirmado-semana-WA,
  32180 confirmado-WA, 2122 cancelado, 2132 reagendado.
- `updateAgenda` SOLO cambia el IdStatus (no mueve hora ni duración — verificado).
- `getAgendaDay` no trae bloqueos/feriados; `getAvailableHours` sí (401 = día sin horas).
- **Lo que NO está en la API se lee scrapeando la web con la SESIÓN del navegador**
  (desde la extensión / fetch same-origin): evoluciones en `historial.php?id_paciente=`,
  boletas DTE en `POST ajax/ajaxConfigIntegracionSii.php` (`accion=sii_consultar_dtes_emitidos&mes=N`).
  El login tiene reCAPTCHA → no se puede automatizar login server-side.

## Revisión y limpieza (2026-07-25)

Auditoría completa del proyecto tras 3 meses de crecer copiando y pegando. Lo que se
arregló y **no hay que volver a romper**:

- **`/api/upload` estaba abierto en Render**: sin token, sin bloqueo solo-local y sin
  sanear el nombre (un `../` escribía fuera de `images/`). Cerrado + prueba de regresión.
- **Datos personales en el repo público**: RUT, celular y email salieron de `CLAUDE.md`
  y `RESUMEN-PROYECTO.md`; ahora usan marcadores `<ASI>` y los valores reales viven en
  **`DATOS-PRIVADOS.md`** (gitignored, en la raíz).
- **XSS en la pestaña Equipo del panel**: el nombre se interpolaba crudo en `onclick`.
  Ahora todo pasa por `_esc()` y los botones referencian la POSICIÓN, no el nombre.
- **Huso horario**: ver la regla dura más arriba. Era el bug más caro del proyecto.
- **`stats.py` perdía reservas**: único módulo de persistencia sin lock; su `eliminar()`
  hacía read-modify-write sin escritura atómica.
- **Excepciones tragadas** en 8 sitios, la peor: si fallaba `marcar_enviada` el barrido
  le reenviaba la confirmación a un paciente que ya la tenía, sin dejar rastro.
- **Registros que crecían para siempre** (confirmaciones, recordatorios, recaptación):
  ahora podan. ⚠️ De cada RUT se conserva SIEMPRE el último envío (la guarda
  `enviado_reciente` se calcula sobre él) y un programado `pendiente` no se poda nunca.
- **Sitio de 43,6 MB a 23,8 MB**, carga inicial 78 KB: imágenes recomprimidas (el poster
  del hero pesaba 5 MB), `preload="metadata"` en el video (11,9 MB que se bajaban solos)
  y `loading="lazy"` en 17 imágenes. Nueva variable `--gold-text` para texto sobre fondo
  claro: el dorado de marca da 2,29:1 de contraste y falla WCAG AA.
- **Panel**: la pestaña WhatsApp usaba `wa_token`/`wa_url` propios en vez de las claves
  compartidas `stats_token`/`stats_url` — el token puesto en Estadísticas no se propagaba.

**Deuda de mantenimiento — saldada (2026-07-28):**
- 9 copias del guardado JSON → `jsonstore.py`.
- Andamiaje triplicado de los 3 sistemas de avisos → `avisos.py`. Habían divergido:
  a `control_dental` le faltaban `lista_no_molestar()` y `en_no_molestar()`, así que
  `server.py` leía su registro a mano.
- 5 copias del sobre de los correos → `notify._email_layout()`. Verificado comparando
  el HTML generado antes y después: **idéntico carácter por carácter** en las 6 variantes.
  ⚠️ Los estilos van EN LÍNEA y la maquetación es con `<table>` anidadas a propósito: es
  lo único que Gmail y Outlook renderizan igual. No "modernizar" a CSS externo.
- El patrón remoto de las 6 pestañas del panel → `remotoUrl/Token/Headers/Fetch/Init`.
  Nota honesta: acá el conteo de líneas casi no bajó (la duplicación eran fragmentos de
  1-3 líneas repartidos, no bloques). El "~70% del JS duplicado" de la auditoría inicial
  estaba sobrestimado; el valor real es que la lógica vive en un solo lugar.

Hueco preexistente que NO se tocó: `_segFetch`/`_cdFetch`/`_satFetch` del panel no revisan
403 ni error de red, a diferencia de las otras tres pestañas.

## Backend: módulos (`admin/`)
- `fechas.py` — **hora de Chile, único lugar**. `ahora_chile()` / `hoy_chile()` /
  `ahora_chile_aware()`. Todo lo demás delega acá (ver la regla dura arriba).
- `jsonstore.py` — **el guardado de datos, único lugar**. `JsonStore(path, default,
  indent, claves, default_si_falta)` con escritura atómica, lock propio (RLock) y
  `actualizar(fn)` para el read-modify-write indivisible. Lo usan los 9 módulos que
  antes reimplementaban `_load`/`_save`. ⚠️ Si un archivo se corrompe, **NO se pisa**:
  se aparta como `.corrupto-<n>` y queda aviso en el log. Excepción: `stats.py` no lo
  usa porque sus archivos son JSONL (una línea por reserva, con append constante).
- `avisos.py` — lo que comparten recaptación / control dental / NPS: `rut_key()`,
  `ListaNoMolestar`, `bloqueo()` y `primera_guarda()`. **`no_molestar` se evalúa
  siempre primero y nunca es forzable** — es el opt-out del paciente, ningún override
  del F2 lo salta. Los opt-out son independientes entre sistemas a propósito.
- `test_todo.py` — corre TODAS las suites de una vez: **1.580 pruebas en 50 suites** (2026-12-11), cero
  red / correo / WhatsApp / DentiDesk (se pueden correr con producción andando). El número
  que manda es el que imprime al terminar, no el que diga un `.md`. **Obligatorio antes de
  cada `git push`**, que en este proyecto ES el deploy.
- `server.py` — todas las rutas Flask + schedulers en hilos (`_loop_*`). ~10,2k líneas,
  ~330 rutas (2026-12). `test_loops.py` revisa que ningún `_loop_*` lea una variable antes
  de asignarla (un error así se lo traga el `except` del loop sin que nada se vea roto).
- `scheduling.py` + `scheduling_config.json` — reglas de negocio, motivos, IDs,
  ocupación simulada. `dentidesk.py` — cliente de la API (modo mock si `enabled=false`).
- `notify.py` — email SMTP Gmail + `.ics`; despacha email/WhatsApp. `wa_cloud.py` —
  cliente WhatsApp Cloud API. `confirmaciones.py`, `recordatorios_wa.py`,
  `webhook_wa.py` — automatización de confirmaciones/recordatorios/botones.
- `pacientes.py` — base local anti-duplicados RUT→{nombres,apellidos,email,telefono}.
- `consentimientos.py` (+ `consentimiento.html`, `drive_backup.py`) — firma digital.
- `seguros.py` (+ `seguros_secretaria.html`, `seguros_seed/`) — formularios de reembolso.
- `compras.py` (+ `compras.html/js`, `print_agent.py`) — compras/stock (SQLite).
- `texto.py` — **quitar tildes para buscar y comparar** (`sin_tildes`). ⚠️ Es la casa donde
  tienen que llegar las **7 copias** que siguen repartidas por el repo (`control_dental`,
  `cumpleanos`, `dentidesk`, `fairest`, `fichas` ×2, `genero`); migrarlas es un commit aparte.
- `carpetas.py` + `carpeta_agent.py` — encontrar y abrir la carpeta de fotos del paciente en
  `\\DIGITAL1`. ⚠️ **El único código de `admin/` que NO corre en Render**: `carpeta_agent.py`
  es un programa local que se instala en cada PC de la clínica (ver el paquete
  `../instalar-carpeta-paciente/`). `carpetas.py` sí es cerebro puro y se prueba sin red.
- `basedatos.py` — dueño del archivo **`clinica.db`** (gitignored: tiene RUT y datos de
  salud). Se llamaba `kpi.db` hasta el 2026-09-10 y el renombre es automático.
- `clinico.py` — **capa clínica y de eventos** sobre esa misma base: proyecta los informes
  de evaluación, las mediciones y los otros 8 sistemas, para poder cruzar cualquier dato
  con cualquier otro. Trae el contador de muestra de la normativa propia de Bishara.
- `kpi.py` — **datamart de KPIs** (sobre `clinica.db`). Copia local de
  la agenda + las consultas que la convierten en indicadores. Cero red al consultar.
  Segunda excepción legítima a la regla del JSON, igual que `compras.py`.
- `memoria.py` — límite de arenas de malloc + `memoria.tarea()` alrededor de cada tarea
  pesada (gc + `malloc_trim`). Render tiene 512 MB (ver "Operación en producción").
- Módulos nuevos de oct-dic 2026 (detalle en sus secciones de `CLAUDE.md`):
  `perfil.py` + `referidos.py` + `geocodificar.py` (perfil de pacientes), `tareas.py`
  (tareas del personal), `casos.py` + `estudios.py` (casos tratados), `llamadas_perdidas.py`
  y `mensajes_libres.py` (WhatsApp entrante), `reagenda_pendientes.py`, `fotos_finales.py`
  (aviso de collage), `genero.py` (sexo sugerido por el nombre), `tamizaje_link.py`.
- `panel.html` — panel admin (pestañas; las "remotas" hablan directo a Render con ADMIN_TOKEN
  y las claves compartidas `stats_url`/`stats_token`).

## Sistemas construidos (una línea + dónde mirar en CLAUDE.md)
- **Agendamiento online** — modal 4 pasos en el sitio → crea cita en DentiDesk.
  Caché de disponibilidad. → "Agendamiento online".
- **Confirmaciones de cita** — online al instante + barrido 4 ciclos/día + manual F2. → "Confirmaciones".
- **WhatsApp Cloud API (Meta)** — confirmaciones/recordatorios + webhook Confirmo/Anular
  que actualiza DentiDesk. **WABA REAL `&lt;WABA_ID_REAL&gt;`**, número +56 9 3355 8189.
  ⚠️ crear plantillas SIEMPRE en la WABA real, no en la de prueba. → "WhatsApp Cloud API".
- **Consentimientos informados** — F2 → link firmado (celular/tablet) → PDF reportlab
  + respaldo Google Drive. → "Consentimientos informados".
- **Seguros complementarios** — F2 tras emitir boleta → rellena el PDF OFICIAL de la
  aseguradora (**las 7 mapeadas**: Zurich, Colmena, MetLife, BUPA, Bice Vida, Consorcio,
  Vida Cámara — motor de relleno AcroForm/overlay con PyMuPDF) con datos+glosa de la boleta
  → email. Auto-envío opcional (vigilante en la extensión, APAGADO por defecto). → "Seguros
  Complementarios".
- **Recordatorio de control (recaptación)** — la asistente abre la cita de la última
  atención, F2 → WhatsApp al paciente para que agende. 3 guardas (no molestar / ya tiene
  hora / enviado hace poco). Reemplazó al Google Sheet "PACIENTES POR LLAMAR" — no
  revivirlo. → "Recordatorio de control".
- **Recordatorio de Control Dental** — al paciente con aparatos fijos/alineadores le llega un
  email cada 6 meses para que vaya a su dentista general. La inscripción es automática: un
  barrido diario de la agenda detecta instalaciones y retiros. Control manual desde F2 y
  panel. ⚠️ En el barrido de días pasados NO se usa `dentidesk._ESTADOS_INACTIVOS` (incluye
  "Atendido", que ahí es justo la señal buena). → "Recordatorio de Control Dental".
- **Compras / Gastos / Stock** — app con login/roles propios, SQLite, escaneo, etiquetas. → "Compras".
  Lo de sep-dic 2026: fusionar productos duplicados, etiquetas QR en hojas de stickers
  (Demarka 7001, recuerda los stickers usados), factura en dos manos (uno ingresa el total,
  Inventario los productos), forma de pago por tarjeta para cuadrar la cartola, pago en
  cuotas, edición completa de una compra, compra por paquetes, **gastos fijos del mes**
  (tab admin) y marca de **naturaleza** (inversión / no es gasto / duplicado: se marca, no
  se borra). Rol **Inventario**: solo lo operativo, Historial de los últimos 2 meses, sin
  totales ni proveedores 🔒 confidenciales — el filtro lo aplica el **servidor**.
- **NPS / Satisfacción por WhatsApp** — barrido de citas atendidas → encuesta de 3 botones
  (Excelente/Buena/Puede mejorar). Promotor → link de reseña Google con el nombre del doctor;
  detractor → aviso a recepción. Módulo `nps.py`, override manual desde F2 (Enviar/No Enviar),
  pestaña "Satisfacción" en el panel. Arranca APAGADO (falta plantilla Meta + baseline). → "NPS / Encuesta de satisfacción".
- **Fechas de nacimiento y cumpleaños** — la base de pacientes ya tiene `fecha_nacimiento`
  (+ `id_paciente`), importada del export "Listado de Cumpleaños" de DentiDesk (**es una tabla
  HTML disfrazada de `.xls`**, se parsea con bs4). Cobertura ~49%. Se autorrellena en Seguros
  y alimenta la sección de cumpleaños del reporte diario (`cumpleanos.py`). → "Fechas de
  nacimiento y cumpleaños".
- **Asistente F2** — extensión MV3: `content.js` lee el modal, `background.js` hace los
  fetch, `config.js` (apiBase + adminToken en texto plano → no subir a repo público). → "Asistente F2".
- **PSQ (cuestionario de sueño pediátrico)** — página pública `/psq` (sin sesión, como
  `/consentimiento`): el apoderado responde el PSQ-CL de 22 ítems (versión chilena
  validada, Bertrán et al. 2024), el backend calcula el puntaje (corte 0,227) y envía el
  resultado por email al doctor que atendió por última vez al paciente en DentiDesk
  (`dentidesk.doctor_de_paciente`, hilo aparte para no bloquear la respuesta). Sin doctor
  resuelto o sin email configurado (`EMAIL_<DOCTOR>`) → cae a recepción. → "PSQ".
- **Panel de KPIs** — `kpi.py` mantiene un **datamart SQLite** con una copia de la agenda
  (61.342 citas desde 2021, backfill por API en 10 min) que se alimenta sola con
  `_loop_kpi_cosecha`. Pestaña "📊 KPIs" en el panel: captación, **destino de cada primera
  consulta** (inició / volvió sin iniciar / **perdido** / aún indeterminado), ocupación de
  sillón, fugas y flujo neto de cartera, todo comparado contra el año anterior.
  ⚠️ Mirar `tasa_no_ocurrio`, **no** `tasa_inasistencia`: en 2023 la clínica cambió cómo
  etiqueta las citas incumplidas y la inasistencia "cayó" a 0,2% sin que la fuga real
  (~21%) se moviera. → "Panel de KPIs".
  ⚠️ **Tasas solo sobre cohortes cerradas**: hasta el 2026-09-25 la conversión de un
  período reciente daba 100% por construcción (sesgo de supervivencia). Destinos manuales
  de la primera consulta desde el panel (en tratamiento / control programado con mes / no
  requiere / no inicia), y los **controles programados** se comparan solos contra la agenda.
  Gastos, margen y **costo hora sillón** desde Compras: el margen solo usa meses con boletas
  y gastos completos. → "Destino de la primera consulta", "Gastos en la pestaña KPIs".
- **Reporte semanal de KPIs** — correo de los lunes al Dr. Alberto con 4 áreas
  (`reporte_semanal.py`). Desde 2026-08-21 lee del datamart. → "Reporte semanal".
- **Informe de evaluación** — el paciente pagaba $50.000 y el único papel que se
  llevaba era el presupuesto. Ahora el Dr. abre `/informe-pc` desde el F2 (en cualquier
  cita), marca casillas y guarda; recepción imprime **tres hojas** y las
  entrega junto al presupuesto: informe de evaluación (con las mediciones del escáner Medit
  y su **curva de crecimiento estilo OMS**, normativa de Bishara 1997), tamizaje de vía aérea
  y sueño (PSQ-CL o STOP-BANG + FAIREST-6/6+4) y orden de exámenes. ⚠️ El tamizaje **no
  diagnostica** y el código impide vincular expansión palatina con apnea. Línea base antes de
  encender: **39,2% de conversión primera consulta → estudio**, plana en 5 años.
  Desde el segundo informe las curvas muestran la trayectoria del paciente.
  → "Informe de evaluación".
- **Carpeta de fotos del paciente** (2026-09-15/16) — botón en el F2 que abre el Explorador
  directo en la carpeta del paciente dentro de `\\DIGITAL1\Registros Pacientes` (7.745
  carpetas). ⚠️ **Es el único sistema que NO pasa por Render**: una extensión de Chrome no
  puede abrir el Explorador, y la ventana tiene que abrirse en el PC donde se apretó F2, así
  que hay un **ayudante local** (`admin/carpeta_agent.py`) escuchando en `127.0.0.1:8777`.
  No crea estado en el backend. Se reparte con un **paquete fuera del repo**
  (`../instalar-carpeta-paciente/`, 22 MB, trae Python embebido) — ⚠️ es una COPIA: tras
  tocar el código hay que correr su `ACTUALIZAR-PAQUETE.bat` y reinstalar PC por PC, nada
  viaja por `git push`. Desde el 2026-09-22 el ayudante **trae solo las actualizaciones
  del F2** desde `\\ESTUDIO3D\dentidesk-assistant` (cada hora; Chrome las toma al
  reiniciarse). → "Carpeta de fotos del paciente desde el F2".
- **Aviso de collage post-tratamiento** (2026-09-04) — detecta la primera cita atendida
  después de un retiro de aparatos (no un motivo "fotos": casi no se usa) y manda un correo
  diario al Dr. Alberto. Arranca APAGADO. → "Aviso de collage post-tratamiento".
- **Sexo sugerido por el nombre** (`genero.py`, 2026-09-01) — solo como sugerencia en el
  informe de evaluación; ⚠️ **nunca** en el saludo de un mensaje. → "Sexo del paciente".
- **Llamadas de WhatsApp** (2026-09-22) — el número vive en la Cloud API y nadie puede
  contestar: se rechaza la llamada, se le responde por escrito y se avisa a recepción. El
  botón de llamar no se puede esconder hasta subir a TIER_2000. → "Llamadas de WhatsApp".
- **Mensajes escritos al WhatsApp** (2026-10-08) — correo a recepción a los 5 min si nadie
  contestó desde la bandeja; auto-respuesta solo fuera de horario. → "Mensajes escritos".
- **Perfil de pacientes** (2026-10-02/06) — pestaña "👥": quién llega, quién inicia, de
  dónde (mapa de calor, Censo 2024, Nominatim) y por recomendación de quién (`referidos.py`
  aprende de lo que se confirma). Estado de cada paciente (`kpi.estado_pacientes`). La
  extensión F2 sube cada día el **Listado de pacientes** de DentiDesk (direcciones nuevas).
  ⚠️ "Las Condes / Las Condes" es el **relleno por defecto** de DentiDesk, no una dirección.
  ⚠️ Intereses solo de lo que el paciente contó en la ficha: **nunca** cruzar con redes
  sociales. → "Perfil de pacientes".
- **Tareas para tiempos muertos** (2026-10-14) — sitio `/tareas` con los mismos usuarios
  de Compras pero **rol separado por sitio**; propuesta diaria al Dr. por correo antes de
  publicar (abrir el link nunca aprueba). → "Tareas para tiempos muertos".
- **Observador de fotos de DIGITAL1** (2026-10-23) — vive fuera del repo; del backend solo
  usa `/api/fotos/agenda-dia` y `/api/fotos/aviso`. → "Observador de fotos".
- **Seguros: boleta anterior** (2026-11-11) — formularios de atenciones pasadas eligiendo
  la boleta desde el F2 (6 meses atrás). → "Formulario de una atención PASADA".
- **Buscador de casos tratados** (2026-12-10) — pestaña "🔎 Casos tratados": arma
  "episodios" de tratamiento desde la agenda (aparato, fase, edad al inicio, duración) y
  los cruza con los **estudios de ortodoncia de DentiDesk** (cefalometría, clases de Angle,
  diagnóstico), que la extensión F2 lee con la sesión del navegador. La fase es una regla
  propuesta, falta que el Dr. la confirme. → "Buscador de casos tratados".

## Operación en producción (lo aprendido en oct-2026)
- **`GET /api/salud`** (público, sin datos personales) es lo primero que se mira ante
  cualquier reclamo: `uptime_s` (¿se reinició?), consultas lentas, `memoria_mb`,
  `topes_activos`/`ip_fuente`, `scheduler_aqui`.
- **Lentitud de la agenda online**: no era el código sino la falta de CPU de Render ante
  ráfagas de llamadas a DentiDesk. Sesión HTTP compartida (`dentidesk._HTTP`), agenda
  cacheada y un calentador que la mantiene en memoria. Toda llamada nueva a DentiDesk debe
  usar `_HTTP.post`. Los GET del frontend se reintentan solos; **los POST nunca**.
- **Topes por IP**: el tráfico entra por Cloudflare, así que la IP real es
  `CF-Connecting-IP` (`server._ip_cliente()`). Y `@rate_limit` va **debajo** de
  `@app.route`, o no existe (hay prueba).
- **Memoria (512 MB)**: Render arranca gunicorn con `--preload`, así que el scheduler
  arranca con la **primera solicitud** del proceso, no al importar. Las marcas de "ya corrió
  hoy" de los loops viven en disco (`loops_estado.json`). Respaldo a las 04:30; ⚠️ no
  copiar las bases con SQLite (`backup()`/`VACUUM INTO` se colgaron en Render).

## Fuera de este repo (`Claude Code Playground\`)
No se despliegan con `git push` y **no se versionan** (llevan tokens o datos de pacientes):
- `soporte-clinica/` — mesa de ayuda "🆘 Ayuda" de los PC; servidor en ESTUDIO3D :8790,
  responde con Claude (`claude -p`). Lee su `CLAUDE.md` y `PROTOCOLO.md`.
- `revision-evoluciones/` — runbooks de la revisión diaria de evoluciones (tarea
  programada 09:00/14:00/18:00 con Claude en Chrome); manda los correos vía el backend.
- `ordenar-fotos/` — observador que aprende a ordenar fotos en DIGITAL1 (`LEEME.md`).
- `respaldo-digital1/` — respaldo nocturno de `\\DIGITAL1\Registros Pacientes` a Drive.
- `instalar-carpeta-paciente/` — paquete para instalar el F2 + ayudante en un PC.
- `dentidesk-assistant/` — la extensión F2 (`config.js` con el ADMIN_TOKEN).
- `respaldo-cuenta-claude/` — respaldo y lista de verificación del cambio de cuenta de
  Claude (2026-12-11).

## Memorias (contexto que no está en el código)
Viven en el PC, no en la cuenta de Claude: `C:\Users\ESTUDIO3D\.claude\projects\
C--Users-ESTUDIO3D-Claude-Code-Playground\memory\` (las generales: `ortodoncia-richard-backend`,
`asistente-f2-dentidesk`, `whatsapp-cloud-api-ortodoncia`, `seguros-complementarios`,
`red-internet-failover`…) y `...-ortodonciarichard\memory\` (horario del personal, mesa de
ayuda, red, DIGITAL1, observador de fotos, cambio de cuenta). Índice en cada `MEMORY.md`.
`CLAUDE.local.md` (gitignored) las enlaza para las sesiones abiertas dentro de este repo.

## Para un producto NUEVO relacionado
Reutilizable directo: el backend Flask en Render (agrega un módulo autocontenido +
rutas en server.py, mismo patrón), la base local de pacientes, `notify.py`/`wa_cloud.py`
para avisar, el patrón de página pública con token firmado (consentimientos/seguros son
el molde), y la extensión F2 como puente hacia DentiDesk (leer el modal / scrapear con
la sesión). El límite recurrente es siempre el mismo: **DentiDesk expone poco por API;
lo demás se lee desde el navegador con la sesión activa.**
