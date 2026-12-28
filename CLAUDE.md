# CLAUDE.md — Ortodoncia Richard

Contexto completo del proyecto para retomar en cualquier sesión futura.

> **¿Sesión nueva o producto relacionado? Lee primero [`RESUMEN-PROYECTO.md`](RESUMEN-PROYECTO.md)**
> — mapa de una página (arquitectura, infra, hechos duros de DentiDesk) con
> punteros a las secciones de acá. Este CLAUDE.md tiene el detalle fino de cada
> sistema; el RESUMEN es para no cargar todo el contexto.

---

## ⚠️ LEE ESTO ANTES DE ESCRIBIR CÓDIGO (revisión del 2026-07-28 · regla 9 el 2026-09-10)

El proyecto creció 3 meses copiando y pegando: cada sistema nuevo se escribió "con el
molde" del anterior. Eso dejó el mismo helper reimplementado 4, 5 y hasta 9 veces, y
—lo caro— **copias que divergieron**: un arreglo aplicado en ocho de nueve lugares.

En julio de 2026 se hizo una revisión completa y se extrajeron las piezas comunes. **Si
vas a trabajar en cualquier sistema de este repo, estas 9 reglas te aplican**, sin
importar si tocas seguros, compras, consentimientos, NPS o el sitio.

### 1. 🕐 Nunca `datetime.now()` ni `date.today()` → usa `admin/fechas.py`
Render corre en **UTC**, 3-4 h ADELANTE de Chile. Un reloj pelado no es "ahora", es el
futuro. Usa `fechas.ahora_chile()` (naive, hora de pared) / `fechas.hoy_chile()` /
`fechas.ahora_chile_aware()` (con offset).
> **Por qué importa tanto:** había 4 copias del helper y a `scheduling.py` le faltaba.
> Resultado: **la agenda online le escondía horas válidas al paciente todos los días**.
> También rechazaba programar un recordatorio "para hoy" después de las 20:00 y estampaba
> la fecha del día siguiente en los PDF de consentimiento firmados.

### 2. 💾 Nunca escribas tu propio `_load`/`_save` → usa `admin/jsonstore.py`
`JsonStore(path, default=..., indent=..., claves=..., default_si_falta=...)` te da
escritura atómica, lock propio y `actualizar(fn)` para el read-modify-write indivisible.
> **Bonus que no debes perder:** si un archivo se corrompe, **NO se pisa** — se aparta
> como `.corrupto-<n>` y avisa en el log. Antes se devolvía el default y el siguiente
> guardado borraba todo en silencio. Excepción legítima: `stats.py` usa JSONL (append
> por línea), no documentos JSON.

### 3. 📣 ¿Sistema nuevo que le escribe al paciente? → hereda de `admin/avisos.py`
`rut_key()`, `ListaNoMolestar`, `bloqueo()` y `primera_guarda()`. El contrato de
`evaluar()` es: `None` si se puede enviar, o `{'motivo','detalle','puede_forzar'}`.
`detalle` lo LEE UNA PERSONA en el panel del F2, no es un log.
> **Regla que no se negocia:** `no_molestar` se evalúa **siempre primero** y **siempre
> con `puede_forzar=False`**. Es el opt-out del paciente; ningún override manual lo salta.
> Los opt-out son **independientes entre sistemas** a propósito: "no me manden encuestas"
> no es "no me avisen de mi control".

### 4. 🔑 ¿Endpoint nuevo en `server.py`? → llave o lista de públicas
El control de acceso se escribe a mano en cada handler (121 copias de
`if not _check_admin_token()`). **`test_seguridad.py` recorre las 162 rutas y falla si
agregas una sin llave** y sin declararla pública con su razón escrita. Si el test falla,
no agregues tu ruta a la lista sin pensarlo: pregúntate si de verdad debe ser pública.
> **Por qué existe esa guarda:** `/api/upload` quedó **abierto en producción** durante
> meses — sin token, sin bloqueo y sin sanear el nombre del archivo.

### 5. 🚫 ¿Ruta de administración? → va al set `RUTAS_SOLO_LOCAL`
**Nunca** un `if EN_RENDER: return 403` suelto dentro de la función. Tener dos mecanismos
para lo mismo es exactamente lo que dejó `/api/upload` sin ninguno de los dos.

### 6. ✉️ ¿Correo nuevo? → `notify._email_layout(titulo, cuerpo, pie, title_tag)`
Los 5 correos comparten el sobre (cabecera navy, marca en dorado, pie). Aporta solo tu
contenido. La dirección, el teléfono y la web salen de constantes.
> ⚠️ **Los estilos van EN LÍNEA y la maquetación es con `<table>` anidadas a propósito.**
> No es descuido ni código viejo: es lo único que Gmail y Outlook renderizan igual. **No
> lo "modernices" a CSS externo o flexbox.**

### 7. 🖥️ ¿Pestaña nueva en `panel.html` que hable con Render?
Usa `remotoUrl/remotoToken/remotoHeaders/remotoFetch/remotoInit`, y **las claves
compartidas `stats_token` / `stats_url`**.
> **Por qué:** la pestaña WhatsApp usaba `wa_token`/`wa_url` propias. El admin cambiaba
> el token en Estadísticas y ahí seguía el viejo — parecía que el token no servía.
> Y todo dato que venga del backend pasa por `_esc()` antes de ir a `innerHTML`: en la
> pestaña Equipo se olvidó y un nombre con apóstrofe rompía la fila (y uno armado a
> propósito robaba el ADMIN_TOKEN del `localStorage`).

### 8. 🧪 Antes de cada `git push`: `cd admin && python test_todo.py`
**1.065 pruebas, 39 suites, cero red / cero correo / cero WhatsApp / cero DentiDesk.** Se
pueden correr con producción andando. (Este número queda viejo cada vez que se suma una
suite; el que manda es el que imprime `test_todo.py` al terminar.) Recuerda que **`git push` ES el deploy**: Render
redespliega solo.

### 9. 🗄️ El proyecto TIENE una base de datos: `clinica.db`. Todo dato nuevo tiene que llegar a ella
Desde el 2026-09-10 existe **una sola base analítica** (`admin/basedatos.py` es su dueño;
`admin/kpi.py` y `admin/clinico.py` viven encima). Tiene la **agenda completa de 5 años**
(61.342 citas), el **registro clínico** (informes, mediciones, oclusión, hallazgos,
órdenes, tamizajes), los **pacientes** y una tabla **`eventos`** con el rastro de los otros
ocho sistemas. Ahí se cruza cualquier dato con cualquier otro sin salir de SQL.

⚠️ **"Usar la base" NO significa escribirle directo.** Es la confusión fácil y sería un
error. El contrato es:

| Qué | Dónde vive | Cómo llega a la base |
|---|---|---|
| **Estado operativo** de tu sistema (qué se envió, qué está pendiente) | su propio JSON, con `jsonstore` (**regla 2**) | un **adaptador de 10 líneas** en `clinico.ADAPTADORES` |
| **Datos con relaciones reales** y `GROUP BY` | tabla tipada en `clinica.db` | directo (molde de `kpi.py`) |

**Por qué los operativos siguen separados:** hoy, si el registro de seguros se corrompe,
los recordatorios de WhatsApp siguen funcionando. Con todo escribiendo al mismo archivo,
cada una de las decenas de escrituras diarias pasa a ser un riesgo para todo lo demás. Y
`jsonstore` ya da escritura atómica, lock, y **aparta** un archivo corrupto en vez de
pisarlo.

**Entonces, si agregas un sistema nuevo:** guarda su estado con `jsonstore` **y** súmale su
adaptador en `clinico.py` (`ADAPTADORES`), que reusa la función de listado que ya tienes.
Sin ese adaptador el sistema queda mudo para cualquier análisis futuro, que es exactamente
el problema que esta base vino a resolver.

**Para leer**, en cambio, la base es la fuente: `clinico.muestra()`, `clinico.filas_export()`
y todo `kpi.*`. No vuelvas a barrer DentiDesk ni a parsear JSON para responder una pregunta
que la base ya contesta.

> **Ejemplos, porque la pregunta salió sola:** *seguros complementarios* y *agenda online*
> ya están en la base **para leer y cruzar** — los seguros por su adaptador, la agenda por
> el barrido diario de DentiDesk (`BookedBy = 'Agendado via web'` marca las del sitio). Pero
> ninguno de los dos le **escribe**: `seguros.py` sigue guardando su JSON y el sitio sigue
> creando la cita en DentiDesk. Eso es el diseño, no una etapa pendiente.

⚠️ **La base NO es desechable.** Casi todo es una proyección reconstruible, pero
`disponibilidad` no se puede recuperar de ninguna parte (`getAvailableHours` solo responde
por días **futuros**). Está en `backup.py`, que lista los archivos **por nombre escrito a
mano**: si alguna base cambia de nombre y no se agrega ahí, deja de respaldarse en silencio.

⚠️ **Lo que esta base nunca va a tener:** la ficha clínica real vive en DentiDesk, que solo
expone 6 endpoints de agenda. **No** hay odontograma, **no** evoluciones, **no**
radiografías. Una consulta que asuma un dato que no está da un resultado sesgado sin avisar.

El detalle completo está en *Base de datos clínica — CONSTRUIDA*, más abajo en este archivo.

### 🔒 Y lo de siempre: este repo es PÚBLICO
Ningún RUT, celular, email ni ID de Meta/Drive en archivos versionados. Los valores reales
viven en **`DATOS-PRIVADOS.md`** (gitignored, en la raíz) y acá se usan marcadores `<ASI>`.
Antes de un `git add .`, mira `git status`.

---

## El proyecto

Sitio web estático de una página (scroll) para la **Clínica Ortodoncia Richard**, Las Condes, Santiago, Chile. Construido con HTML + CSS + JavaScript puro, alojado en GitHub Pages.

- **Repositorio:** https://github.com/delreal90/ortodonciarichard
- **GitHub Pages:** https://delreal90.github.io/ortodonciarichard
- **Dominio propio:** https://ortodonciarichard.cl (DNS pendiente de configurar en nic.cl)
- **Servidor local de desarrollo:** Python `http.server` en puerto 3000, configurado en `.claude/launch.json`

---

## La clínica

**Nombre:** Ortodoncia Richard (no "Ortodoncistas Richard")
**Dirección:** Paul Harris 10.349, oficina 305, piso 3, Las Condes, Santiago
**Teléfono:** +56 2 2217 3499
**WhatsApp:** +56 9 3355 8189
**Email:** recepcion@ortodonciarichard.cl
**Horario:** Lunes a Viernes, 9:00 a 19:30 hrs
**Redes:** Facebook e Instagram como @ortodonciarichard

---

## El equipo

### Especialistas (con foto y modal de CV)
| ID en JS | Nombre | Rol |
|---|---|---|
| `octavio` | Dr. Octavio Del Real S. | Ortodoncista |
| `rodrigo` | Dr. Rodrigo Oyonarte W. | Ortodoncista |
| `alberto` | Dr. Alberto Del Real V. | Ortodoncista |
| `patricio` | Dr. Patricio Vial U. | Rehabilitador Oral e Implantólogo |

Los 3 ortodoncistas son miembros de AAO, WFO y SORT Chile.
El Dr. Patricio Vial es miembro de implantología.

### Staff (placeholders — pendiente fotos y nombres)
- 2 Secretarias (placeholders S1, S2)
- 5 Asistentes Dentales (placeholders A1–A5)
- 3 Laboratorio y Aseo (placeholders L1–L3)

---

## Paleta de colores

```css
--navy:       #1A2E4A   /* color principal */
--navy-light: #243C5E
--navy-dark:  #111E30
--gold:       #C9A84C   /* acento dorado */
--gold-light: #D4B870
--white:      #FFFFFF
--light-bg:   #F0F5FB
--text-dark:  #1A2535
--text-mid:   #4A5568
```

Tipografía: **Playfair Display** (títulos) + **Inter** (cuerpo), ambas desde Google Fonts.
Íconos: **Font Awesome 6.5** vía CDN.

---

## Estructura de secciones

| Sección | ID | Descripción |
|---|---|---|
| Hero | `#inicio` | Video de fondo (0.75x velocidad), tagline, botones CTA |
| Nosotros | `#nosotros` | Descripción clínica, logos AAO/WFO/SORT Chile, 4 feature cards |
| Equipo | `#equipo` | Tabs (Especialistas/Secretaría/Asistentes/Laboratorio), modal CV al clic |
| Tratamientos | `#tratamientos` | Grid de 8 cards con fotos de casos clínicos |
| Clínica | `#galeria` | Galería de fotos + íconos de instalaciones |
| Agenda | `#agenda` | CTA con botón WhatsApp (preparado para DentiDesk) |
| Pacientes | `#pacientes` | Primera consulta (4 pasos) + FAQ en 6 tabs con acordeón |
| Contacto | `#contacto` | Formulario Web3Forms + mapa + datos + botones Google Maps/Waze |
| Footer | — | Logo, links, redes, datos de contacto |

---

## Archivos clave

```
index.html      ← estructura completa del sitio
css/styles.css  ← todos los estilos
js/main.js      ← lógica: nav sticky, modal doctores, FAQ tabs, acordeón, formulario
README.md       ← instrucciones de mantenimiento para el cliente
```

### Imágenes importantes
```
images/logo.jpg          ← logo celeste con fondo blanco (nav al hacer scroll)
images/logo-png.png      ← logo blanco sin fondo (nav sobre hero oscuro)
images/video.MP4         ← video del hero (reproducción a 0.75x)
images/sortch-png.png    ← logo SORT Chile
images/aao-png.png       ← logo AAO
images/WFO-png.png       ← logo WFO
images/urgencias.webp    ← guía de urgencias de la AAO (en sección Pacientes)
images/dr-*.jpeg/.png    ← fotos de los 4 doctores
images/ejemplo-*.jpg     ← fotos de casos clínicos (sección Tratamientos)
```

---

## Funcionalidades implementadas

- **Nav sticky** — transparente sobre hero, blanco con sombra al hacer scroll
- **Doble logo** — `logo-png.png` (blanco) sobre hero, `logo.jpg` (celeste) al hacer scroll
- **Hero con video** — `video.MP4` a 0.75x velocidad, fallback a `clinica-1.jpg`
- **Modal de doctores** — clic en card abre modal con foto, bio, formación y especialidades
- **Tabs del equipo** — Especialistas / Secretaría / Asistentes / Laboratorio
- **Placeholders con iniciales** — para staff sin foto aún
- **FAQ con tabs + acordeón** — 6 categorías, 25 preguntas extraídas del sitio Wix original
- **Primera consulta** — bloque de 4 pasos visuales
- **Formulario Web3Forms** — envía a recepcion@ortodonciarichard.cl
  - Access Key: `f0aa501d-602a-4212-ac11-16b414a91b61`
  - Si no está configurado, redirige a WhatsApp como fallback
- **Botones de navegación** — Google Maps y Waze desde la dirección
- **Scroll reveal** — animaciones suaves con Intersection Observer
- **Smooth scroll** — con offset del nav
- **Active nav link** — resalta la sección activa al hacer scroll
- **Mobile responsive** — breakpoints en 1024px y 640px

---

## SEO y búsqueda por IA (sitio) — 2026-07-24

Optimización del sitio estático para buscadores tradicionales y para asistentes/buscadores
de IA (ChatGPT, Claude, Perplexity, Google AI). Todo vive en el `<head>` de `index.html`
más dos archivos en la raíz. Commits `ef5af9d`, `63e7f48`, `c1fc64d`, `97bc69e`.

**Schema.org (JSON-LD en `index.html`, `<script type="application/ld+json">`):**
- **`Dentist`** — la clínica (nombre, dirección Paul Harris 10.349 of. 305, teléfono,
  horario, geo, área servida), con la lista de servicios/tratamientos.
- **4 doctores como `Physician`** (Octavio, Rodrigo, Alberto, Patricio) con `alumniOf`
  (universidad + año de titulación), membresías (`memberOf`: AAO/WFO/SORT Chile, Colegio de
  Cirujano Dentistas) y **credencial + `identifier` del Registro Nacional de Prestadores de
  la Superintendencia de Salud**, `recognizedBy` → GovernmentOrganization
  `rnpi.superdesalud.gob.cl`. Esto es señal fuerte de legitimidad para IA y Google.
  > ⚠️ **El N° va nombrado, nunca como lista suelta.** Acá decía
  > *"312378 / 48538 / 33401 / 40662"* después de enumerar *"(Octavio, Rodrigo, Alberto,
  > Patricio)"*, y se leía como dos listas paralelas — pero el JSON-LD de `index.html` está
  > en otro orden (Alberto primero). Ese malentendido puso el registro de otro doctor en
  > `scheduling_config.json` el 2026-08-25, o sea **en el informe firmado**. Los correctos:
  > **Octavio 48538 · Rodrigo 33401 · Alberto 312378 · Patricio 40662**. La fuente de verdad
  > es `js/main.js` (`doctorData[key].registro`), y `test_informe_pc.py` verifica que
  > `index.html` y `scheduling_config.json` coincidan con ella.

**Meta tags:** `canonical` a `https://www.ortodonciarichard.cl/`, Open Graph completo
(og:type/title/description/url/image/site_name/locale=es_CL), y señales geográficas
(`geo.placename` Las Condes, `geo.region` CL-RM). El schema además repite datos geográficos
visibles en el DOM (dirección/comuna) porque los crawlers de IA ponderan lo visible.

**`robots.txt`** (raíz) — `Allow: /` general + **permite explícitamente los crawlers de IA**:
GPTBot, OAI-SearchBot, ChatGPT-User, ClaudeBot, Claude-Web, PerplexityBot, Google-Extended.
Apunta al sitemap.

**`sitemap.xml`** (raíz) — home (priority 1.0) + `privacidad.html`. Al agregar páginas
nuevas indexables, sumarlas acá.

### Que las IAs nos recomienden — páginas citables (2026-10-07)

Simulando a un paciente que pregunta "¿qué ortodoncista me recomiendan en Las Condes?", la
clínica **no aparecía por nombre**: las IAs citaban Doctoralia, WhatClinic y el localizador de
la AAO (donde solo figura el Dr. Oyonarte y con otro teléfono). El sitio era una sola página y
la formación de los doctores solo existía en el modal (la inyecta `js/main.js`; un crawler no
ejecuta JS).

**`tools/generar_paginas.py`** genera desde UN archivo: 4 páginas de doctor (`dr-*.html`, bio,
formación, registro SIS, **publicaciones con DOI verificadas en PubMed/Crossref**), 5 guías por
pregunta del paciente (`ortodoncia-invisible-alineadores`, `ortodoncia-ninos`,
`respiracion-ronquido-ninos`, `ortodoncia-lingual`, `cirugia-ortognatica`), `tecnologia.html`,
`sitemap.xml`, `llms.txt` y el bloque `FAQPage` de la portada (copiado del acordeón, entre
marcadores `FAQ-SCHEMA`). Cada guía parte con una **respuesta corta** (el párrafo que una IA
cita) y lleva `MedicalWebPage` con `reviewedBy` = Dr. Alberto.
- ⚠️ **Editar el texto en el script y volver a correrlo**, nunca los `.html` generados. Si se
  edita una pregunta del acordeón de `index.html`, correrlo para que el schema no diverja.
- Los N° de registro los lee de `js/main.js` (fuente de verdad); falla si falta uno.
- Publicidad sanitaria: nada de "el mejor", ni promesas, ni cifras sin respaldo. El texto de
  sueño dice explícitamente que la ortodoncia no trata la apnea (white paper AAO 2026).
- En la portada: el H1 pasó a ser "Ortodoncistas especialistas · Las Condes, Santiago" (el
  lema "Experiencia y Excelencia" quedó como `.hero-title`), párrafo de credenciales en
  Nosotros, enlace "Perfil y publicaciones" en cada tarjeta (el click del modal lo ignora),
  "Guías para pacientes" bajo Tratamientos, `sameAs` con el perfil de Google y `url` por doctor.

**Buscadores registrados (2026-10-07):** Google Search Console (propiedad
`https://www.ortodonciarichard.cl/`, sitemap reenviado) y Bing Webmaster Tools (importado desde
Search Console, cuenta recepcion@). **IndexNow:** la clave es el archivo
`753f689572f04ff19ab1a88ec3d5f251.txt` de la raíz (no borrarlo) y
`.github/workflows/indexnow.yml` avisa a Bing de los `.html` que cambian en cada push a
`main` (espera 150 s a que GitHub Pages publique). ChatGPT y Copilot buscan en Bing.

**Lo que no es código y pesa más** (lo hace la clínica): mismo nombre/dirección/teléfono en
todos los directorios (localizador de la AAO, verificado buscando por dirección: **solo aparece el Dr. Octavio**, con teléfono `2217 3486`; el Dr. Oyonarte tiene ficha pero no sale en la búsqueda por dirección; el Dr. Alberto no tiene ficha; AgendaPro lista la clínica como "C. Richard" en **Lo Barnechea**). ⚠️ `7591065` NO es un teléfono viejo: es el **código postal** de Las Condes (un buscador lo leyó como teléfono). La clínica **no está** en WhatClinic. Perfiles de los 3
ortodoncistas en el localizador de la AAO y en Doctoralia; Google Business completo; ORCID /
Google Scholar de cada doctor que publica. Medir cada mes con las mismas ~15 preguntas en
ChatGPT, Gemini, Perplexity y Claude.

⚠️ **RUT terminado en K:** el fix `97bc69e` (validación de RUT en el agendamiento) salió en
la misma tanda pero NO es SEO — permite RUTs cuyo dígito verificador es K en el flujo de
agendar hora online.

---

## Cumplimiento Ley 21.719 / Protección de datos (sitio) — 2026-08-21

Chile: la **Ley 21.719** (protección de datos personales) entra en plena vigencia el
**1-dic-2026**. Aplica a cualquier sitio que recolecte datos (formularios, cookies, etc.).
El sitio se preparó técnicamente para cumplir; **el texto legal conviene validarlo con un
abogado** (esto NO es asesoría legal). Todo vive en el frontend estático.

- **Banner de cookies** — pequeño, esquina inferior izquierda (`.cookie-banner` en
  `index.html` + estilos en `css/styles.css` + script inline). Botones **Aceptar/Rechazar**;
  la elección se guarda en `localStorage['cookie-consent-v1']` y no vuelve a aparecer. En
  móvil ocupa el ancho abajo. Commit `914382e`.
- **Casilla de consentimiento en el formulario de contacto** — `.form-consent` en
  `index.html` (`#consentimiento`, `required`, desmarcada). Sin marcarla no se envía.
- **Casilla de consentimiento en el AGENDAMIENTO ONLINE** (2026-08-21) — en `pasoResumen()`
  de `js/agenda-dentidesk.js` (`#agendaConsent`, `.agenda-consent`, desmarcada). Es el paso
  final ÚNICO tanto de la reserva normal como del reagenda, así que cubre ambos flujos.
  `confirmarReserva()` retorna temprano (sin agendar, mostrando `#agendaConsentMsg`) si no
  está marcada. Texto: autoriza tratar datos personales **y de salud** (el motivo de
  consulta es dato sensible). Estilos `.agenda-consent*` en `css/styles.css`.
  ⚠️ La tarea programada `consentimiento-agenda-online` que debía hacer esto se disparó pero
  NO completó el trabajo (la app estaba cerrada / se interrumpió); se hizo a mano después.
- **`privacidad.html` actualizada** — referencia a la Ley 21.719 (y 19.628), sección de
  **datos sensibles/salud**, **derechos ARCOP** completos (acceso, rectificación,
  cancelación, oposición, portabilidad) + mención a la Agencia de Protección de Datos,
  sección de **cookies**, **tiempo de conservación** y lista de **proveedores** (DentiDesk,
  Meta, Google, Web3Forms, GitHub/Cloudflare). Ya estaba enlazada en el footer.

**Pendiente:** validación legal por un abogado; el otro sitio del usuario
(`clinicaestoril.cl`, en Wix) se cubrió aparte con el banner de cookies nativo de Wix + una
política de privacidad redactada para esa clínica (no vive en este repo).

---

## Integraciones y servicios externos

| Servicio | Uso | Estado |
|---|---|---|
| GitHub Pages | Hosting | ✅ Activo |
| Web3Forms | Formulario de contacto | ✅ Configurado |
| Google Fonts | Tipografías | ✅ Activo |
| Font Awesome 6.5 CDN | Íconos | ✅ Activo |
| Google Maps embed | Mapa en contacto | ✅ Activo |
| WhatsApp MCP | Claude puede leer y enviar mensajes WhatsApp | ✅ Activo |
| Claude in Chrome | Claude puede leer la agenda de DentiDesk visualmente | ✅ Activo |
| DentiDesk (app.dentidesk.cl) | Agenda online (API pendiente) | ⏳ Pendiente API |
| nic.cl DNS | Dominio personalizado | ⏳ Pendiente |

---

## DentiDesk — Estados de Cita

DentiDesk usa íconos de colores para indicar el estado de cada cita en la agenda:

| Estado | Descripción |
|---|---|
| No confirmado | Cita agendada sin confirmar aún |
| Confirmado | Paciente confirmó asistencia |
| Hora Cancelada | El paciente canceló la hora |
| Confirmado por e-mail | Confirmación vía correo |
| Cancelado por e-mail | Cancelación vía correo |
| Atendido | Paciente ya fue atendido |
| Re-agendado | La cita fue movida a otro horario |
| En Sala de Espera | Paciente llegó y espera en sala |
| En sillón | Paciente está en atención |
| Paciente no llega | No se presentó a la cita |
| Hora cancelada por la clínica | Cancelación iniciada por la clínica |
| No Contesta el Teléfono | Se intentó llamar sin éxito |
| Primera Consulta Ingresada | Nueva consulta inicial registrada |
| Ficha Primera Consulta | Primera consulta con ficha clínica |
| Confirmado por WhatsApp | Confirmación recibida por WhatsApp |
| Pidió cambiar su hora | El paciente tocó "Reagendar" en WhatsApp (IdStatus **33579**, renombrado 2026-08-07 desde "Falta enviada por WhatsApp"). **La cita sigue VIGENTE** hasta que concrete la nueva |
| 1 SEMANA Confirmado por WhatsApp | Confirmación enviada con 1 semana de anticipación |
| No seguir (conversado con tratante) | Paciente no continúa tratamiento |

### Sufijos en nombre del paciente
Los pacientes aparecen con sufijos que indican tipo de cita:
- `-D` = Dispositivo (control de aparato)
- `-DD` = posiblemente doble dispositivo o tipo de control
- `-DE` = posiblemente dispositivo especial
- Número (ej: `3295L`) = número de ficha del paciente

### Workflow actual sin API (usando Claude in Chrome)
1. Abrir sesión Code con el bridge de WhatsApp corriendo
2. Pedir a Claude: *"Abre DentiDesk y dime la agenda del Dr. [nombre] para hoy"*
3. Claude navega a `app.dentidesk.cl`, cambia a vista Día, filtra por doctor
4. Cruza con mensajes de WhatsApp si es necesario

### Cuando esté disponible la API de DentiDesk
Reemplazar el botón WhatsApp en `#agenda` (buscar comentario `TODO: DentiDesk` en `index.html`).

### Agendamiento online — INTEGRACIÓN REAL CABLEADA (probada en vivo)

> 🔧 **Tras la revisión de 2026-07-28:** este es justo el sistema que motivó la regla 1 —
> `scheduling.py` fue el módulo al que le faltó el helper de hora Chile y por eso la agenda
> online le escondía horas válidas al paciente todos los días. Hoy usa `admin/fechas.py`
> como todo el resto (ver reglas al inicio de este archivo). Cualquier endpoint nuevo bajo
> `/api/agenda/*` cae bajo la regla 4 (`test_seguridad.py` recorre las rutas).

Flujo completo construido y **probado en vivo contra DentiDesk** (auth + disponibilidad).
Datos reales (diccionario API 375): IdLocation **408**, IdStatus nueva cita **2120**,
profesionales Octavio 9412 / Rodrigo 8452 / Alberto 639 / Patricio 9308.

**Credenciales (NUNCA en git):**
- Local: `admin/scheduling_secrets.json` (gitignored) con email/password + `enabled:true`.
- Render (producción): variables de entorno `DENTIDESK_EMAIL`, `DENTIDESK_PASSWORD`,
  `DENTIDESK_ENABLED=true`. `load_config()` las superpone (env > secrets > config).
- El config versionado queda con `enabled:false` y credenciales vacías (seguro por defecto).
- ⚠️ La password entregada es TEMPORAL — rotar en DentiDesk y actualizar env var.

**Quirks de la API DentiDesk (importantes):**
- `getAvailableHours` responde **401** cuando el profesional NO tiene horas ese día
  (NO es error de auth). Formato OK: `{"data":{"YYYY-MM-DD":["10:00","11:30",...]}}`.
- Granularidad real **15 min** (config `slot_minutos:15`).
- **NO existe endpoint de búsqueda de paciente por RUT** → el paciente siempre ingresa
  sus datos; el RUT se valida y se envía en `createAgenda` (RutPatient).
- Solo 6 endpoints: authentication, getAgendaDay, updateAgenda, getAgendaStatus,
  createAgenda, getAvailableHours.
- Disponibilidad: server.py consulta los 15 días en paralelo (ThreadPool) + cache 90s
  (1ª carga ~4s, navegación posterior instantánea).

**createAgenda probado en vivo** ✅ (cita de prueba creada y verificada). Aprendizajes:
- `EmailPatient` es OBLIGATORIO (sin email → 401 "Faltan datos obligatorios").
- **DEDUPLICACIÓN: DentiDesk asocia la cita a la ficha existente solo si coinciden
  RUT + EMAIL.** Si el email no coincide con el de la ficha → crea paciente DUPLICADO.

**Solución anti-duplicados (implementada) — `admin/pacientes.py`:**
- Base local `patient_index.json` (gitignored, datos personales) `{RUT → nombres,
  apellidos, email, telefono}`. Sembrada con el export Excel del panel (~4.000 pacientes)
  y refrescada 2×/día barriendo `getAgendaDay` (`admin/actualizar_pacientes.py`).
- Al agendar: si el RUT está en la base, el backend usa SU email registrado → DentiDesk
  reconoce al paciente y NO duplica. Paciente nuevo (no en base) → ingresa su email.
- PRIVACIDAD: al frontend solo va enmascarado (`ma***@gm***.cl`, `*****1234`); el email
  real nunca sale del backend (evita cosechar datos probando RUTs).
- DentiDesk NO expone IdPatient ni endpoint de pacientes → este es el único camino.
- Ruta de la base configurable por env `PATIENT_INDEX_PATH` (para disco persistente).

**Campos extra sembrados desde el Excel (2026-07-21):** además de nombres/apellidos/email/
telefono, la base guarda `genero` (normalizado a `'F'`/`'M'`/`''`), `direccion`, `comuna`,
`prevision` y `convenio` — el export del panel DentiDesk ya los traía y se estaban botando al
importar. Columnas reales del Excel: `Nombre Paciente, RUT, Edad, Género, Teléfono, Correo,
Dirección, Comuna, Convenio, Previsión`. **`Edad` se omite a propósito** (envejece y quedaría
podrida en la base). Cargados del export del 18-jun-2026: 4.173 pacientes (de 4.426 filas: 82
sin RUT y 171 RUT repetidos), **4.173 con género (100%)**, 3.962 con dirección.
- `pacientes.saludo(rut_o_rec)` → `'o'` | `'a'` | **`'o/a'`** para armar "Estimad{o,a,o/a}".
  El fallback neutro es deliberado: tratar de "Estimado" a una paciente es peor que el
  genérico, así que ante la duda NUNCA se adivina — **en particular no se infiere por el
  nombre** ("María José" / "José María" rompen cualquier heurística). Para USARLO hay que
  cambiar las plantillas de Meta: hoy "Estimado/a" es texto FIJO del cuerpo aprobado, no una
  variable (opción evaluada: cuerpo `Estimad{{1}} {{2}},` — el riesgo es que Meta no acepta
  dos variables pegadas, hay que probarlo en el editor).
- ⚠️ **`construir_desde_agenda()` hace merge POR REGISTRO, no `idx.update()`.** getAgendaDay
  solo trae 4 campos, así que un update plano reemplazaba la ficha entera y borraba los campos
  de arriba. Ese barrido corre 2×/día → sin el merge, la siembra se perdía a las pocas horas.
  Si se agregan campos nuevos a la base, respetar ese patrón.
- El módulo de **seguros** usa `direccion` de esta base como FALLBACK en `/api/seguro/precarga`
  (lo que la secretaria escribió a mano en seguros siempre manda). Ahorra tipeo por paciente.

**Pendiente para ir 100% live:**
1. Setear env vars en Render: `DENTIDESK_EMAIL`, `DENTIDESK_PASSWORD`, `DENTIDESK_ENABLED=true`.
2. DECIDIR dónde vive la base de pacientes en producción (Render tiene disco efímero):
   (a) backend en el PC siempre-encendido de la clínica (persiste + co-ubicado con
   WhatsApp), o (b) Render con disco persistente + seed por upload. PENDIENTE definir.

**Arquitectura (modular, reutilizable por el futuro bot de WhatsApp):**
```
admin/scheduling_config.json  ← config editable (NO tocar código): % ocupación por
                                 doctor/franja, motivos, IDs DentiDesk, reglas, credenciales
admin/scheduling.py           ← CEREBRO sin red: reglas de negocio, simulación de
                                 ocupación (determinista), grilla horaria, .ics
admin/dentidesk.py            ← cliente API DentiDesk (auth JWT 1-uso + availability +
                                 create). Modo mock si enabled=false
admin/notify.py               ← confirmación: email SMTP + .ics, fallback WhatsApp (bridge :8080)
admin/confirmaciones.py       ← barrido de citas presenciales/teléfono (4 ciclos diarios);
                                 marcar_enviada() para no duplicar con online/F2
admin/server.py               ← rutas Flask: /api/agenda/config|disponibilidad|reservar,
                                 /api/scheduling-config, /api/asistente/confirmar-cita (F2),
                                 y el scheduler (_loop_confirmaciones + refresco pacientes)
                                 · /disponibilidad acepta min_dias (2026-07-07): el servidor
                                 escanea lotes de 6 días en paralelo hasta juntar N días CON
                                 horas (tope 30/request). Antes el frontend paginaba en serie
                                 (2-3s por página fría; el JWT de DentiDesk es de UN SOLO USO
                                 —verificado en vivo— así que cada consulta son 2 round-trips)
                                 y con doctores de pocos días la mediana real era 7.5s.
                                 · Disponibilidad v2 (2026-07-07): el caché es por (doctor,
                                 día), NO por motivo — UNA getAvailableHours con el motivo
                                 MÁS CORTO de la especialidad como sonda (DentiDesk descuenta
                                 citas+bloqueos+feriados+vacaciones; getAgendaDay NO trae
                                 bloqueos ni feriados, verificado en vivo) y las horas de cada
                                 motivo se derivan localmente por duración
                                 (dentidesk.horas_que_caben — coincide EXACTO con DentiDesk,
                                 validado). _loop_calentador refresca 15 días hábiles ×
                                 doctores cada 20 min y cada reserva refresca su día al
                                 instante (_refrescar_dia_reservado). "establecida como
                                 feriado" (401) = día sin horas, no error.
                                 · /api/agenda/reservar-estudio (2026-07-07): Estudio Integral
                                 de Ortodoncia = motivo compuesto `estudio_integral` que
                                 agenda 2 citas (estudio_registros IdReason 23935 +
                                 estudio_explicacion 18167, 30 min c/u, motivos `oculto` del
                                 menú) con ≥14 días de separación (config
                                 separacion_min_dias). SOLO pacientes ya en la base local
                                 (gate 403 → el frontend ofrece Primera Consulta). Valida
                                 ambas horas EN VIVO; si la 2ª cita falla, cancela la 1ª
                                 (rollback a id_status_cancelado). El frontend elige hora en
                                 2 etapas (agenda.estudio; la etapa 2 filtra fechas con
                                 agenda.filtroMinFecha).
js/agenda-dentidesk.js        ← modal de 4 pasos (motivo→doctor→fecha/hora→datos)
index.html                    ← botón "Agendar hora online" + markup del modal
admin/panel.html              ← sección "Agenda online" para ajustar % de ocupación

dentidesk-assistant/          ← extensión F2 (proyecto SEPARADO, a comercializar)
  manifest.json, config.js, content.js, background.js, INSTALAR.md
```

### ⚡ Rendimiento de la agenda online — por qué se congelaba (2026-10-07)

**Síntoma:** el paciente elegía motivo y veía "Ups… No pudimos cargar la disponibilidad", o
esperaba 10-30 s. Pasaba con cualquier RUT y cualquier motivo.

**Causa (medida en producción, no supuesta):** al escribir el RUT, el frontend pide
`/api/agenda/citas-futuras` (aviso "ya tienes una hora"). `citas_futuras_paciente()` recorría
~33 días hábiles con una autenticación + un `getAgendaDay` **nuevos por día** (~66 conexiones
HTTPS, sin sesión ni cache). En Render eso **congelaba el servidor entero**: con un paciente,
hasta `/api/agenda/config` tardaba 11 s (normal 0,2 s); con dos, 21 s y las consultas se
atendían en fila; una llegó a 502 a los 31 s. ⚠️ **En local NO se reproduce** (mismo código,
la trivial responde en 4 ms): es falta de CPU del plan de Render, no un candado en el código.
Por eso la defensa es **no generar esas ráfagas**, no "optimizar el código".

**Arreglo (commits `14a394e`, `c5ea946`, `de5d49b`):**
- `dentidesk._HTTP`: **sesión HTTP compartida** (reusa conexiones TCP/TLS) **sin cookies**
  (solo se reusa la conexión, no estado entre pacientes). Toda llamada nueva a DentiDesk debe
  usar `_HTTP.post`, no `requests.post`. ⚠️ `pacientes.construir_desde_agenda` y
  `confirmaciones.py` todavía usan `requests.post` suelto (pendiente migrar).
- `citas_futuras_paciente` lee la agenda **cacheada** (`_get_agenda_day(..., max_age=1800)`).
  La ventana es una sola constante, `dentidesk.CITAS_FUTURAS_DIAS = 45`.
- `_loop_calentador` carga **primero la agenda de esos 45 días** (~1 min) y después los slots
  de cada doctor. Tras un reinicio quedan ~2 min con días en frío; después, todo sale de memoria.
- La poda del cache conserva los días **futuros** 30 min (`_AGENDA_DIA_RETENCION`); los pasados,
  10 min como antes (los barridos históricos no inflan la RAM).
- `/api/agenda/citas-futuras` cachea 60 s por RUT (reintentos, doble clic).
- **Frontend:** los GET que fallan por red o 429/502/503/504 se **reintentan solos** hasta ~90 s
  con aviso "estamos tardando un poco más"; **los POST nunca** (duplicaría la cita). Las fallas de
  red muestran "Volver a intentar". `index.html` carga el JS con `?v=FECHA`: súbelo al cambiarlo.
- Marcas "ya corrió hoy" del loop de KPIs en disco (`loops_estado.json`): un reinicio de día ya
  no relanza la cosecha + la proyección clínica en horario de atención.

**Resultado medido:** un paciente, de 11 s a **0,2-0,4 s**; dos pacientes a la vez, de 21 s a
**0,2-2,4 s**; en el navegador real, las horas aparecen **1 s** después de elegir el motivo.

**🩺 Diagnóstico:** `GET /api/salud` (público, sin datos personales) da hora de arranque,
`uptime_s`, versión desplegada y las últimas consultas lentas (>3 s, solo el path). Si alguien
reporta lentitud, **mirar eso primero**: un `uptime_s` chico = el servidor se acaba de reiniciar.
En los logs de Render, las lentas salen como `lento: GET /api/... -> 200 en 8.4s`.

### 🛡️ Los topes por IP no funcionaban en producción (arreglado 2026-10-08)

Dos fallas encadenadas, y **ninguna se veía en local**:

1. **Orden de decoradores.** En 12 rutas de la agenda `@rate_limit` iba **arriba** de
   `@app.route`: Flask registraba la función sin envolver y el tope no existía.
   `test_seguridad.TestLimitesDeVelocidad` falla si vuelve a pasar.
2. ⚠️ **La IP.** El tráfico a `*.onrender.com` entra por **Cloudflare** y después por el
   balanceador de Render: `request.remote_addr` (ProxyFix `x_for=1`) es una IP de
   Cloudflare **distinta en cada request**. Con eso de llave ningún tope funcionaba (70 de
   70 a `/api/salud`, que tiene tope 60/min). `server._ip_cliente()` usa
   **`CF-Connecting-IP`** (Cloudflare la sobreescribe siempre) y cae a `remote_addr` en
   local. La usan el limitador, el tope de RUT y la IP del consentimiento firmado.
   `/api/salud` informa `topes_activos` y `ip_fuente` (sin la IP): si en Render dice
   `remote_addr`, los topes volvieron a no funcionar.

**Tope de RUT distintos:** `TOPE_RUTS_POR_HORA = 20` por IP y por hora, común a
`/api/agenda/paciente` y `/citas-futuras` (el 10/min frena la ráfaga; esto, el barrido lento).
Repetir un RUT ya visto no cuenta. Responde 429 **con `codigo: 'tope_rut'`** → el frontend no
reintenta y sigue como paciente nuevo, así que una persona real igual agenda. Con
`ADMIN_TOKEN` no hay tope. En memoria (un solo worker).

### 🧠 Reinicios por memoria (512 MB) — arreglado 2026-10-15

Render reinició el backend 6 veces entre el 25-sep y el 15-oct por pasar los 512 MB
(correo "exceeded its memory limit"). Cuatro fueron a las **03:30**: el respaldo
nocturno se cruzaba con la proyección clínica de las 03:20. El gráfico de memoria
mostraba una **escalera que nunca baja**: cada tarea pesada sube un escalón y el
asignador de Linux (glibc) se queda con lo liberado, sobre todo con ~20 hilos.

- **`admin/memoria.py`**: `configurar()` limita las arenas de malloc a 2 (va antes de
  lanzar los hilos); `memoria.tarea('nombre')` envuelve cada tarea pesada (cosecha,
  proyección, perfil, geocodificación, reactivación, respaldo) y al terminar hace
  `gc` + `malloc_trim(0)`; `_loop_memoria` lo repite cada 5 min.
- ⚠️⚠️ **La causa de fondo: `--preload`.** Render arranca gunicorn con `--preload` (su
  `GUNICORN_CMD_ARGS` por defecto; el comando del panel es `gunicorn server:app`, worker
  **sync**, no el gthread de `render.yaml`). El scheduler arrancaba al importar, o sea en el
  **proceso maestro**, que no atiende a nadie, y el worker nacía como copia (fork) con los
  candados que esos hilos tenían tomados. Resultado: un respaldo lanzado desde el panel
  quedaba colgado para siempre importando la librería de Google, el calentador entibiaba la
  agenda del proceso que no atiende pacientes y la app estaba dos veces en memoria. Ahora el
  scheduler arranca con la **primera solicitud** del proceso
  (`_arrancar_scheduler_en_este_proceso`); `/api/salud` → `scheduler_aqui` debe ser `true`.
  Como el worker sí se reinicia (gunicorn lo mata si una solicitud pasa de 30 s), **todas las
  marcas de "ya corrió hoy/esta semana" de los loops viven en disco** (`loops_estado.json`).
  `GET /api/diagnostico/hilos` (ADMIN_TOKEN) muestra en qué línea está cada hilo.
- **`/api/salud`** informa `memoria_mb`, `memoria_pico` y `memoria_subidas` (tareas o
  rutas que subieron 25+ MB de una vez, solo el path). **Ante un reinicio de la tarde,
  mirar eso primero.**
- **Respaldo**: ahora a las **04:30** (`BACKUP_HORA`), con marca en disco. El 15-oct
  falló entero porque `compras.db-wal` desapareció entre listarlo y comprimirlo: ahora un
  archivo que desaparece se salta. ⚠️ **No copiar las bases con SQLite** (`backup()` o
  `VACUUM INTO`): se probó y en Render el hilo quedó colgado abriendo `compras.db`, sin
  error. `/api/backup/estado` → `en_curso` dice en qué paso va, y `/api/backup/run`
  corre en un hilo aparte (en el request pasaba el tope de tiempo de gunicorn).

**Documentación fuera del sitio:** GitHub Pages arma `www.ortodonciarichard.cl` con Jekyll a
partir de TODO el repo, y publicaba `CLAUDE.md`, `admin/server.py`, etc. `_config.yml` (raíz)
los excluye. ⚠️ **Dejar el repo privado NO lo evita**, y sin GitHub Pro **apaga Pages** (el
sitio cayó así el 2026-10-08). Una carpeta o archivo interno nuevo en la raíz va a esa lista.
Y como Render tiene `rootDir: admin`, **un push que no toca `admin/` no reinicia el
backend** (verificado: el sitio se puede publicar de día sin cortar la agenda).

**Reglas implementadas:** anticipación mínima 12h (salvo Urgencia); 5 motivos;
simulación de ocupación mínima aparente determinista y consistente
(65-70% próximos 5 hábiles / 45-55% semana sig. / 30-40% semana posterior),
configurable por doctor desde el panel; foto del doctor desde `doctorData` (main.js).

**Pendiente para producción:**
1. Credenciales DentiDesk en `scheduling_config.json` (email, password, basic auth).
2. `professional_id` real de cada doctor y `id_reason` de cada motivo (los entrega
   la clínica con las credenciales). Hoy octavio=7 es de ejemplo, el resto en 0.
3. `enabled: true`.
4. Hosting del backend Flask accesible desde el sitio (en GitHub Pages el front es
   estático; el backend debe correr en un servidor con HTTPS, o mover la lógica a
   otra función serverless). El frontend apunta a `window.AGENDA_API_BASE` (default
   `http://localhost:5001`).
5. Verificar el endpoint real de `getAvailableHours` (formato de respuesta) — el
   parser en `dentidesk.py` ya contempla lista de strings o de objetos `{Hour}`.

---

## Confirmaciones de cita — online, automáticas (4 ciclos) y manuales (F2)

> 🔧 **Tras la revisión de 2026-07-28:** el registro `confirmaciones_enviadas.json` ahora
> vive en `jsonstore.py` y se poda a los 180 días (antes crecía para siempre). Su
> `default_si_falta=None` es justo el ejemplo de la regla 2: es lo que distingue "nunca se
> ha corrido" de "archivo vacío", y de eso depende que la primera corrida solo siembre en
> vez de mandarle correo a cientos de pacientes que ya tenían hora (ver regla 1 y 2 arriba).

Hay TRES formas en que un paciente recibe el correo de confirmación (mismo HTML +
`.ics`, generado por `notify.enviar_confirmacion()`):

1. **Online** — quien agenda por el sitio recibe la confirmación al instante dentro
   de `/api/agenda/reservar`. Esa cita se registra como enviada (`marcar_enviada`)
   para que el barrido no la duplique.
2. **Automática (barrido)** — `confirmaciones.barrer_y_confirmar()` corre en 4 ciclos
   diarios: `_HORARIOS_CONFIRMACION = ['11:00','13:30','17:00','19:45']` (hora Chile,
   en `server.py` → `_loop_confirmaciones`). Recorre `getAgendaDay`, detecta citas
   NUEVAS con email (agendadas presencial/teléfono) y les envía la confirmación.
   - **Anti-spam:** la PRIMERA corrida solo SIEMBRA (registra lo existente sin enviar).
     Si no, le llegaría correo a cientos de pacientes que ya tenían hora.
   - Solo envía a citas creadas desde el último barrido (con 1 día de margen).
   - Registro en `confirmaciones_enviadas.json` (`{IdAgenda: timestamp}`, gitignored).
3. **Manual (asistente F2)** — la secretaria fuerza el envío inmediato desde la
   extensión de navegador (ver sección siguiente). Endpoint
   `POST /api/asistente/confirmar-cita`.

### Regla clave: asimetría manual vs automático
- **F2 (manual) envía SIEMPRE, sin condiciones** — no consulta el registro antes de
  enviar. Si la secretaria lo aprieta es porque alguien lo pidió (aunque ya se haya
  enviado antes, por automático o por otro F2). Después de enviar, marca la cita.
- **El barrido automático NO reenvía** lo que ya está en el registro (`ida in idx`
  → skip). Así, lo que F2 ya mandó, los ciclos de las 11/13:30/17/19:45 lo saltan.
- En resumen: el envío manual es "el jefe" (manda sin preguntar); el automático es
  "tímido" (solo manda lo que nunca se tocó). Esto NO requiere código extra: emerge
  del diseño (F2 no chequea registro + barrido sí lo chequea).

---

## Asistente F2 — extensión de navegador (`dentidesk-assistant/`)

> 🔧 **Tras la revisión de 2026-07-28:** la extensión es JS puro y no toca `fechas.py`/
> `jsonstore.py`/`avisos.py` directamente, pero cualquier endpoint nuevo que le agregues en
> `server.py` para que el F2 lo llame cae bajo la regla 4 (llave o lista de públicas, con
> `test_seguridad.py` recorriendo las rutas) y, si manda correo, bajo la regla 6
> (`notify._email_layout`).

Producto SEPARADO del sitio (se comercializará; ver `HANDOFF` en Desktop/Borrame).
Extensión Manifest V3 para Chrome/Edge/Firefox que la secretaria invoca con **F2**
mientras tiene abierta una cita en `app.dentidesk.cl`.

**Carpeta:** `C:\Users\ESTUDIO3D\Claude Code Playground\dentidesk-assistant\`
```
manifest.json   ← MV3; content_scripts = [config.js, content.js]; host_permissions
                  incluye app.dentidesk.cl + el backend (onrender + localhost:5001)
config.js       ← valores PRECARGADOS (apiBase + adminToken). Editar aquí para dejar
                  la extensión lista en un PC nuevo sin escribir nada en el panel ⚙.
                  ⚠️ Contiene el ADMIN_TOKEN en texto plano → NO subir a repo público.
content.js      ← F2 lee el modal (#id_agenda, #email, #motivo, …), muestra panel
                  flotante en Shadow DOM, llama al backend vía background.js.
background.js   ← service worker: hace el fetch al endpoint (evita CORS del content).
INSTALAR.md     ← cómo cargar la extensión descomprimida + configurar.
```

**Cómo lee la cita:** del DOM del modal abierto (no de la API). IDs clave:
`#id_agenda`, `#id_paciente`, `#nombre`, `#apellido`, `#email`, `#diacita/#mescita/
#aniocita`, `#horac/#minutos`, `#dentista_cita`, `#motivo` (value=id, text=label).

**Flujo del botón "Enviar confirmación" (2026-07-01: ahora 2 botones, la secretaria elige canal):**
```
F2 → "📧 Enviar por email" / "💬 Enviar por WhatsApp" (content.js: confirmarCita('email'|'whatsapp'))
   → background.js → POST {apiBase}/api/asistente/confirmar-cita
        body: { id_agenda, fecha, email, canal }   header: X-Admin-Token
   → backend trae la agenda FRESCA (getAgendaDay force=True, sin caché)
   → valida estado activo + el dato que exige el canal (email para 'email', telefono para
     'whatsapp' — el telefono viene de DentiDesk (Phone), no del modal)
   → notify.enviar_confirmacion(cita, cfg, canal=canal)  →  marcar_enviada()
   → panel muestra "✅ Confirmación enviada por WhatsApp" o "por email a co***@gm***.cl"
```
`canal=None` (no se manda) = comportamiento automático de siempre (email con WhatsApp de
respaldo) — lo sigue usando el agendamiento online y el barrido de confirmaciones, no el F2.

**Consentimiento informado — colapsable (2026-07-01):** el botón "📄 Consentimiento informado"
ahora se despliega (chevron ▾) mostrando los 3 sub-botones (mail/WhatsApp/tablet) en vez de
mostrarlos siempre sueltos. Se cierra solo al mostrar una cita nueva (`toggleConsent()`,
`#consentBody`/`#consentChevron` en content.js).

**Dos quirks resueltos (importantes si se retoma):**
1. **Bootstrap `enforceFocus`** — el modal de DentiDesk roba el foco a cualquier
   elemento fuera de `#modal_cita`. Por eso el panel se cuelga DENTRO de `#modal_cita`
   (no de `<body>`); así Bootstrap lo considera "parte del modal" y deja escribir en
   los inputs (p.ej. el campo del token). Hay además un interceptor de `focusin` en
   captura como defensa adicional.
2. **Caché de agenda** — el endpoint usa `force=True` para no leer datos viejos: el
   asistente se usa justo después de editar/guardar la cita en DentiDesk.

**Config / multi-PC:** el token y la URL se guardan por navegador en
`chrome.storage.local` (panel ⚙). Para un PC nuevo, lo más simple es precargar el
token en `config.js`. Para producto multi-clínica habrá que pasar a token por
instalación (no compartido) — ver HANDOFF.

**Endpoint backend** (`server.py` → `asistente_confirmar_cita`):
`POST /api/asistente/confirmar-cita`, body `{id_agenda, fecha, email?, canal?}` (`canal`:
`'email'|'whatsapp'`, opcional), protegido por `ADMIN_TOKEN` (header `X-Admin-Token`).
Funciona también en modo mock (enabled=false).

**Pendiente (pedido por el usuario, sin implementar aún):** cuando el motivo es "primera
consulta", agregar además del envío del video (`primera_consulta` template, aún no cableado
al F2 — hoy sigue como placeholder deshabilitado "Próximamente" en `accionesContexto()`) un
botón para enviar el link del **formulario de primera consulta (Google Forms)** — falta que
el usuario pase el link real.

---

## Consentimientos informados — firma digital + respaldo Drive

> 🔧 **Tras la revisión de 2026-07-28:** el registro usa `jsonstore.py` (regla 2) y
> `consentimientos.ahora_chile()` es ahora un wrapper de `fechas.ahora_chile_aware()`
> (regla 1 — ver el detalle actualizado más abajo, en "Zona horaria"). Los correos (link
> para firmar, copia firmada) pasan por `notify._email_layout` (regla 6).

Sistema para que el paciente (o apoderado) firme el consentimiento informado de
ortodoncia digitalmente, quede respaldado y se archive en su ficha DentiDesk.

**Documento base:** versión v2 del consentimiento (Word), 7 secciones en 1ª persona.
El screening de antecedentes médicos NO va en este formulario (se levanta en la
pestaña "Anamnesis general" de DentiDesk).

**Flujo completo:**
1. La secretaria, desde el asistente **F2** (con la cita abierta en DentiDesk), aprieta
   una de 3 opciones en la sección "Consentimiento informado": 📧 Mail · 💬 WhatsApp ·
   📋 Tablet de recepción. F2 lee el `#rut` del modal y llama al backend.
2. **Celular (mail/WhatsApp):** el backend genera un token firmado (itsdangerous, 30 días)
   y envía un link. El paciente abre `consentimiento.html?token=…`, que prellena su
   nombre/RUT vía `pacientes.lookup(rut)` y firma en un canvas.
3. **Tablet:** el backend deja el `{rut,tipo,id}` en una cola de 1 ítem; la tablet
   (`consentimiento.html?modo=kiosco`) hace polling cada 4s y salta a una pantalla de
   **confirmación de identidad** ("¿Eres tú? [nombre]") antes de firmar. También permite
   búsqueda manual por RUT (walk-up).
4. Al firmar: se genera el **PDF** (reportlab, 7 secciones + firma + datos del firmante),
   se registra el estado, y se **sube automáticamente a Google Drive** (respaldo).

**Archivos:**
```
admin/consentimiento.html      ← página de firma (celular + kiosco/tablet), canvas vanilla
admin/consentimientos.py       ← tokens, registro de estado, cola tablet, generación de PDF
admin/drive_backup.py          ← subida a Google Drive (cuenta de servicio)
admin/drive_service_account.json ← credenciales cuenta servicio (GITIGNORED)
dentidesk-assistant/content.js ← botón "Consentimiento informado" en F2 (3 canales)
admin/panel.html               ← pestaña "Consentimientos" (worklist + estados)
```

**Endpoints** (`server.py`, todos body JSON):
- `POST /api/consentimiento/enviar` `{rut,tipo,canal}` — F2, protegido ADMIN_TOKEN.
- `GET  /api/consentimiento/datos?token=` — prellenado celular (sin email/tel).
- `GET  /api/consentimiento/tablet/buscar?rut=` — búsqueda kiosco (KIOSK_TOKEN).
- `GET  /api/consentimiento/tablet/cola` — polling de la tablet.
- `POST /api/consentimiento/firmar` — recibe firma, genera PDF, sube a Drive, envía copia al mail del paciente.
- `GET  /api/consentimientos?estado=` — lista para el panel (ADMIN_TOKEN).
- `POST /api/consentimiento/marcar-subido` `{id}` — marca subido a DentiDesk.
- `POST /api/consentimiento/borrar` `{id}` — borra un registro SOLO si estado='enviado'
  (nunca firmado). El backend rechaza borrar uno firmado (409); es la fuente de verdad,
  no solo el frontend.

Estados: `enviado` → `firmado` → `subido`. Registro en `consentimientos_registro.json`
(gitignored). PDFs en `consentimientos_firmados/` (gitignored). `respaldo_drive` = true/false,
`drive_file_id` (para el botón "Abrir en Drive" del panel), `pdf_sha256` (hash real del PDF).

**Zona horaria:** el servidor en Render corre en UTC. Todas las fechas del registro y el
sello del PDF usan `consentimientos.ahora_chile()`, que desde la revisión de 2026-07-28 es
un wrapper de una línea sobre `fechas.ahora_chile_aware()` (zoneinfo `America/Santiago` +
paquete `tzdata` en requirements — Windows/Render no traen tzdata del sistema; ver regla 1
al inicio de este archivo). Antes cada módulo tenía su propio bloque `ZoneInfo`; ahora vive
una sola vez en `admin/fechas.py`.

**Integridad del PDF (honesto, no cosmético):** el sello "REGISTRO DE FIRMA" en el PDF
NO es una firma electrónica avanzada (PKI) — es un registro de trazabilidad (ID, fecha/hora,
IP). La integridad real se ancla FUERA del PDF: al generarlo, el servidor calcula el SHA-256
de sus bytes reales (`consentimientos.hash_pdf()`) y lo guarda en `pdf_sha256` del registro.
Para verificar que un PDF no fue adulterado, se recalcula su hash y se compara con ese valor
guardado server-side — un PDF editado nunca podría "auto-corregir" su propio hash impreso.

**Google Drive (respaldo):** cuenta de servicio `&lt;CUENTA_SERVICIO_DRIVE&gt;`,
**Unidad compartida** (Shared Drive) ID `&lt;DRIVE_SHARED_ID&gt;`.
⚠️ Debe ser Unidad compartida, NO carpeta de "Mi unidad" — las cuentas de servicio no
tienen cuota propia (error `storageQuotaExceeded`). Scope `drive` completo (no `drive.file`).
En Render: env var `GOOGLE_SERVICE_ACCOUNT_JSON` = JSON entero (drive_backup.py lo soporta).
El panel tiene botón **"Abrir en Drive"** (usa `drive_file_id`, abre `drive.google.com/file/d/<id>/view`).

### ⚠️ Subida a DentiDesk: NO se puede automatizar (probado en vivo)

Se investigó a fondo subir el PDF a la ficha (pestaña **Informes**, plugin
jquery-uploadfile, POST a `ajax/ajaxUpload.php`). **Ninguna vía funciona sin intervención
humana en este entorno:**
- `file_upload` de la extensión Chrome → bloqueado (no hay carpeta compartible en Claude Code).
- Extensión + diálogo nativo de Windows → imposible (la extensión no ve ventanas del SO).
- computer-use + diálogo nativo → el diálogo de archivos hereda el tier "read" del
  navegador → click/typing bloqueados (confirmado en vivo).
- Inyección JS (`DataTransfer` + `jQuery.trigger('change')`) → sube a temporal
  (`imagen/temp/e_375/p_1103479/…`, `id:0`) pero falta una 2ª fase "guardar" enterrada
  en JS minificado que el filtro de seguridad impide leer.

**Flujo supervisado (el que se usa):** el panel (pestaña Consentimientos) lista los
`firmado` con botón **"Abrir en DentiDesk"** (abre `pacientes.php?rut=…`) y **"Ya lo subí"**
(marca subido). El humano hace solo el gesto bloqueado (elegir el PDF en el diálogo).
En una sesión Code, Claude puede orquestar (abrir paciente, click Subir, verificar) vía
la extensión — el humano solo elige el archivo. Si algún día DentiDesk expone API de
documentos, reemplazar este flujo por subida directa.

### Aviso a recepción: consentimientos sin firmar con cita ese día (2026-07-29, rediseñado 2026-08-04)

El Dr. Alberto notó pacientes con hora agendada que aún no habían firmado su
consentimiento. A diferencia del aviso de alineadores 9+ meses (que scrapea DentiDesk vía
el runbook de `revision-evoluciones/`), esto **no necesita scraping**: el estado "sin
firmar" ya vive en `consentimientos_registro.json` y la cita se resuelve por API.

**Correo diario a las 08:30 (hora Chile), con dos bloques:**
- **Vienen HOY sin firmar** — recepción les pasa la tablet cuando llegan.
- **Vienen MAÑANA sin firmar** — todavía se alcanza a reenviarles el link. Usa
  `scheduling.siguiente_dia_habil(hoy + 1 día)`, así el viernes avisa de los del lunes.
  Un paciente que ya salió en HOY se excluye de MAÑANA.

Piezas:
- **`consentimientos.pendientes_con_cita_en(fecha)`** — `listar(estado='enviado')` cruzado
  contra **UNA** llamada a `dentidesk._get_agenda_day(fecha)` (que ya trae las citas de
  todos los profesionales de ese día). Corta temprano sin tocar la API si no hay
  pendientes o DentiDesk está deshabilitado.
- **`notify.avisar_recepcion_consentimientos_pendientes(hoy, manana)`** — UN solo correo
  agrupado (nunca uno por paciente), patrón de `avisar_recepcion_control_dental_sin_email`.
- **`_loop_alerta_consentimientos()`** (`server.py`) — patrón VENTANA `08:30–17:00` (igual
  que `_loop_control_dental`, para sobrevivir un reinicio de Render en el minuto exacto)
  y **solo días hábiles**. Sin config propia ni toggle: son 2 llamadas al día.
- Endpoints (ADMIN_TOKEN): `GET /api/consentimiento/alerta-pendientes[?fecha=YYYY-MM-DD]`
  (solo lectura) y `POST /api/consentimiento/alerta-pendientes/run` (fuerza barrido+envío).

> ⚠️ **Por qué NO se usa `dentidesk.citas_futuras_paciente()` acá** (así era hasta el
> 2026-08-04): barre 45 días, así que un paciente con hora en tres semanas salía en el
> correo **todos los días** hasta firmar, y costaba una llamada por pendiente. El aviso se
> volvió ruido y dejó de leerse. Mirar UN día lo hace accionable y 45× más barato.

> ⚠️ **Estados de cita:** `consentimientos._ESTADOS_CITA_NO_CUENTA` excluye
> cancelada/no llega/no seguir/reagendada, pero **NO** "Atendido" — a diferencia de
> `dentidesk._ESTADOS_INACTIVOS`, que sí lo excluye porque está pensada para citas
> FUTURAS. Acá la cita es de hoy: si al paciente ya lo atendieron sin firmar, ese es
> justamente el caso que hay que avisar. Mismo razonamiento que
> `control_dental._ESTADOS_NO_OCURRIO`.

### Un consentimiento por paciente y tipo — estado `reemplazado` (2026-08-04)

Se detectó que **8 de los 12 pendientes en producción eran huérfanos**: al paciente se le
mandó el link 2-3 veces (no llegó el WhatsApp, cambió de canal), firmó UNO y los demás
quedaron en `enviado` para siempre, saliendo en el aviso diario. Caso reportado: RUT
`<RUT_PACIENTE_CONSENT>` con 3 registros, 1 firmado y 2 colgados.

Tres piezas, todas en `consentimientos.py`:

1. **`obtener_o_crear_registro(rut, tipo, canal)`** — lo que usa ahora
   `POST /api/consentimiento/enviar`. Si ya hay un `enviado` del mismo rut+tipo creado hace
   menos de `VENTANA_DEDUP_MESES` (**6**), lo **reutiliza**: mismo `consent_id`, actualiza
   `canal` y deja rastro en `reenvios[]`. El token no se guarda (se genera en cada envío),
   así que reutilizar un registro viejo igual manda un link fresco de 30 días.
   Un `firmado`/`subido`/`reemplazado` **no** bloquea: si la secretaria manda de nuevo es
   porque quiere una firma nueva (otra fase del tratamiento).
   `crear_registro()` se mantiene y **siempre** crea: lo usa el walk-up de la tablet, donde
   el registro nace y se firma en el mismo request.
2. **`marcar_firmado()` cierra los hermanos** (`_cerrar_hermanos`): los otros `enviado` del
   mismo rut+tipo **creados antes de esa firma** pasan a `estado='reemplazado'` con
   `reemplazado_por` y `reemplazado_ts`. Nunca se borran (documento legal). La condición
   "creados antes" es deliberada: uno enviado *después* de una firma es una petición nueva.
3. **`limpiar_huerfanos()`** + `POST /api/consentimiento/limpiar-huerfanos` (ADMIN_TOKEN) —
   aplica lo mismo retroactivamente a todo el historial, recorriendo las firmas de cada
   grupo en orden **cronológico** (así, con varias firmas, cada huérfano lo cierra la que
   le corresponde). Idempotente y sin red. Se corrió una vez tras desplegar.

`borrar_registro()` no necesitó cambios: su guarda `estado != 'enviado'` ya protege a los
`reemplazado`. En `panel.html` **sí** hubo que agregar la rama explícita en
`_accionesConsent()` — sin ella un `reemplazado` caía en el `return` final y ofrecía
"Abrir en DentiDesk" / "Ya lo subí" sobre un registro que nunca tuvo PDF.

**Pruebas:** `admin/test_consentimientos.py` — 33 pruebas, cero red (dedup, cierre de
hermanos, limpieza retroactiva idempotente, el cruce con la agenda del día incluyendo el
caso "Atendido", y compatibilidad con registros viejos sin las claves nuevas).

**Pendiente:** no hay pestaña propia en el panel para la lista del día (solo los endpoints);
si se quiere verla sin curl, agregar una tabla en la pestaña Consentimientos que llame a
`GET /api/consentimiento/alerta-pendientes`.

---

## Seguros Complementarios — formularios de reembolso (2026-07-09)

> 🔧 **Tras la revisión de 2026-07-28:** la persistencia pasa por `jsonstore.py` (un store
> por archivo, cacheado en `_STORES` — regla 2) y los correos (formulario, avisos a
> recepción) por `notify._email_layout` (regla 6).

Sistema para que la secretaria rellene y envíe por email el formulario de reembolso del
seguro complementario del paciente, integrado al asistente F2. Aseguradoras objetivo:
Zurich, MetLife, BUPA, Colmena, Vida Cámara, Bice Vida, Consorcio. Los PDFs fuente
(formularios + aranceles) están en `C:\Users\ESTUDIO3D\Claude Code Playground\SEGUROS
COMPLEMENTARIOS\` (FORMULARIOS/ y ARANCELES/; faltan aranceles de BUPA y Bice Vida).

**Flujo:** botón "🛡️ Seguro complementario" en F2 (`dentidesk-assistant/content.js`,
`abrirSeguro()`) → `window.open` a `/seguro?rut=…&nombre=…&motivo=…` (SIN token en la
URL) → `admin/seguros_secretaria.html` (pide la clave admin una vez, la guarda en
`localStorage['stats_token']`, mismo patrón que el panel) → precarga paciente
(`pacientes.lookup`) + última aseguradora usada + prestaciones sugeridas por motivo →
la secretaria ajusta filas/valores → vista previa PDF en iframe → enviar por email
(adjunto + Cc recepción, `notify.enviar_formulario_seguro`). WhatsApp = fase futura
(falta plantilla Meta aprobada en la WABA real).

**Módulo:** `admin/seguros.py` (molde de consentimientos.py). Datos en JSON en el disco
persistente (rutas junto a `PATIENT_INDEX_PATH`): `seguros_aseguradoras.json` (mapeo de
campos por aseguradora), `seguros_prestaciones.json` (arancel interno), `seguros_mapeo_
prestaciones.json` (prestación→[{codigo,descripcion}] por aseguradora, 1→N),
`seguros_mapeo_motivos.json` (motivo→prestaciones sugeridas), `seguros_pacientes.json`
(por RUT: última aseguradora + datos extra fecha_nacimiento/dirección),
`seguros_firmas.json` + `seguros_firmas/` (imagen firma+timbre, rut y especialidad POR
DOCTOR — no viven en otro lado), `seguros_registro.json` (historial generado→enviado),
`seguros_plantillas/` (PDFs oficiales), `seguros_generados/` (PDFs rellenados).

**Rellenado de PDF (`seguros.rellenar_pdf`, requiere `pypdf`):** cada aseguradora tiene
`mapeo_campos` {campo_lógico → spec o LISTA de specs}: `{'campo': 'NombreAcroForm'}`
(campos de formulario, pypdf `update_page_form_field_values` + NeedAppearances) o
`{'pagina','x','y','fontsize'}` (overlay reportlab fusionado con pypdf; coordenadas PDF
origen abajo-izquierda). `firma_doctor` SIEMPRE por coordenadas (imagen). CLAVE: el
merge final usa `writer.append(reader)` (no add_page) para no perder el /AcroForm.
Sin plantilla mapeada → cae a un PDF genérico propio (reportlab), el flujo nunca se
bloquea. Campos lógicos: paciente_*(nombre, rut_fmt, email, telefono, fecha_nacimiento,
direccion), fecha_emision/fecha_atencion, doctor_*(nombre, rut, especialidad),
clinica_*(nombre, telefono, email, direccion), tratamiento_indicado,
prestacion_{N}_{codigo,descripcion,fecha,valor,cantidad}, total.

**Semilla versionada** `admin/seguros_seed/` (aseguradoras_seed.json + PDFs): se copia
al disco persistente en el primer arranque (`seguros._aplicar_seed()`); después manda
lo del disco. **Las 7 aseguradoras están mapeadas (2026-07-23, commit `a2191fa`)** con el
motor de relleno unificado sobre PyMuPDF/pypdf:
- **AcroForm** (campo de formulario por nombre): **Zurich** (formulario de Chilena
  Consolidada/grupo Zurich), **MetLife**, **BUPA**.
- **Overlay por coordenadas** (PDF plano → texto/imagen posicionados): **Colmena** (tabla
  de 5 filas en pág. 2), **Bice Vida**, **Consorcio**, **Vida Cámara**.
El método para los planos fue el mismo en todos: renderizar con pymupdf local, buscar las
etiquetas con `page.search_for`, iterar coordenadas. ⚠️ Verificación **visual** confirmada
en Zurich y Colmena; las otras 5 se mapearon con el motor pero conviene una revisión visual
final con datos reales antes de usarlas en producción.
Los aranceles de ARANCELES/ aún NO se han volcado a `mapeo_prestaciones` (pendiente).

**Endpoints** (`server.py`, bloque "SEGUROS COMPLEMENTARIOS", todos ADMIN_TOKEN salvo
los marcados): `GET /seguro` (página), `/api/seguro/init|precarga|prestaciones`,
`POST /api/seguro/paciente|previsualizar|enviar`, `GET /api/seguro/pdf?token=` (SIN
header: token itsdangerous de 4h propio, porque el iframe no manda headers; secreto
`SEGUROS_SECRET` con fallback a `CONSENT_SECRET`). Admin: `/api/seguro/admin/
aseguradoras|aseguradora/plantilla|aseguradora/campos-acroform|prestaciones|
prestaciones/seed-desde-motivos|mapeo-prestaciones|mapeo-motivos|firma|historial`.
Panel: pestaña "Seguros" en panel.html (patrón remoto, mismas claves localStorage
`stats_url`/`stats_token`).

**Probar local sin producción:** lanzar `server.py` con `PATIENT_INDEX_PATH` apuntando
a una carpeta de prueba + `DENTIDESK_ENABLED=false` (el módulo no usa DentiDesk; los
datos llegan del F2 por query params). El envío real de email requiere SMTP_USER/PASS
(solo Render). Para verificar PDFs visualmente: pymupdf (`fitz`).
⚠️ **`pymupdf` SÍ es dependencia de producción** — está pineado en `requirements.txt`
(`pymupdf==1.28.0`) y `seguros.py` lo importa en la rama AcroForm de `rellenar_pdf()`,
que es la que usan **Zurich, MetLife y BUPA**. Sacarlo de requirements rompe el relleno
de esas 3 aseguradoras en Render. (Esta doc decía lo contrario hasta 2026-07-25.)

**Envío 1-clic desde la boleta (2026-07-10):** flujo principal de producción. La
secretaria emite la boleta DTE en DentiDesk → F2 → sección colapsable "🛡️ Seguro
complementario" → botón **"📤 Enviar formulario de <aseguradora>"** (nombre = última
aseguradora del paciente; deshabilitado si no tiene → usar "🔁 Elegir/cambiar
aseguradora…", que abre la página web). Al apretarlo: (1) `content.js
buscarBoletaDelDia()` lee las boletas del mes con la SESIÓN del navegador — `POST
/ajax/ajaxConfigIntegracionSii.php` body `accion=sii_consultar_dtes_emitidos&mes=<M>`,
respuesta `resultado.dte_emitidos` (claves MAYÚSCULAS: DESCRIPCION, MONTO, SII_FOLIO,
RUT, FECHA_EMISION, TIPO_DOCUMENTO, ID), paginado 15/página pero la recién emitida
siempre viene en la 1 — filtra por RUT + fecha, excluye "Nota", toma ID más alto;
(2) `POST /api/seguro/preparar-desde-boleta` interpreta la glosa (`seguros.
interpretar_glosa`: alias `glosas_boleta` por prestación, sin tildes/case) y reparte
valores (`filas_desde_boleta`: cada prestación su arancel interno; la que tenga
`absorbe_saldo` — el control/mensualidad — vale total_boleta − resto, modelo de cobro
del usuario); (3) el F2 muestra mini-confirmación (filas+total+email) y al confirmar
(4) `POST /api/seguro/enviar-desde-boleta` genera el PDF oficial y lo emailea (acepta
`doctor` como TEXTO del modal, lo resuelve contra professional_name). Los errores
guían: sin aseguradora (409), glosa sin match (422 → configurar alias en el panel o
usar la página). Los alias y absorbe_saldo se administran en la pestaña Seguros del
panel (card Prestaciones). background.js ganó el mensaje genérico `SEGURO_API`.
**Convención de glosa:** emitir las boletas DESGLOSADAS (ej. "CONTROL MENSUAL SEPT +
RECEMENTACION BRACKET") para que el sistema detecte cada acción — decisión del usuario
2026-07-10.

**Formulario de una atención PASADA — "🧾 Elegir boleta anterior…" (2026-11-11):**
el flujo 1-clic trabaja sobre la boleta del DÍA, pero los formularios atrasados son
normales (un apoderado pidió los de la instalación de septiembre más los controles de
octubre y noviembre). El botón nuevo en la sección Seguro lista las boletas del paciente
de los últimos 6 meses (`_boletasDelPaciente` en content.js: el filtro de DentiDesk es
POR MES — `datos[filtro_fecha]` = primer día — así que pide mes por mes, y dentro de cada
mes las páginas 2..N de a 4 en paralelo, porque hay que hojear los DTE de TODA la clínica:
el listado NO filtra por RUT). Al elegir una, **los dos caminos** usan esa boleta
(`boletaDelSeguro()`): el botón de envío y la precarga de "🔁 Elegir/cambiar
aseguradora…". El backend no cambió — `preparar-/enviar-desde-boleta` ya aceptaban
cualquier `fecha` y `armar_valores` la normaliza (`_fecha_ddmmyyyy`) — así que el
formulario queda fechado con la ATENCIÓN, no con hoy. ⚠️ El `doctor` sigue saliendo del
modal de la cita abierta: si la atención pasada fue de otro profesional, emitirlo desde
la página `/seguro`, que deja elegirlo.

**Auto-envío (vigilante de boletas, 2026-07-10):** sin que nadie toque el F2. El
content.js corre un `setInterval` de 60s (ventana 08:50–20:00, `tickVigilante`) que lee
los DTE del mes con la sesión del navegador y, por cada boleta NUEVA de hoy (folio no
visto, no nota de crédito), llama `POST /api/seguro/auto-desde-boleta`. Ese endpoint
resuelve TODO server-side desde el RUT (email/nombre de `pacientes.lookup`, doctor del
`doctor_default` de `seguros.get_auto_config`): si es LIMPIO (aseguradora asignada +
glosa reconocida + email válido) genera el PDF y lo envía; si no, `notify.
avisar_recepcion_seguro_no_enviado` manda un correo a la clínica (SMTP_USER) y la boleta
queda para el botón manual del F2. Doble anti-duplicado: folios vistos en
`chrome.storage.local['ddAutoFolios']` (extensión) + `seguros.folio_ya_enviado(folio)`
(backend, por registro con estado enviado). Toggle en el panel ⚙ del F2
(`ddAutoSeguro`, OFF por defecto). Config del auto (activo + doctor_default) también por
`GET/POST /api/seguro/auto-config`. **Requisito operativo:** un navegador con DentiDesk
abierto y sesión iniciada (idealmente el usuario dedicado de recepción); si el PC está
apagado no vigila (pero tampoco se emiten boletas). **Login server-side NO es viable:**
la página de login de DentiDesk tiene reCAPTCHA (verificado 2026-07-10) — por eso la
vigilancia vive en la extensión con sesión ya iniciada, no en Render. **Costo: nulo** —
el sondeo pega a DentiDesk (app ya pagada, misma llamada AJAX de la página), Render solo
se activa ante boleta nueva, interpretación determinista sin API de IA. El registro
distingue `origen` = manual | boleta | auto.

**Pendientes:** revisión visual final de MetLife/BUPA/Vida Cámara/Bice Vida/Consorcio con
datos reales (ya mapeadas con el motor, falta confirmar posiciones a ojo); poblar
`mapeo_prestaciones` desde los aranceles (análisis listo en `SEGUROS COMPLEMENTARIOS\
ANALISIS - Desglose control mensual (...).md`); configurar alias de glosa +
absorbe_saldo de las prestaciones reales en el panel; subir firmas reales de los
doctores (imagen + RUT + especialidad, vía pestaña Seguros del panel); plantilla
WhatsApp `seguro_complementario` en la WABA REAL &lt;WABA_ID_REAL&gt;; probar envío de
email real en producción con el paciente de prueba (Alberto, RUT &lt;RUT_PACIENTE_PRUEBA&gt;);
verificar cómo viene DESCRIPCION cuando la boleta tiene varias líneas de detalle.

---

## Fechas de nacimiento y cumpleaños (2026-07-24)

> 🔧 **Tras la revisión de 2026-07-28:** `pacientes.py` y `cumpleanos.py` guardan con
> `jsonstore.py` (regla 2) y calculan la hora con `admin/fechas.py` (regla 1) — ya no hay
> un bloque `ZoneInfo` propio en ninguno de los dos.

La base de pacientes no tenía fecha de nacimiento (`Edad` del Excel se descarta a propósito
porque envejece mal). Ahora sí, desde el export **"Listado de Cumpleaños"** del panel DentiDesk.

### ⚠️ El archivo NO es Excel
Pese a la extensión `.xls`, es una **tabla HTML** (empieza con `<table id="tabla_pacientes">`).
`openpyxl` falla; se parsea con **beautifulsoup4** (ya estaba en requirements). Estructura de
cada fila: `<td><a href="ficha.php?id_paciente=N">Nombre</a></td>` · RUT · teléfono · correo ·
**`<th>dd/mm/yyyy</th>`** (la fecha va en `th`, no en `td`) · edad. Las celdas se identifican
**por patrón** (RUT, fecha, link de ficha), no por posición, para que un reordenamiento de
columnas no rompa la importación.

**`pacientes.importar_cumpleanos(path)`** agrega dos campos: `fecha_nacimiento` (ISO) e
**`id_paciente`** (el ID interno de DentiDesk que viene en el link — el mismo que el runbook de
evoluciones resolvía scrapeando ficha por ficha; ahora sale gratis). Es **idempotente**: se
puede re-correr cada vez que la clínica re-exporte el listado.

Carga del 24-07-2026 sobre la base sembrada del Excel de junio: **2.010 pacientes actualizados
+ 104 nuevos**, cobertura **49,4%** (2.114 de 4.276). Reporta aparte `duplicados_archivo`
(**79 RUT repetidos** = fichas duplicadas en DentiDesk, gana la última fila) y `sospechosas`
(≥100 años). Se descartan fechas futuras o de más de 110 años (error de tipeo).

⚠️ Los campos nuevos sobreviven el barrido de agenda 2×/día gracias al **merge POR REGISTRO**
de `construir_desde_agenda()` — verificado con test.

### Seguros: la fecha se rellena sola
`seguros.completar_datos_extra(rut, extra)` rellena los huecos de `datos_extra` desde la base
local (**fecha_nacimiento** y **dirección**). Se llama **dentro de `armar_valores()`**, así
cubre TODOS los caminos que generan PDF (previsualizar, enviar, desde-boleta y auto-desde-boleta,
que no pasan por `/precarga`). **Lo que la secretaria escribió a mano SIEMPRE manda.**
`paciente_fecha_nacimiento` ahora se normaliza con `_fecha_ddmmyyyy` (la base guarda ISO y los
formularios chilenos piden DD-MM-YYYY; deja igual lo que no parsea).

### Cumpleaños en el reporte diario
Módulo **`admin/cumpleanos.py`**. Endpoints (ADMIN_TOKEN): `GET /api/cumpleanos/proximos?fecha=`
(default mañana) → `{equipo:[{nombre,edad}], pacientes:[{rut,nombre,edad,id_paciente,telefono}]}`
con los años que **cumple ese día**; `GET /api/cumpleanos/equipo`;
`POST /api/cumpleanos/equipo/importar` `{texto}`; `POST /api/pacientes/importar-cumpleanos`
(multipart, el .xls).

**A diferencia del resto del proyecto, acá NO se salta el fin de semana**: un cumpleaños cae el
día que cae y el reporte del viernes debe avisar el del sábado. El **29 de febrero se saluda el
28** en años no bisiestos. La edad se calcula contra la **fecha objetivo**, no contra hoy (si no,
un cumple del 1-ene visto desde el 31-dic daría un año menos).

Consumido por `revision-evoluciones/INSTRUCCIONES.md` (**Paso 4.8** + su sección en el Paso 5).
En el intento de respaldo de las 10:00 se piden **hoy y mañana**, porque los de hoy nunca se
alcanzaron a avisar. El sistema **no saluda a nadie**: es informativo.

### 🔒 Privacidad — el repo es PÚBLICO
`github.com/delreal90/ortodonciarichard` es **público** (sirve el sitio por GitHub Pages).
`cumpleaños doctores.txt` (fechas de nacimiento de 30 personas del equipo) estaba **sin trackear
y sin ignorar** → un `git add .` lo habría publicado. Se agregó a `.gitignore` junto con
`Listado de Cumpleaños*` y `admin/cumpleanos_equipo.json`. Los `.xls`/`.xlsx` ya estaban cubiertos.
**Por eso la lista del equipo NO se versiona**: vive en el disco persistente y se carga por el
endpoint de importación.

**Pruebas:** `admin/test_cumpleanos.py` — 17 tests, cero red (importador, saneo, no-pisar campos,
idempotencia, barrido que no borra, edad, 29-feb, fin de año, equipo, fallback de seguros).

**Pendiente:** falta la fecha de **Felipe Pozo** (viene "PENDIENTE" en el .txt); correr la
importación en producción (subir el .xls por el endpoint y cargar la tabla del equipo).

---

## Ficha de Primera Consulta (Google Form → base de pacientes) (2026-07-28)

Un Google Form que el paciente (o su apoderado) llena ANTES de la primera consulta; sus
respuestas caen en un Google Sheet ("Ficha UNICA Primera Consulta (respuestas)"). El módulo
**`admin/fichas.py`** lo lee con la **misma cuenta de servicio de Google que `drive_backup.py`**
(en privado — el Sheet se comparte solo con esa cuenta, no se publica) y suma a la base local
de pacientes los datos de **contacto/demográficos** que falten.

> 🔧 **Tras la revisión de 2026-07-28** este módulo nace ya con las reglas nuevas: persistencia
> vía `jsonstore.py`, hora vía `fechas.py`, endpoints con `_check_admin_token`, y usa
> `pacientes.merge_fichas()` (la base la escribe SOLO `pacientes.py`).

**Regla de oro (misma que cumpleaños):** `pacientes.merge_fichas()` **rellena solo lo que
falta y NUNCA pisa**. En especial el **correo**: en ~2/3 de las respuestas el paciente es
**menor** y el correo del formulario es el del **apoderado**; pisar el correo que DentiDesk
tiene rompería su dedup RUT+EMAIL (crearía fichas duplicadas). La parte **clínica** del
formulario (antecedentes médicos) NO entra a la base — es de DentiDesk.

**Las dos ramas del formulario:** el form pregunta distinto para adulto vs menor, así que el
mismo dato viene en columnas distintas (nombre: "Nombres"+"Apellidos" vs "Nombre y Apellidos
del paciente"; y hay DOS columnas "Fecha de Nacimiento"). `fichas.py` mapea cada campo a una
LISTA de columnas y toma la primera con dato, identificando por el **título** de la columna
(no la posición): si el form se reordena no se rompe; si un título cambia, ese campo queda
vacío y se loguea, nunca revienta. Dedup: si un RUT respondió dos veces, gana la última fila
(Forms agrega en orden cronológico).

**Cómo se lee (setup hecho el 2026-07-28):** (1) **Sheets API habilitada** en el proyecto
`intrepid-charge-501115-n0`; (2) el Sheet **compartido como Lector** con la cuenta de servicio
`<CUENTA_SERVICIO_DRIVE>`. El id del Sheet va en la env var **`FICHA_SHEET_ID`** (apunta a
datos de pacientes → NUNCA en el repo; está en `DATOS-PRIVADOS.md`). Sin esa var, el módulo
queda apagado (`fichas.habilitado()` = False).

**Sincronización:** automática cada 12 h, enganchada en `_loop_refresco_pacientes` (mismo
ritmo que el refresco de pacientes desde DentiDesk). Manual desde el panel (pestaña
Estadísticas, tarjeta "📋 Ficha de primera consulta"). Endpoints (ADMIN_TOKEN):
`POST /api/fichas/sync`, `GET /api/fichas/estado`.

**Verificado 2026-07-28** contra el Sheet real: 634 respuestas → 625 fichas (dedup), 610 RUT
válidos (15 basura descartados), merge idempotente, y el correo existente NO se pisa.
Pruebas en `test_fichas.py` (10, sin red). `FICHA_SHEET_ID` **ya está seteada en
Render** (confirmado por el usuario el 2026-10-02): la sincronización corre en producción.

**Posible mejora futura:** ~132 respuestas traen "¿Tiene Seguro Complementario? ¿Cuál?" — se
podría alimentar la precarga de aseguradora del módulo de seguros, pero es texto libre
(matching difuso), se dejó fuera de esta versión.

---

## Recordatorio de control — recaptación desde F2 (2026-07-21)

> 🔧 **Tras la revisión de 2026-07-28:** comparte `admin/avisos.py` con Control Dental y NPS
> (`rut_key`, `ListaNoMolestar` — regla 3): `no_molestar` va SIEMPRE primero y nunca es
> forzable, a diferencia de `ya_tiene_hora`/`enviado_reciente` que sí. Registro y config en
> `jsonstore.py` (regla 2).

Aviso por WhatsApp a pacientes que dejaron de venir, para que agenden su próximo control.
Lo dispara **a mano la asistente dental**, no un scheduler: abre en DentiDesk la cita de la
**última atención** del paciente, aprieta **F2**, y el panel muestra
**"🔔 Recordatorio de control {doctor}"** (etiqueta dinámica: en el PC de la asistente del
Dr. Vial se lee "Recordatorio de control Dr. Vial"). El criterio de a quién le corresponde
control sigue siendo humano.

**Reemplazó a un flujo manual de 3 pasos** (la asistente armaba un Google Sheet
`PACIENTES POR LLAMAR PV` → se lo pasaba a la secretaria → esta mandaba los WhatsApp uno a
uno). Se evaluó automatizar la lectura de ese Sheet con la cuenta de servicio de Drive y
**se descartó a propósito**: el modal de la cita abierta ya trae los tres datos que el
mensaje necesita (nombre, doctor, fecha del último control), así que la planilla sobra y con
ella desaparecen el copiado manual y los celulares mal tipeados. **No revivir el Sheet.**

**Datos:** todos salen de la cita abierta. `content.js leerCita()` ya devuelve
`idAgenda/fecha/doctor/nombre/rut` — no hubo que leer nada nuevo del DOM. El **teléfono** NO
está en el modal: el backend lo saca FRESCO de `getAgendaDay(fecha, force=True)` ubicando la
cita por `IdAgenda` (mismo truco que `asistente_confirmar_cita`).

**Las 3 guardas (`recaptacion.evaluar`)** — son el valor real del sistema, en este orden:
1. `no_molestar` — RUT marcado a mano desde el F2 (botón "🚫 No volver a recordar", reemplaza
   la nota suelta "NO INSISTIR AL PACIENTE" que vivía en la planilla). **Nunca se salta.**
2. `ya_tiene_hora` — `dentidesk.citas_futuras_paciente(rut)` devuelve cita activa futura.
   Detalle en texto legible ("ya tiene hora agendada el sábado 8 de agosto…"). Forzable.
3. `enviado_reciente` — dentro de `dias_minimos_reenvio` (default **90**, editable en el panel).
   Forzable.
Las forzables devuelven **409** con `motivo`/`detalle`/`puede_forzar`; el F2 lo muestra como
advertencia (no error rojo) con un botón **"Enviar igual"** que reintenta con `forzar:true`.

**A QUIÉN se le manda (importante para el texto):** pacientes **del Dr. Vial**, que es
**rehabilitador oral e implantólogo**, NO ortodoncista. Son pacientes de operatoria,
rehabilitación e implantes que ya terminaron su tratamiento y a los que les corresponde el
control periódico. Por eso el mensaje habla de "control de seguimiento" y de que las
alteraciones no dan molestias al comienzo (es la objeción real: el paciente se siente bien).
⚠️ **Si algún día se usa con los tres ortodoncistas, el texto NO sirve** — a esos pacientes
les corresponde control de RETENCIÓN (retenedores que se sueltan, dientes que se mueven), que
es otro mensaje y por lo tanto **otra plantilla en Meta** + un selector en el F2. El código ya
soporta cualquier doctor (la etiqueta del botón se arma sola con `cita.doctor`); lo que está
casado con Vial es el texto de la plantilla.

**Largo del cuerpo — el "Leer más" (medido en vivo 2026-07-21):** WhatsApp colapsa el cuerpo
pasado cierto largo que Meta no publica. **Calibrar SIEMPRE contra otra PLANTILLA, nunca con
texto libre:** se probó primero con `/api/whatsapp/test-texto-libre` y dio 380 caracteres sin
truncarse, pero ese número **NO aplica** — un mensaje suelto no lleva pie de página, ni
botones, ni la tarjeta de vista previa que agrega el botón URL, y todo eso ocupa burbuja y
adelanta el corte. Confiar en ese 380 costó dos ediciones de plantilla (cada edición manda la
plantilla de vuelta a revisión de Meta).

Números reales, en CRUDO (con los `{{n}}` sin reemplazar, que es como los mide
`/api/whatsapp/plantillas`; los valores reales suman ~35 más):
- **180 crudo se ve completo** — `recordatorio_semana`, 3 botones, comprobado enviándolo.
- **275 crudo se trunca** — primera versión de este recordatorio.
- El resto de las plantillas del proyecto va de 139 a 208 crudos.

**Regla práctica: no pasar de ~180 crudo** en plantillas con botones. Para dudas futuras, el
método barato es mandarse una plantilla YA aprobada de largo conocido desde la card de prueba
del panel y ver si se trunca — no gasta ediciones.

**Texto (169 crudo / 204 enviado):**
```
Estimado/a {{1}},

Le corresponde su control de seguimiento con el {{2}}. Su última atención fue el {{3}}.

Estos controles detectan a tiempo lo que aún no da molestias.
```
Criterios de redacción, por si hay que reescribirlo: la fecha de la última atención va en
frase aparte porque es lo que prueba que hay una ficha real detrás y no un envío masivo;
"lo que aún no da molestias" contesta la objeción real del paciente (se siente bien, por eso
no viene) en vez de la recomendación genérica de salud que nadie acciona; y NO se pone una
línea tipo "puede agendar con los botones de abajo" — los botones están ahí y dicen
"Agendar Online" / "Agendar por WhatsApp", esa línea era la que sobraba al recortar. Se
descartaron versiones más largas y cálidas solo por el límite del "Leer más" (ver arriba).

**Plantilla Meta `recordatorio_control_dr_vial`** (es_CL, categoría **Utility** solicitada,
**Meta la reclasificó a MARKETING** — sin cambio de código, pero implica tope de frecuencia
por usuario (Meta puede NO entregar el mensaje aunque la API responda "aceptado") y más peso
en la calidad del número si la gente bloquea → mandar en tandas chicas), `{{1}}`=nombre
`{{2}}`=doctor `{{3}}`=fecha legible larga ("martes 1 de abril del 2025"). **Meta SÍ acepta
los 3 botones de tipos MEZCLADOS** (verificado 2026-07-21). Orden real con que quedó creada:
**0 = "Agendar Online"** (URL → `ortodonciarichard.cl/#agendar`), **1 = "Llamar por teléfono"**
(+56 2 2217 3499), **2 = "Agendar por WhatsApp"** (quick-reply). Solo el quick-reply acepta
payload (`control:{id_agenda}:{fecha}`) → por eso `_enviar_plantilla()` ganó el parámetro
`boton_indices` (índices CONCRETOS, en vez de asumir que `0..num_botones-1` son todos
quick-reply) y `wa_cloud.IDX_BOTON_AGENDAR_WA = 2` marca su posición. ⚠️ **Si algún día se
reordenan los botones al editar la plantilla, hay que ajustar ese índice** — si no, el
payload se le pone al botón equivocado y el webhook no sabe de qué paciente vino el toque.
Mientras Meta no la apruebe, `notify.enviar_recordatorio_control()` cae a
`conversacion_general` (mismo fallback que usó `consentimiento_informado`).

**Webhook:** `ACCION_AGENDAR_WA = 'Agendar por WhatsApp'` → `webhook_wa._agendar_por_whatsapp()`
responde texto libre (link de agenda + ofrecer coordinar por ahí mismo), marca `respondio`
en el registro y **avisa a recepción por email** (`notify.avisar_recepcion_interes_control`)
— ese aviso es lo que hace que alguien conteste. **No toca DentiDesk** (no hay cita que
actualizar). Los botones URL y de teléfono NO generan evento de webhook.

**Recordatorios PROGRAMADOS (2026-07-21):** además del envío inmediato, la asistente puede
elegir una fecha futura y el sistema envía ese día a las **10:00 hora Chile**
(`hora_envio_programados` en la config). Viven en la clave `programados` del mismo
`recaptacion_registro.json`; estados `pendiente` → `enviado` | `anulado` | `omitido`.
- **La garantía central es que se re-evalúa al momento de enviar, no al programar.**
  `_procesar_programados_vencidos()` en server.py relee la cita de origen en DentiDesk (para
  el teléfono FRESCO — por eso se guarda `fecha_cita`, DentiDesk no sabe buscar cita por id) y
  vuelve a correr `recaptacion.evaluar(rut)`. Si en el intertanto el paciente agendó solo, el
  recordatorio NO sale y queda `omitido`. En `motivo_omision` se guarda el **`detalle`** (texto
  legible con la fecha de la hora que sacó), NO el `motivo` (slug interno) — el panel lo
  muestra tal cual.
- **Un solo `pendiente` por paciente:** reprogramar marca el anterior `anulado` (no lo borra).
- Un envío que falla por red NO cambia de estado: queda `pendiente` y se reintenta.
- `_loop_recaptacion_programados()` dispara en una **VENTANA** (`hora_envio_programados` ≤
  ahora < `_LIMITE_PROGRAMADOS` 17:00), no en el minuto exacto como `_loop_recordatorios`: con
  igualdad exacta bastaba que Render reiniciara a las 10:01 para que ese día no saliera nada y
  nadie se enterara. La cota de las 17:00 evita el extremo opuesto: un recordatorio que sale
  al final de la tarde ya no alcanza a ser contestado el mismo día, y el paciente que toca
  "Agendar por WhatsApp" abre una ventana de 24h que conviene que empiece con recepción
  disponible. Si se pierde la ventana completa no se pierde el envío:
  `pendientes_vencidos()` usa `<=`, así que sale al día siguiente.
- Endpoints: `POST /api/asistente/recordatorio-control/programar` `{id_agenda, fecha,
  fecha_programada, forzar?}` (mismas guardas y mismo 409 que el envío inmediato),
  `GET /api/recaptacion/programados`, `POST /api/recaptacion/programados/anular` `{id}`.

**F2 — jerarquía del panel:** dentro de "Confirmación", bajo "Enviar por WhatsApp", un
desplegable **"🔔 Recordatorio de Control"** (patrón de `toggleConsent`) con: enviar ahora con
el doctor de la cita, "🚫 No volver a recordar", y "📅 Programar recordatorio" (que despliega
un `<input type="date">` con `min` = hoy). ⚠️ Es el primer control nativo de fecha dentro del
Shadow DOM colgado de `#modal_cita`: si el calendario del navegador parpadea o se cierra solo,
sospechar del `enforceFocus` de Bootstrap (ver el quirk documentado en la sección del F2).

**Archivos:** `admin/recaptacion.py` (config + registro + guardas, molde `recordatorios_wa.py`;
`recaptacion_config.json` / `recaptacion_registro.json` en el disco persistente vía
`PATIENT_INDEX_PATH`), y cambios en `wa_cloud.py`, `notify.py`, `webhook_wa.py`, `server.py`,
`admin/panel.html` (card "Recordatorios de control" en la pestaña WhatsApp: días mínimos,
historial con marca de quién respondió, lista de no molestar) y `dentidesk-assistant/`
(`content.js` + handler genérico `ASISTENTE_API` en `background.js`, que a diferencia de
`SEGURO_API` devuelve también el `status` HTTP porque el 409 es un caso de negocio).

**Endpoints:** `POST /api/asistente/recordatorio-control` `{id_agenda, fecha, forzar?}` (F2),
`GET/POST /api/recaptacion/config`, `GET /api/recaptacion/historial` (devuelve `envios` +
`no_molestar` juntos, una sola llamada para la card), `POST /api/recaptacion/no-molestar`
`{rut, quitar?}`. Todos con `ADMIN_TOKEN`.

**Verificado en vivo (2026-07-21):** plantilla creada y APROBADA en la WABA real; Meta SÍ
acepta la mezcla quick-reply + CTA; envío a Alberto OK; toque de "Agendar por WhatsApp" →
respuesta al paciente + correo a recepción, ambos confirmados. Falta solo reeditar el cuerpo
con el texto definitivo de arriba (la primera versión salía con "Leer más" por larga).

**Herramientas de diagnóstico que quedaron en el panel** (pestaña WhatsApp, card "🧪 Envío de
prueba"): envío de una plantilla suelta a un teléfono (`/api/whatsapp/test`, ahora incluye
`recordatorio_control_dr_vial`), listado de todas las plantillas con estado/categoría/largo
del cuerpo (`/api/whatsapp/plantillas`), y la sonda del "Leer más". Antes el endpoint de
prueba solo se podía llamar por API teniendo el ADMIN_TOKEN a mano.

**Pendientes:** cargar la extensión actualizada en el PC de la asistente dental (los cambios
de `content.js`/`background.js` NO viajan por Render — hay que copiar la carpeta y recargar
la extensión, con el ADMIN_TOKEN en `config.js`); definir con la clínica el ritmo de envío
(tandas chicas, con alguien disponible para contestar los que respondan).

---

## Recordatorio de Control Dental — email cada 6 meses al paciente con aparatos (2026-07-22)

> 🔧 **Tras la revisión de 2026-07-28:** mismo `admin/avisos.py` compartido que Recaptación
> y NPS (regla 3) — `no_molestar` siempre primero y nunca forzable, con opt-out
> independiente de los otros dos sistemas. Registro y config en `jsonstore.py` (regla 2).

Al paciente con aparatos fijos o alineadores le sube mucho el riesgo de caries y
descalcificación, y la mala higiene alarga el tratamiento y empeora el resultado. Este
sistema le manda **un email cada 6 meses** recomendándole ir a su **dentista general**
(limpieza y revisión de caries) mientras dure el tratamiento de ortodoncia.

A diferencia del **Recordatorio de control** de la sección anterior (que lo dispara la
asistente a mano y va por WhatsApp), acá la inscripción es **automática por barrido de la
agenda** y el canal es **email** — no necesita plantilla de Meta, no tiene tope de
frecuencia ni riesgo de calidad del número.

**Módulo:** `admin/control_dental.py` (molde `recaptacion.py`). Config y registro en el
disco persistente vía `PATIENT_INDEX_PATH` (`control_dental_config.json` /
`control_dental_registro.json`, env vars propias `CONTROL_DENTAL_*_PATH`).

### La idea central: una sola pasada por la agenda resuelve todo
`control_dental.barrer()` recorre `getAgendaDay` de **−7 a +45 días hábiles** (~38
llamadas) y de esa única pasada sale TODO, para toda la cartera: instalaciones (inscribe),
retiros (da de baja), `ultima_cita` de cada inscrito y `tiene_cita_futura`. La alternativa
ingenua —llamar `dentidesk.citas_futuras_paciente(rut)` al momento de enviar— cuesta ~12 s
**por paciente**. Los −7 días (en vez de solo ayer) hacen el barrido idempotente y
auto-reparable si Render se reinicia; la dedup es por `IdAgenda` en `registro['vistos']`
(podado a 90 días).

### ⚠️ Los dos bugs que costó encontrar (no repetirlos)
1. **`dentidesk._ESTADOS_INACTIVOS` NO sirve para el barrido de días pasados.** Esa tupla
   incluye `'atendid'` porque está escrita para citas FUTURAS (una cita ya atendida no es
   una "hora próxima"). Pero en el pasado **"Atendido" es justo la prueba de que la
   instalación ocurrió** — la clínica marca las citas como atendidas después de la visita,
   así que filtrarlas dejaba al sistema sin ver casi ninguna instalación real. Por eso
   existe `control_dental._ESTADOS_NO_OCURRIO` (sin `'atendid'`), que es la que se usa para
   los días pasados; los días futuros sí usan la de `dentidesk`.
2. **`tiene_cita_futura` se RECALCULA en cada `barrer()`, no se acumula.** El procesador de
   citas solo sabe ponerlo en `True`; sin el reset explícito al inicio del barrido el flag
   quedaba pegado en `True` para siempre en cuanto el paciente agendaba una hora una sola
   vez — y como la guarda `pausado_inactivo` corta apenas ese flag es `True`, el paciente
   que después dejaba de venir recibía correos para siempre. El reset va **solo en
   `barrer()`** y NO en `backfill()`, que barre únicamente hacia atrás y no tiene con qué
   volver a poblarlo.

### Las 4 guardas de `evaluar(rut)` (mismo contrato que `recaptacion.evaluar`)
1. `no_molestar` — nunca se salta. 2. `estado != 'activo'`. 3. **señal de vida**: sin cita
en los últimos `meses_sin_actividad_pausa` (9) y sin hora futura → `pausado_inactivo`; es
la que atrapa al paciente que dejó de venir sin pasar nunca por una cita de retiro.
4. email inválido → `sin_email` (se acumula y sale **un solo** aviso agrupado a recepción,
nunca uno por paciente).

### Clasificación de motivos
Por **nombre** (`Reason`), que es lo único que devuelve `getAgendaDay` — nunca trae el
`IdReason` numérico. Constantes en el .py (versionadas, con el IdReason como comentario),
más un override `cfg['motivos_extra']` que el panel puede poblar **sin deploy**. Los
`Reason` que no calzan con nada se acumulan en `motivos_desconocidos` y el panel los lista
para clasificarlos (así se resuelven con datos reales los ambiguos del diccionario:
*Aligner/Essix*, *Placa*, *Disyuntor*, *Cementar Bracket*, *Reinicio*).
- **INICIO** — Montaje Total/Parcial/Lingual, Instalar 2x4/Herbst/Forsus/Hyrax/Distal Jet/
  Carriere/Péndulo, Cementar Marpe, Instalar Digitrack/Invisalign/Clear Correct. Los
  **refinamientos** (25091/25092/27672) NO inscriben: son ajuste a mitad de tratamiento.
- **FIN_DEFINITIVO** — Retiro Total, retiros de alineadores, Retenedor Fijo, Control
  Contención, Retiro Retenedores fijos, Retiro por Alergia.
- **FIN_FASE** (baja **reactivable**) — Retiro Parcial, Retiro 2x4/Disyuntor/Forsus/
  Péndulo/Máscara de Laire/Barra Palatina. Clínicamente estos pacientes **suelen seguir en
  tratamiento**, por eso el panel los muestra en una lista aparte ("Bajas por retiro de
  fase — revisar") con botón de reactivar. Decisión explícita del usuario 2026-07-22.
- **NUNCA cuentan como fin** — Retiro Aptos. para Resonancia Magnética (es temporal),
  Retiro Microtornillo, Retiro Topes.
- Se excluye **Control / Evaluación PV (24798)**: es del Dr. Vial (rehabilitación).

### Precedencia: el barrido propone, la asistente manda
Todo lo que la asistente toca desde el F2 marca `bloqueo_manual=True`. Con ese flag el
barrido **no** puede reactivar ni desactivar al paciente — **salvo** una baja
`fin_definitivo`, que siempre gana (es la realidad: el tratamiento de verdad terminó). Una
baja `fin_fase` jamás se re-aplica sobre una reactivación manual.

### Anti-oleada (la lección de `confirmaciones.py`)
El backfill de 6 meses inscribe gente cuya instalación fue hace 5-6 meses, así que su
`proximo_envio` cae en el pasado y saldrían decenas de correos de golpe. Por eso: el
backfill nunca fija un `proximo_envio` anterior a **hoy + 2 días** (y los reparte en días
consecutivos por antigüedad), y el loop respeta **`max_envios_por_dia`** (30), procesando
los más vencidos primero y **logueando cuántos quedan para mañana** (no se silencia).

### Envío
`_procesar_control_dental(cfg_cd, hoy)` + `_loop_control_dental()` en `server.py`, con el
patrón de **VENTANA** (`hora_envio <= slot < 17:00`) igual que los programados de
recaptación — con igualdad exacta de minuto bastaba un reinicio de Render para perder el
día. **Un fallo de SMTP NO marca nada**: el paciente conserva su `proximo_envio` y se
reintenta, así un problema de red no le come el ciclo de 6 meses.
`notify.enviar_recordatorio_control_dental()` + `_html_control_dental()` (molde
`_html_formulario_seguro`, usa `pacientes.saludo(rut)` para "Estimad{o/a/o-a}" — acá SÍ se
puede, a diferencia de WhatsApp donde el saludo es texto fijo de la plantilla aprobada).
Al enviar, `marcar_enviado()` adelanta `fecha_base` al día del envío, así el ciclo se
ancla en el envío real y no acumula corrimiento respecto de la instalación.

**Texto** (asunto "Recordatorio: control con tu dentista"): dice "han pasado 6 meses desde
**nuestro último recordatorio**" — deliberadamente NO afirma nada sobre las visitas reales
al dentista, porque DentiDesk solo tiene las citas de ortodoncia de esta clínica y el
sistema no puede saberlo. Cierra con la línea de escape que pidió el usuario: *"Si ya
fuiste recientemente a tu control dental, por favor no consideres este correo."*

### F2 y panel
- **F2** (`dentidesk-assistant/content.js`): desplegable "🦷 Recordatorio Control Dental"
  (patrón `toggleConsent`) con el estado en texto legible, Activar/Desactivar, frecuencia
  3/6/12 meses, **"Fue al dentista el…"** (`<input type="date">` → fija `fecha_base` y
  recalcula el próximo envío; el caso real: los avisos caían enero/julio, el paciente fue
  en abril → pasan a octubre/abril) y "🚫 No volver a recordar". `background.js` NO
  necesitó cambios (el handler genérico `ASISTENTE_API` ya devuelve el `status` HTTP).
- **Panel** (`admin/panel.html`): pestaña "🦷 Control dental", patrón remoto con
  `stats_url`/`stats_token`. Cards: Conexión · Configuración (+ "Ejecutar ahora") ·
  Inscritos (filtrable, con la sub-lista de bajas por retiro de fase) · Historial ·
  Motivos sin clasificar · botón "Inscribir cartera actual (6 meses atrás)".

**Endpoints** (`server.py`, bloque "CONTROL DENTAL", todos con ADMIN_TOKEN):
`GET/POST /api/control-dental/paciente`, `POST .../no-molestar`, `GET/POST .../config`,
`GET .../inscritos?estado=`, `GET .../historial`, `POST .../backfill` (corre en hilo,
one-off), `POST .../run`, `GET .../motivos-desconocidos`, `POST .../motivo`.

**Estado:** código completo y verificado con pruebas locales. 🔧 *Tras la revisión de
2026-07-28, estas pruebas viven consolidadas en `test_avisos.py`* (suite compartida de
recaptación/control dental/NPS por su `avisos.py` común — 55 pruebas en total, ver regla 3
al inicio del archivo), no en un archivo propio de `control_dental` con su propia
integración contra `notify`/`server`, como decía esta sección hasta esa fecha. Cero red y
cero correo (DentiDesk y `smtplib` interceptados). **Falta en producción:** desplegar,
correr el backfill de 6 meses UNA vez fuera de horario de atención, revisar la lista de
inscritos con la clínica y recién ahí poner `activo=true` (viene en `false` a propósito).
Y copiar la extensión actualizada al PC de la asistente (no viaja por Render).

---

## Compras / Gastos / Stock — app online multiusuario (Fases 1 y 2 COMPLETAS, 2026-07-08)

> 🔧 **Tras la revisión de 2026-07-28:** sigue en SQLite a propósito — NO migró a
> `jsonstore.py` (la regla 2 no aplica acá, son relaciones reales que justifican una base de
> datos) — pero `compras.ahora_cl()` ahora delega en `admin/fechas.py` (regla 1) igual que
> el resto del proyecto.

Sistema para llevar el registro de compras y gastos con seguimiento de stock. App web
propia, servida por el MISMO backend Flask de Render, con login y roles propios (NO usa
el ADMIN_TOKEN del resto del sitio). Datos en **SQLite** en el disco persistente (a
diferencia de los .json del resto del proyecto: aquí hay relaciones reales
compras↔ítems↔productos↔proveedores↔movimientos que justifican una base de datos).

**Acceso:** `https://ortodonciarichard.onrender.com/compras` (login-gated). En local:
`http://localhost:5001/compras`. El frontend es del MISMO origen que la API (sin CORS).

**Roles y permisos (modelo por CAPACIDADES, 2026-07-09):** ya NO es una escala lineal
—los roles nuevos no son subconjuntos limpios. `compras.CAPS` mapea rol→capacidades
(`escanear, stock, compras_ver, reportes, solicitar, registrar, admin`):
- `admin` — todas.
- `registro` — todas menos `admin`.
- `solicitante` — `escanear, stock, compras_ver, solicitar` (ve, escanea salidas, pide compras; NO registra compras).
- `lectura` — `stock, compras_ver, reportes` (solo ver).
- `escaner` — SOLO `escanear` (solo la pestaña Escanear salida; se abre directo ahí).
El backend protege cada endpoint con `_require_compras(cap)`; el frontend muestra/oculta
pestañas según `ME.caps` (mapa `TAB_CAP`). Login por usuario → token de sesión (30 días)
en header `X-Compras-Token`. Contraseñas con PBKDF2-HMAC-SHA256 (200k iter, salt).

### Fusionar productos duplicados + períodos en Reportes (2026-09-25)

**Fusionar** (`compras.fusionar_productos(origen, destino)`, `POST /api/compras/productos/fusionar`,
rol `admin`): el catálogo nació de dos Excel y de altas a mano, así que un mismo insumo quedó
dos veces con el stock y el historial partidos. La fusión pasa **todo** al que queda —
`compra_items` (historial de precios), `movimientos_stock` (el consumo que usan las
sugerencias), `codigos_producto` (el QR pegado en la caja sigue resolviendo), `cola_impresion`
y `pendientes_compra` (si quedan dos solicitudes pendientes, sobrevive la de mayor cantidad y
la otra se cancela, no se borra) —, **suma el stock**, conserva el mínimo mayor, deja el
nombre viejo en las notas y un movimiento `ajuste` "Fusión con «X»: a + b = c". Una sola
transacción. ⚠️ Con **unidades distintas** (caja vs unidad) se rechaza salvo `forzar_unidad`:
3 cajas + 40 unidades no son 43 de nada.

**Tres formas de llegar a la fusión** (todas abren el mismo `modalFusionar`): marcar **dos
casillas** en la lista de Stock y apretar "🔀 Fusionar estos 2" (la selección sobrevive al
filtro, así se busca uno, se marca, se busca el otro); el botón 🔀 Fusionar en la ficha del
producto; o desde 🔍 Duplicados. Las casillas solo las ve el rol `admin`.

**Detector** (`compras.posibles_duplicados()`, `GET /api/compras/productos/duplicados`, botón
🔍 Duplicados en Stock): `igual` = mismo nombre ignorando mayúsculas, tildes, paréntesis y
orden de palabras; `parecido` = difflib ≥ 0,88, solo para revisar, **nunca se fusiona solo**.
Tres reglas que evitan falsos positivos, cada una con su prueba:
- ⚠️ **La notación de cuadrante de Palmer se conserva** (`Tubo … 6┘` y `Tubo … └6` son el
  molar derecho e izquierdo). La primera versión borraba esos símbolos y marcaba como
  duplicados a decenas de tubos de dientes distintos.
- Si los **números** difieren (`2.0 x 14` vs `2.0 x 12`) no es duplicado.
- Si una palabra está **reemplazada** por otra distinta (`Inf`/`Sup`, talla `L`/`M`,
  `Mini`/`Maxi`, `MBT`/`Roth`) es una variante de la familia, no un duplicado
  (`_es_variante`). Un error de tipeo o una palabra agregada sí se proponen.

**Reportes**: parte en **este mes** y trae botones Este mes · Mes anterior · Últimos 12 meses
(completos, contando el actual) · Este año · Año pasado · Todo. El "hoy" se toma en hora de
Chile (`Intl` con `America/Santiago`), no del reloj del PC.
> 🐛 Arreglado de paso: el filtro **"hasta" de Reportes nunca funcionó**. Su `<input>` usaba
> `id="rHasta"`, el mismo que el selector Indefinido/Hasta-fecha de los cargos recurrentes en
> Nueva compra, y `$('#rHasta')` encontraba ese otro. Ahora son `repDesde`/`repHasta`.

### Factura en dos manos: uno ingresa la factura, otro sus productos (2026-10-01)

Pedido del Dr. Octavio: él ingresa la factura (total, forma de pago, tarjeta) y **Ana María
(rol Inventario)** registra después sus productos con cantidad y precio, para el stock y el
historial de precios.

- **Nueva compra** → sin productos, con el "Total de la factura" y la casilla **"📥 Los
  productos los ingresa otra persona"** (+ nota opcional). Se guarda como gasto sin ítems con
  `compras.detalle_estado='pendiente'`: el gasto cuenta al tiro en Reportes y en el cuadre de
  la tarjeta.
- **Pestaña "📥 Por detallar"** (`registrar`, badge `por_detallar` en `/me`): lista y editor
  de productos con el cuadre *total factura / suma de productos / diferencia*, que reconoce
  cuando la diferencia es el IVA (suma × 1,19). El rol con `solo_operacion` entra directo a
  esa pestaña si tiene facturas esperando. `detallar_compra()` → `detalle_estado='completo'`
  + `detallado_por/en`; el detalle de la compra muestra quién ingresó cada parte.
- ⚠️ **El total que manda es el de la factura**, no la suma de los productos (que suele ir sin
  IVA). `detallar_compra` no lo toca, y `actualizar_compra` **no lo recalcula desde los
  ítems** cuando `detalle_estado` no es NULL: si no, cambiar la forma de pago pisaría
  $119.000 con los $100.000 netos.
- ⚠️ **El stock se suma una sola vez**: `detallar_compra` rechaza una compra que no esté
  `pendiente` o que ya tenga ítems, con la comprobación y la escritura dentro del mismo
  `BEGIN IMMEDIATE` (dos personas apretando Guardar a la vez).
- ⚠️ **No puede quedar una factura pendiente que Inventario no ve** (categoría de
  administración o proveedor 🔒 confidencial): `_validar_detalle_pendiente()` lo rechaza al
  crearla **y** al editarle la categoría o el proveedor. `contar_por_detallar(solo_ambito)`
  usa el mismo filtro que la lista, así el contador nunca muestra algo que no se puede abrir.
- La ruta `compras/detallar` sigue el molde de `compras/actualizar`: `obtener_compra(cid,
  solo_ambito)` primero → 404 si no la ve.
- `crear_compra` y `detallar_compra` comparten `_normalizar_items()` / `_insertar_items()`
  (ítems + entrada de stock + última marca + solicitudes resueltas).
- `eliminar_usuario` también suelta `detallado_por` (si no, la FK impediría borrar a quien
  detalló una factura).
- Pruebas: `TestDetalleEnDosManos` y `TestDetalleRutas` en `test_compras.py`.

### Compra por paquetes de tamaño variable (2026-11-05)

El mismo producto llega una vez en paquetes de 10 y otra en paquetes de 30, con el precio
**por paquete**. Crear un producto por cada tamaño partiría el stock. Como en Odoo/Bsale, el
stock y el precio se llevan **siempre en la unidad del producto**; el paquete solo describe
cómo vino esa compra.
- En cada fila de productos (Nueva compra, Editar compra y «📥 Por detallar», que comparten
  `pintarFilas()` en `compras.js`) la casilla **📦 viene en paquetes** pide N° de paquetes,
  cuánto trae cada uno y precio del paquete. El servidor (`_normalizar_items`) guarda
  `cantidad = paquetes × por_paquete`, `precio_unitario = precio_paquete ÷ por_paquete` y
  `subtotal = paquetes × precio_paquete` (exacto, sin redondeo del precio unitario), más
  `compra_items.paquetes` / `.por_paquete` para mostrarlo. NULL = compra por unidad.
- `productos.por_paquete` recuerda el último tamaño: la próxima compra del producto parte en
  modo paquete con ese tamaño (editable).
- El historial de precios queda **por unidad**: un paquete de 30 y uno de 10 se comparan.
- ⚠️ Un producto que se cuenta en **caja/paquete/set** muestra un aviso: la compra sumará esa
  unidad (10 paquetes de 10 cajas = 100 cajas). Si en realidad trae unidades sueltas, el
  enlace **«pásalo a contarse por unidad»** cambia la unidad a `unidad` y fija el stock con
  un conteo (`ajuste`), porque «3 cajas» no se traduce solo a unidades.
- `corregir_item` corrige en unidades y borra el dato del paquete (dejaría de calzar); para
  cambiar el paquete, usar ✏️ Editar compra.
- Pruebas: `TestPaquetes` en `test_compras.py`.

### Pago en cuotas o cheques + editar una compra completa (2026-10-28)

**Cuotas.** En Nueva compra, «Cuotas o cheques» (por defecto 1) y, si es más de 1, «Primera
cuota en» (mes; por defecto el de la compra). Se guarda en `compras.cuotas` +
`compras.cuota_inicio` (AAAA-MM, NULL si es pago único); tope `CUOTAS_MAX = 48`.
- **Reportes, KPIs y el reporte semanal** reparten el gasto: `resumen_gastos()` y
  `gasto_por_mes_ambito()` leen de `_SQL_CUOTAS` (CTE `_gc`), que pone una fila por cuota con
  el monto ÷ N, el **día 1** de cada mes. Un pago único sale igual que siempre. `n_compras`
  cuenta compras, no cuotas (`COUNT(DISTINCT c.id)`).
- **Historial con período**: una compra en cuotas aparece en cada mes con una cuota suya (no
  por su fecha), y `listar_compras` le agrega `monto_periodo` (lo que cae en el rango) y
  `cuotas_periodo` (números de cuota). El total del Historial suma `monto_periodo`: con una
  tarjeta y un mes, es la cuota que trae la cartola. Sin período, `monto_periodo` = total.
- ⚠️ **Si se agrega otra consulta de totales de gasto, que lea de `_gc`** (con `_SQL_CUOTAS`
  delante), no de `compras`: si no, ese número cuenta toda la compra en el mes de la fecha.
- Un cargo recurrente nuevo no ofrece cuotas (es una plantilla mensual).

**Editar compra completa** (`compras.editar_compra`, `POST /api/compras/compras/editar`, caps
`registrar` + `historial`, con `_destino_oculto` y el filtro de ámbito): el botón
**✏️ Editar compra** del detalle abre **el mismo formulario de Nueva compra lleno** (reemplazó
al modal «Editar pago, categoría y costos»). Todo se puede cambiar: cabecera, productos,
cuotas, mes que cubre (si es gasto fijo), foto.
- ⚠️ **El stock se ajusta por la diferencia por producto**, con movimientos
  `entrada`/`salida` «Edición compra #id» enlazados a la compra. Lo que una compra tiene sumado
  es `_stock_aplicado()` = sus entradas − sus salidas. **Solo si la compra había sumado stock**
  (o era un gasto sin productos del sistema al que se le agregan): las del histórico
  (`[hist]`) nunca sumaron y siguen sin tocarlo; el prefijo `[hist]` de sus notas se conserva.
- Una factura **pendiente de detalle** no recibe productos por acá (los ingresa inventario en
  «Por detallar»). En una de dos manos (pendiente o completa) el total es el de la factura
  (`cab.total`), no la suma de los productos.
- Se conservan naturaleza, gasto fijo (`obligatorio_id`) y cargo recurrente de origen.
- Productos que se agregan al editar resuelven sus solicitudes pendientes.
- 🐛 **Arreglado de paso: `eliminar_compra` restaba los ítems aunque la compra nunca hubiera
  sumado stock** (las 950 del histórico): borrar una dejaba el stock bajo cero. Ahora revierte
  `_stock_aplicado()`.
- Pruebas: `TestCuotas`, `TestEditarCompra`, `TestEditarCompraRutas` en `test_compras.py`.

### Forma de pago por tarjeta de crédito, para cuadrar con la cartola (2026-09-30)

"Crédito" se reemplazó por 7 tarjetas (`compras.TARJETAS_CREDITO`: Oficina ODS/ROW/ADV,
Personal ODS/ROW/ADV y Otro). `forma_pago` sigue siendo texto libre en la base (nunca se
validó contra `FORMAS_PAGO`), así que no hubo migración.
- ⚠️ **Las compras antiguas con `credito` NO se reasignaron**: no dicen con qué tarjeta se
  pagaron y adivinarlo arruinaría justo el cuadre. Se muestran como "T. Crédito (sin
  especificar)", ya no se ofrecen al registrar, y se corrigen una por una con
  **✏️ Editar pago y costos** en el detalle de la compra (el selector conserva el valor
  antiguo para no cambiarlo sin querer).
- **Historial** filtra por forma de pago (`?forma_pago=` → `listar_compras(forma_pago=)`),
  con la opción `tarjetas` = cualquier `tc_*` **más** las `credito` antiguas, y muestra el
  **total de lo filtrado**: tarjeta + mes da el número que se compara con la cartola.
- ⚠️ La lista traía como máximo 200 filas: con período o tarjeta elegidos ahora trae hasta
  5.000, porque un total calculado sobre una lista cortada no calza con la cartola.
- El Excel exporta el nombre legible de la tarjeta (`FORMAS_PAGO_LABEL`).
- ⚠️ El Excel exporta **una fila por ítem** (`JOIN compra_items`): los gastos sin productos
  (arriendo, sueldos, cargos recurrentes) **no salen ahí**. Para cuadrar tarjetas, usar el
  Historial.

### Gastos en la pestaña KPIs del panel (2026-09-25)

`kpi.plata()` ahora devuelve los gastos del sistema de compras **siempre** (antes la tarjeta
se escondía entera si no había boletas cargadas): total, operación vs administración,
comparación con el mismo período del año anterior, las 8 categorías con más gasto, la serie
mensual, **gasto por hora de sillón**, **gasto por atención** e **insumos por atención**.
Con boletas, además ingresos, margen y margen %.

- ⚠️ **El margen se calcula solo con los meses que tienen boletas.** Restar doce meses de
  gasto a un mes de ingresos daría una pérdida catastrófica y falsa;
  `gastos_meses_con_ingresos` dice contra qué se comparó. Un mes sin boletas lleva
  `ingresos: None`, no 0 ("no se cargó" no es "no se facturó").
- ⚠️ **Con filtro de doctor no hay margen ni costo por atención**: los gastos son de toda la
  clínica, y cargárselos a los ingresos de un doctor lo haría parecer en pérdida.
- ⚠️ **No se compara contra un período sin registro.** Los gastos de administración (sueldos,
  impuestos) se anotan en el sistema recién desde **abril de 2025**; antes no hay ninguno.
  `compras.inicio_registro()` da la primera fecha por ámbito, y si el año anterior cae antes,
  esa comparación (y la del total) no se muestra y el panel explica por qué
  (`gastos_sin_comparar`). Sin esto, "últimos 12 meses" mostraba un alza de ~175% que era
  solo el registro empezando.
- `test_kpi.py` ahora fija `COMPRAS_DB_PATH` a un temporal: antes `plata()` leía la base de
  compras real del PC donde se corrían las pruebas. ⚠️ Esa suite usa una **lista explícita
  de clases** en `suite()`: una clase de prueba nueva que no se agregue ahí no corre.

#### ⚠️ Ingreso por hora, margen y costo hora sillón (corregido 2026-09-30)

El panel mostraba un **gasto por hora casi el doble que el ingreso por hora** y se leía como
que la clínica perdía plata. Era un error de cálculo: las boletas existen **desde junio de
2026**, y con «últimos 12 meses» se dividían **4 meses de ingresos por 12 meses de horas**.
Tres cambios en `kpi.plata()`, cada uno con su prueba (`TestMargenHonesto`, `TestCapacidad`):

1. **`ingreso_por_hora` usa solo las horas de los meses con boletas** (`_minutos_por_mes`).
2. **El margen solo usa meses con boletas Y gastos completos** (`estado_gastos()`):
   - `en_curso` — el mes no ha terminado; los sueldos se pagan el último día. **Nunca** entra.
   - `incompleto` — la **administración** (sueldos, previsión, impuestos, gastos comunes) trae
     menos del 50% de la mediana de los 6 meses anteriores. Se mira la administración porque es
     casi fija; los insumos varían legítimamente. Con menos de 3 meses de historia no se juzga.
   - `atipico` (informativo, no excluye) — gasto total > 1,6× la mediana: junio y julio de 2026
     (una compra grande de insumos, un pago en «Otros»). Se avisa para no leerlo como tendencia.
   Los excluidos van en `meses_excluidos_margen` y el panel dice por qué. `comparacion` da
   ingreso, gasto y **margen por hora sobre las mismas horas**. Medido al corregirlo: agosto
   2026 traía menos de la mitad de su administración habitual (sueldos sin anotar) y mostraba
   un margen enorme que no existía. (Las cifras no van acá: este repo es público.)
3. **`capacidad()` — el costo hora sillón clásico.** Lo usual en gestión dental es dividir el
   gasto por las horas de agenda **abierta**, no por las atendidas. Acá «sillón» = la agenda de
   un doctor. Sale de la tabla `disponibilidad` (libres + ocupadas de la captura de las 03:00 de
   cada día), así que **solo existe desde el 2026-08-21**. Por doctor: días, horas abiertas,
   atendidas, % de ocupación e ingreso por hora disponible (este último solo desde la primera
   boleta). El costo de la clínica por hora disponible solo se calcula con un mes **entero**
   capturado (≥90% de sus días hábiles) y con gastos completos: dividir el gasto de un mes por la
   mitad de sus horas lo duplicaría.

> 🔧 **Corregido el 2026-10-02:** la agenda abierta sumaba el `min_ocupados` de la captura, que
> cuenta CUALQUIER cita. Septiembre daba a Rodrigo más horas que a Alberto (132 contra 124) y no
> cuadraba. Tres trampas: (1) recepción arrastra las citas **reagendadas a las 20:00** o más tarde
> para liberar el bloque original — no ocurren y están fuera del horario, y sumaban 13,5 h falsas a
> Rodrigo y 8 h a Alberto en el mes; (2) una cita **cancelada** libera su bloque y DentiDesk ya la
> cuenta libre, así que sumarla era contarla dos veces; (3) **dos pacientes a la vez** se sumaban
> como dos horas. Ahora `capacidad()` toma `min_libres` de la captura + las citas de la tabla
> `citas` con su estado final: sin canceladas, después del cierre (`horario.cierre`, 19:30) solo
> las que ocurrieron, y como horas de reloj (unión de bloques de 15 min). «Con pacientes» también
> es horas de reloj. Corregido: Rodrigo 118 h, Alberto 115 h. Como se calcula al consultar, los
> días ya capturados se corrigen solos. Si la cosecha no trajo las citas de un día, se usa
> `min_ocupados` de respaldo.

⚠️ **«Gasto por hora atendida» (todo el período) y el de `comparacion` NO son el mismo número**:
el primero divide por todas las horas del rango; el segundo, solo por las de los meses que
entran al margen. Por eso el panel pone el par ingreso/gasto en un recuadro aparte.

**Lo que se paga a los doctores va en la categoría «Sueldos y Leyes Sociales»** (decisión del
usuario 2026-09-30). Los tres ortodoncistas ya estaban ahí («incluye sueldos patronales de los 3
Drs.»); los honorarios del **Dr. Vial** se habían anotado en «Otros». Para poder corregirlos, el
modal **✏️ Editar pago, categoría y costos** del detalle de una compra ahora permite cambiar la
categoría (`actualizar_compra` ya la aceptaba; faltaba el selector). Para el margen da igual en
qué categoría esté un gasto — se restan todos —, pero sí cambia «En qué se gasta» y la detección
de meses incompletos, que mira la administración.

### Qué es gasto del mes, corrección de ítems y gastos fijos (2026-10-01)

El margen del panel de KPIs para junio-julio de 2026 salía absurdamente bajo y no cuadraba. No faltaba
información: **sobraban gastos que no eran reales**. Tres causas, cada una con su arreglo.

**1. Error ×100 de la carga histórica.** El Excel de inventario anotó «Lámina Essix 040
(caja de 100)» con **cantidad 100** cuando era una caja —el gasto quedó 100 veces más alto—, en
**cuatro** compras (nov-2024, mar-2025, nov-2025, jul-2026). `compras.corregir_item(item_id,
cantidad, precio)` corrige un ítem y recalcula el total; si el ítem había sumado stock, ajusta
el stock por la diferencia (las del histórico nunca sumaron, así que ahí no toca nada). En una
factura de dos manos el total es el de la factura y no se recalcula. Ruta admin
`POST /api/compras/compras/item`; en el detalle de una compra, ✏️ al lado de cada producto.

**2. Compras anotadas dos veces.** Los dos Excel se llevaron en paralelo en 2025-2026; la
importación descartaba el duplicado del mismo mes (±15%), pero se escaparon los que caen en
meses distintos o se pagaron en cuotas (los brackets GAC de abril: completos en un Excel y en
4 cuotas en el otro; el sillón Bomm: de una vez y como abono + cuotas).

**3. Cosas que no son gasto del mes**: ahorros/depósitos a plazo, un préstamo a una persona
del equipo, y la compra de un sillón dental (una inversión que se usa por años).

Para 2 y 3: **`compras.naturaleza`** = `gasto` (por defecto) · `inversion` · `no_gasto` ·
`duplicado`, con `naturaleza_nota`. ⚠️ **Se marca, no se borra**: la compra sigue en el
historial con su detalle de productos y su foto, y la marca se deshace. Solo `gasto` suma en
`resumen_gastos()` (Reportes, KPIs, reporte semanal) y en `gasto_por_mes_ambito()`; lo demás
va en `fuera_de_gastos` y el panel lo informa aparte. En el Historial, el total filtrado
excluye solo los **duplicados** (inversiones y ahorros sí salieron de la cuenta: cuentan para
cuadrar la cartola). Ruta admin `POST /api/compras/naturaleza`; en el detalle de la compra,
**🏷️ ¿Es gasto del mes?**. El Excel exportado trae la columna «Naturaleza».

**Gastos fijos del mes** — pedido del Dr. Alberto: *"hay gastos que sí o sí deben ir todos
los meses, como arriendo, gastos comunes, pago al Dr. Vial, sueldos del personal, almuerzos
del personal, PreviRed, PPM… que estén pendientes a ser rellenados, que lo vean los
administradores, no alguien de inventario"*. Un mes sin el arriendo anotado se veía mucho más
barato y el margen mentía.
- Tablas `gastos_obligatorios` (nombre, proveedor, categoría, monto de referencia, `desde`
  AAAA-MM, activo) y `obligatorios_omitidos` (mes en que de verdad no hubo, con nota).
- **Un gasto fijo se da por anotado en un mes** si hay un pago (no duplicado) de **su
  proveedor** en ese mes, o uno registrado desde la pestaña con ese `periodo`
  (`compras.periodo` + `obligatorio_id`): el arriendo de julio pagado el 3 de agosto cubre
  julio. Se reconoce por proveedor para que los pagos que ya existían cuenten sin migrar nada.
- `obligatorios_atrasados()` = meses **ya cerrados** con alguno pendiente (el mes en curso no:
  los sueldos se pagan a fin de mes). Es el badge de la pestaña.
- **Pestaña «🗓️ Gastos fijos»** en Compras, capacidad **`admin`** (Inventario no la ve, ni el
  badge, ni las rutas `/api/compras/gastos-fijos*`): elegir mes, ver qué falta, **Anotar pago**
  (crea la compra sin productos con proveedor y categoría, monto sugerido = el último pagado),
  **No hubo** (exige nota) y la lista para agregar/editar/desactivar.
- **El panel de KPIs lo usa**: `kpi.estado_gastos()` marca `incompleto` un mes cerrado con un
  gasto fijo pendiente (*"faltan por anotar: Arriendo, Honorarios Dr. Vial"*) y ese mes no
  entra al margen. La regla de la mediana de la administración queda de respaldo para los meses
  anteriores a la lista.
- Pruebas: `TestNaturaleza`, `TestCorregirItem`, `TestGastosFijos` (test_compras) y
  `TestGastosFijosEnElMargen` (test_kpi).
- ⚠️ **Septiembre de 2026 quedó anotado dos veces (arreglado el 2026-10-20).** La pestaña
  partía en el **mes en curso**: el 18-10 se anotaron los 18 pagos de septiembre (con sus
  fechas reales) estando en octubre, así que quedaron como de octubre; el 19-10, al ver
  septiembre «sin anotar», se anotaron otra vez 12 de ellos. Septiembre sumaba ~2× en Reportes
  y KPIs. Arreglo de datos: los 18 del día 18 pasaron a `periodo` 2026-09 y los 12 del 19 se
  marcaron `duplicado` (no se borraron). Arreglo de código: el **mes que cubre** se edita en
  ✏️ Editar del detalle (`actualizar_compra(periodo=)`, '' lo quita); la pestaña abre en el
  **mes atrasado más antiguo** mientras nadie elija otro (`GF_ELEGIDO`); y «Anotar pago»
  avisa si la fecha es de **otro mes** que el que se anota, o si ya hay un pago **del mismo
  monto** a ese proveedor ±45 días. Pruebas en `TestGastosFijos`.

### Etiquetas QR en hojas de stickers — reemplaza a la térmica (2026-09-25)

Pestaña **🏷️ Etiquetas** (rol `registrar`). En vez de la etiquetadora térmica +
`print_agent.py` (nunca se instaló), la cola `cola_impresion` se imprime **desde el
navegador en cualquier impresora** sobre hojas carta de stickers. El problema que
resuelve: una hoja a medio usar tiene huecos gastados → el sistema **recuerda qué stickers
de la hoja abierta ya se usaron** (tabla `hojas_etiquetas`, una sola `abierta=1`,
`usadas` = JSON de posiciones 0..N-1, izq→der y arriba→abajo) y reparte la cola solo en
los libres; si no alcanzan, sigue en hojas nuevas y la UI dice cuántas poner.

- **Formato por defecto: Demarka 7001** (Adetec) — 66 de 35×25 mm, **6 col × 11 filas**,
  **margen superior 0 y lateral 2,95 mm** (valores de la plantilla oficial del fabricante,
  confirmados por el usuario). Guardado en `etiquetas_config` (una fila, JSON) junto con
  la **calibración de la impresora** `ajuste_x/ajuste_y` (mm). Todo editable en la
  pestaña; "restaurar" vuelve al 7001.
- **Zona segura (compras.js `htmlEtiquetas`)**: con margen superior 0 la 1ª fila queda
  pegada al borde, donde casi ninguna impresora imprime. Cada etiqueta aleja su contenido
  a ≥4,2 mm del borde de la hoja y achica el QR (17,5 → 16,2 mm en la 1ª fila) en vez de
  salir cortado.
- **Se marcan usados SOLO al confirmar** "¿salieron bien?" tras imprimir (si la impresora
  falló, no se gastan stickers en blanco). La confirmación lleva la **firma** del plan
  (`planificar_etiquetas()['firma']`: hoja, usadas y cola): si alguien agregó etiquetas o
  marcó la hoja entre la vista previa y la confirmación → 409 y no se marca nada.
- La impresión va por un **iframe oculto** con `@page {size: carta; margin: 0}` y todo en
  mm; se espera a que carguen los QR (`/api/compras/qr/<codigo>.png`, ruta pública ya
  existente). Instrucción al usuario: papel Carta, márgenes Ninguno, escala 100%.
- **Hoja de prueba de alineación**: imprime el contorno numerado de los 66 stickers en
  papel normal, para calzarla contra la luz sobre una hoja de stickers y ajustar mm.
- Tocar un sticker en el dibujo de la hoja lo marca usado/libre (para una hoja que ya
  venía gastada). "Empecé una hoja nueva" cierra la actual aunque le queden libres.
- Desde el detalle del producto: 🏷️ al lado de cada código agrega N etiquetas a la cola;
  "Generar código + etiqueta" crea el código propio y lo encola. En la pestaña, el
  buscador agrega etiquetas de cualquier producto (si no tiene código, se le crea).
- Rutas (todas `_require_compras('registrar')`): `GET /api/compras/etiquetas/estado`,
  `POST .../posiciones`, `.../nueva-hoja`, `.../formato`, `.../cola`, `.../confirmar`.
  `.../impresion/encolar` ahora valida producto, código y cantidad (1-500).
- ⚠️ `print_agent.py` consume la MISMA cola. Si algún día se instala la térmica, usar
  uno u otro, no los dos (el agente imprimiría y marcaría trabajos que la hoja espera).
- Suite `test_etiquetas.py` (23 pruebas): nunca imprimir sobre un usado, desborde a hojas
  nuevas, confirmar/firma, hoja llena, formato del fabricante.

### Dólar observado automático en compras USD (`admin/dolar.py`, 2026-08-25)

Al elegir moneda **USD** (o cambiar la fecha de la compra), el campo "Tipo de cambio"
se llena solo con el **dólar observado del Banco Central de ese día**, en vez de que
alguien lo busque a mano.

- **Fuente:** `https://mindicador.cl/api/dolar/<año>` (API pública que republica las
  series del Banco Central). Se pide la **serie anual completa en UNA llamada** (~8 KB,
  163 días) en vez de día por día: la API responde de forma **muy irregular** a las
  consultas por fecha puntual (probado: mismo día devuelve dato o vacío según el intento).
- **Cache** en la tabla `dolar_dia` de la misma base de compras (valores históricos que
  nunca cambian; consulta posterior ~3 ms sin tocar la red). El año en curso se refresca
  como máximo cada `TTL_HORAS=6` (tabla `dolar_refresco`). Ambas tablas se crean solas.
- **Fin de semana/feriado:** ese día no tiene publicación → usa el último día hábil
  anterior (hasta 10 días atrás) y la UI lo explica: *"Ese día no tuvo publicación…:
  se usó el del 2026-08-21"*. Enero también mira el año anterior.
- **Nunca bloquea:** si la API falla (devuelve 500/timeouts esporádicos — verificado en
  vivo; hay 2 reintentos), el endpoint responde `{ok:false}` con **200** y el campo queda
  para escribirlo a mano. Si la persona escribe el tipo de cambio, el sistema **no lo
  pisa** aunque cambie la fecha (`tcEditadoAMano`).
- Endpoint: `GET /api/compras/dolar?fecha=YYYY-MM-DD` (rol `registrar`, rate-limit 120/h).

### Ajuste manual de stock en los 3 sentidos, con trazabilidad (2026-08-20)

Antes, desde Stock solo se podía **bajar** el stock (botón ➖ → `/api/compras/salida`);
para subirlo había que registrar una compra. Ahora el botón **⚖️ Ajustar** (rol
`registrar`; también dentro del detalle del producto) abre un modal con 3 modos que
pegan a `/api/compras/movimiento` (que ya existía y guarda `usuario_id`):
- **➕ Agregar** (`entrada`) — llegó más, devolución.
- **➖ Quitar** (`salida`) — consumo, pérdida, vencido.
- **🔢 Fijar la cantidad real** (`ajuste`) — inventario contado: deja el stock EXACTO.
El modal muestra en vivo *"Stock quedará en N ▲/▼ (antes M)"* y avisa si quedaría negativo.
Quien solo tiene `escanear` (rol solicitante) conserva el ➖ simple de antes.

**Trazabilidad:** el historial de movimientos del producto ahora muestra una columna
**Quién** (`movimientos_producto` ya traía `usuario_nombre` por JOIN; faltaba pintarla).
Además, como en un `ajuste` la tabla guarda el valor FIJADO y no el delta, el motivo se
enriquece solo con el antes→después (`"Conteo físico (de 25 a 12)"`, o `"Ajuste de 12 a 7"`
si no se escribió motivo) — si no, en el historial no se entendía si subió o bajó.
El filtro de búsqueda de la pestaña Stock se conserva al refrescar tras un ajuste
(`stockFiltro`); antes había que volver a escribirlo.

⚠️ **Al probar en local:** si quedan VARIOS `python admin/server.py` escuchando el 5001
(pasa al reiniciar sin matar el anterior), responde uno viejo con código antiguo y parece
que los cambios no se aplicaron. Verificar con `netstat -ano | grep :5001` y dejar uno solo.

### Separación operación / administración + rol Inventario + gestión de usuarios (2026-08-13)

**Ámbito de las categorías (`categorias.ambito`: `operacion` | `administracion`).** Separa
lo OPERATIVO de la clínica (insumos, materiales, reparaciones, servicios) de lo
ADMINISTRATIVO (sueldos, honorarios, impuestos, seguros, gastos comunes) — antes estaban
todos mezclados en la misma lista. Migración idempotente en `_migrar()` con backfill por
nombre (`AMBITO_POR_DEFECTO`); lo desconocido queda en `operacion`.
- **Reportes** muestran tiles separados (🧰 Operación / 🏦 Administración), las barras por
  categoría van en dos bloques con subtotal, y hay un filtro `?ambito=` para ver solo uno.
- El **selector de categoría** al ingresar una compra usa `<optgroup>` por ámbito.
- En **Administración → Categorías** se ven agrupadas, con **⇄** para mover una categoría
  de un ámbito al otro y **✕** para archivar.

**Rol `inventario`** (`CAPS`): `escanear, stock, compras_ver, solicitar, registrar` +
la RESTRICCIÓN **`solo_operacion`**. Ve stock, productos, escaneo, solicitudes y compras
de insumos, pero **NUNCA sueldos, honorarios, impuestos ni reportes** (no ve esas pestañas).
El filtro se aplica **en el servidor** (`_ambito_de(u)` → `listar_compras(solo_ambito=)`,
`obtener_compra(solo_ambito=)`, `listar_categorias(solo_ambito=)`), no solo escondiendo
botones: pedir el detalle de un sueldo por URL directa devuelve 404.
Verificado con los datos reales: de 952 compras que ve un admin, el rol inventario ve 812
— se le ocultan las 140 administrativas (la mayor parte del gasto), con 0 fugas.

**Proveedor confidencial (2026-09-30).** El ámbito de la categoría **no alcanzaba**: el
Dr. Labraña es un **servicio externo** (va en «Servicios», que es operación) y aun así su pago
no lo debe ver quien lleva el inventario. Pedido del Dr. Alberto: ese pago no lo debe ver
quien lleva el inventario, y tampoco el del Dr. Vial, sueldos, SII ni Previred. Ahora
`proveedores.confidencial` (migración idempotente) esconde al rol con `solo_operacion` **todo
pago de ese proveedor, sea cual sea su categoría — o si no tiene ninguna** —, y el proveedor
mismo de las listas (su nombre ya dice a quién se le paga).
- Marcados en producción: **Dr. Labraña, Dr. Vial, Sueldos, PreviRed y SII / Tesorería**. Se
  marca en Administración → Proveedores → Editar (casilla 🔒, **solo admin**; el servidor
  rechaza con 403 que otro rol la cambie).
- ⚠️ **Se cerraron de paso cuatro rutas que no aplicaban el filtro de ámbito** — el rol
  inventario podía llegar por ellas a lo administrativo aunque el historial se lo escondiera:
  `compras/actualizar` (editar una compra que no ve, o moverla a un proveedor confidencial /
  categoría que no ve), `foto/<nombre>` (la foto de una liquidación de sueldo pedida por su
  nombre: `compras.compra_de_foto()`), `proveedores` y `proveedores/actualizar`, y los
  **cargos recurrentes** (listar, editar y cortar).
- Pruebas: `TestConfidencial` (a nivel de datos) y `TestConfidencialRutas` (llamando a las
  rutas con la sesión de un usuario Inventario) en `test_compras.py`.
- ⚠️ **Lo que esto NO cubre:** la pestaña KPIs del panel muestra los gastos por categoría
  (sueldos incluidos) a quien tenga el `ADMIN_TOKEN`, y ese token está en el `config.js` de la
  extensión F2 de cada PC de la clínica. No es algo que se vea usando Compras, pero alguien con
  acceso a un PC de la clínica y conocimientos técnicos podría leerlo.

**Auditoría del rol Inventario (2026-10-01).** Se recorrieron TODAS las rutas
`/api/compras/*` con una sesión Inventario sobre una copia de la base (con los 5 proveedores
confidenciales y «Otros» en administración, como producción). Lo cerrado estaba bien
(reportes, Excel, usuarios, sueldos/SII/PreviRed/doctores por lista y por URL directa). Lo
que se encontró y se corrigió:
- ⚠️ **La ficha de un producto mostraba compras que el rol no ve.** `historial_precios()` y
  `ultima_compra_producto()` no filtraban: un equipo dental de $4.000.000 anotado en «Otros»
  aparecía con proveedor y precio en Stock. Ahora reciben `solo_ambito` y aplican
  `_filtro_visible()` (mismo criterio que `listar_compras`). **Si se agrega otra consulta que
  lea `compra_items` para mostrarla, tiene que pasar por ese filtro.**
- **Podía ANOTAR pagos en lo que no ve** (una compra en «Sueldos», a nombre de un doctor
  confidencial, o un cargo recurrente administrativo). `server._destino_oculto()` lo rechaza
  con 400 en `compras` (POST), `suscripciones` y `suscripciones/actualizar`; editar ya lo
  hacía (`compras/actualizar`).
- **«Servicios» se pasó a administración en producción** (decisión del usuario): ahí estaban
  el contador, honorarios de personas, luz, teléfono, internet y música — 167 pagos que el
  rol veía con monto. «Reparaciones» queda en operación a propósito.
- Pruebas: `TestInventarioNoVeNiAnota` en `test_compras.py`.

**Inventario: Historial solo de lo operativo, sin Recurrentes (2026-10-01 · 2026-12-10).**
Capacidades en `CAPS`: **`historial`** (pestaña Historial: lista y detalle de compras),
**`editar_compras`** (✏️ Editar compra y `compras/actualizar`) y **`recurrentes`** (pestaña
Recurrentes y sus 4 rutas). Admin y registro tienen las tres; solicitante y lectura,
`historial`.
- El 2026-10-01 se le quitó el Historial entero a Inventario; el **2026-12-10** el usuario
  pidió que lo vea, pero **solo lo que ya puede ver** (brackets e insumos sí; PreviRed,
  sueldos, SII y proveedores 🔒 no). Inventario volvió a tener `historial`, y el filtro lo
  pone `solo_operacion` **en el servidor**: `listar_compras(solo_ambito=)`,
  `server._compra_abrible()` (detalle por número → 404) y `foto/<nombre>`
  (`compra_de_foto`). Verificado sobre la copia local: no aparece ningún sueldo, PreviRed
  ni SII en lo que ve.
- **No edita compras** (no tiene `editar_compras`): las dos rutas de edición devuelven 404
  y el botón no aparece. Sí registra compras nuevas y detalla facturas.
- **Solo los últimos 2 meses y sin el total** (pedido 2026-12-10): `compras_listar` recorta
  `desde` a `compras.historial_desde_minimo()` (hoy − `HISTORIAL_MESES_OPERACION` meses) pida
  lo que pida, y devuelve `desde_minimo`; con eso el frontend fija la fecha mínima y reemplaza
  la línea «N compras · total $X» por «Se muestran las compras desde el …».
  `_compra_abrible` tampoco abre por su número una compra anterior (ni su foto), **salvo una
  factura pendiente de detalle**, que «Por detallar» necesita sea de la fecha que sea.
- `suscripciones` (listar, crear, actualizar, cortar) → `_require_compras('recurrentes')`, y
  Nueva compra no le ofrece el tipo «Recurrente (mensual)».
- ⚠️ Lo que el rol ve depende de la **categoría** (ámbito) y de la marca 🔒 del proveedor: un
  pago administrativo anotado en una categoría de operación, o sin categoría y a un proveedor
  sin 🔒, le aparece. «Servicios» está en administración desde octubre.
- Pruebas: `TestInventarioHistorialSinRecurrentes`.

**Usuarios (2026-08-13):**
- **Sin email obligatorio**: la columna `usuarios.email` es en realidad el NOMBRE DE
  USUARIO para entrar (se mantiene el nombre de columna por compatibilidad). Acepta
  `maria` igual que un correo; valida mínimo 3 caracteres y sin espacios.
- **Restablecer contraseña** (botón 🔑 en la tabla): `actualizar_usuario(password=...)`
  cambia la clave **y cierra las sesiones abiertas** de esa persona. También se cierran
  al desactivar la cuenta.
- **Eliminar usuario** (botón 🗑️, `eliminar_usuario`/`POST /api/compras/usuarios/eliminar`):
  bloquea borrarse a sí mismo y borrar al último admin activo. El historial que creó
  (compras, movimientos, solicitudes, suscripciones) se **conserva y solo se desvincula**
  (`usuario_id=NULL`) — si no, la FK impediría el borrado y se perdería trazabilidad.

### Solicitudes de compra (pendientes + sugerencias por consumo, 2026-07-09)
Pestaña **🛒 Solicitudes** (rol `solicitar`: solicitante/registro/admin). Tabla
`pendientes_compra` (una fila por producto pendiente; upsert si ya existía uno activo).
- **Armar solicitud:** buscador de productos; al agregar uno, el sistema **sugiere una
  cantidad** (`GET /solicitudes/sugerir?producto_id=`). La solicitud crea/actualiza los
  pendientes y **avisa por email a los admins** (`_notificar_solicitud_admins` →
  `notify._enviar_email_recepcion`, best-effort si hay SMTP).
- **Sugerencias del sistema** (`GET /solicitudes/sugerencias`): productos a comprar por
  stock bajo el mínimo o por proyección de quiebre (días de stock restantes < media
  cobertura). Excluye los que ya están pendientes. Ordenado por urgencia.
- **Fórmula de consumo** (`compras.consumo_diario`): rate = total de SALIDAS de stock en
  los últimos 90 días / días transcurridos. `sugerir_cantidad(prod, cobertura=60)` =
  ceil(rate×cobertura − stock). Sin salidas → cae a la última compra o al doble del mínimo.
- **Auto-resolución:** al registrar una compra, `_resolver_pendientes` (dentro de la
  transacción de `crear_compra`) marca `comprado` los pendientes de los productos comprados
  → salen de la lista. Badge de pendientes en la pestaña (contador desde `me`/`_con_caps`).
- Endpoints: `GET/POST /api/compras/solicitudes`, `GET .../sugerencias`, `GET .../sugerir`,
  `POST .../cancelar`.

### Del chat al pedido listo (`admin/pedidos.py`, 2026-12-23)
Misma tabla `pendientes_compra`, con un estado más: `pendiente` → **`pedido`** → `comprado`.
- **📋 Pegar lista del chat** (`POST /solicitudes/interpretar`): lee lo copiado del chat de
  insumos y propone el producto de cada línea. No guarda nada: la persona confirma. «(35)» o
  «30 bioindicadores» son cantidad; «Niti 018» y «1.6x12» son medidas; «quedan 5» es aviso.
- **Pendientes agrupados por proveedor** (`GET /pedidos`): el elegido a mano o el de la última
  compra. ⚠️ Los proveedores confidenciales nunca aparecen ahí ni en el correo.
- **Preparar pedido**: correo (se abre en Gmail, lo envía la persona), WhatsApp o carrito.
  El carrito depende del enlace guardado en `producto_proveedor`: `?variant=` (Shopify) da un
  solo enlace con todo; `?add-to-cart=` (WooCommerce) uno por producto; el resto abre la página
  del producto. **El sistema nunca envía a proveedores ni paga.**
- `POST /pedidos/<editar|marcar|pendiente|llegado>` exige `registrar`. Lo que está `pedido` no
  se vuelve a solicitar ni a sugerir. Registrar la compra lo cierra; borrarla lo devuelve.
- **Correo diario de Alberto**: `GET /api/compras/pendientes/resumen` (ADMIN_TOKEN) entrega la
  sección ya en HTML; la pega la rutina `revision-evoluciones` (Paso 4.11 de su runbook).
- Pruebas: `test_pedidos.py`.

### «Pedir insumos»: lo que reemplaza al chat (2026-12-23)
Pestaña **🙋 Pedir insumos** (capacidad `pedir`), pensada para el celular. Enlace directo:
`/compras#pedir`. Se elige del catálogo, con la última compra (fecha, proveedor, cantidad, marca)
y la cantidad sugerida ya puestas, y se ve si alguien ya lo pidió o si viene en camino.
- **Rol `pedidos`**: solo tiene `pedir`. Ve el catálogo y **lo suyo**. ⚠️ `pedidos.catalogo()` no
  le entrega precios (`con_precios` solo con `compras_ver`) y nunca muestra proveedores
  confidenciales. Una ruta nueva bajo `pedir` tiene que respetar lo mismo.
- **`pedidos_personas`**: una línea por persona. `pendientes_compra` sigue siendo una fila por
  producto (lo que se compra) y **suma** lo que pidió cada una; antes el segundo pedido borraba
  al primero. Pedir de nuevo corrige solo lo propio. Lo que ajusta quien compra se respeta.
- **«Queda poco»** = `cantidad` NULL; la fila queda con `sin_cantidad=1` y una sugerencia que
  confirma quien compra.
- **Fuera de catálogo**: línea con `pendiente_id` NULL, texto y foto. Quien compra la asocia a un
  producto o la descarta con un motivo, que ve quien la pidió. Cuenta en el badge y en el correo.
- **Urgente**: va primero, se marca en el correo diario y es lo único que avisa al momento.
- Quitar un pendiente entero (`solicitudes/cancelar`) exige `registrar`; cada persona retira lo
  suyo con `pedir/anular`, mientras no esté pedido.
- El stock solo se muestra si alguien lo ha movido: casi todo el catálogo figura en 0 sin contar.
- **QR por área** (Administración → «QR para pedir insumos»): Laboratorio, Clínica, Recepción o
  la que se agregue. Es una cuenta `pedidos` con una fila en `sesiones` con `qr=1` que no vence;
  la hoja impresa abre `/compras#qr=<token>`. ⚠️ `usuario_por_sesion` obliga a que un QR solo
  sirva con el rol `pedidos` y sin Tareas, aunque después le cambien el rol a la cuenta.
  «Cambiar QR» anula el impreso; el botón Salir no. El token no se guarda en el celular, para no
  pisar la sesión de quien ya usa Compras ahí.
- Pruebas: `TestPedirInsumos` y `TestRolPedidos` en `test_pedidos.py`.

### Cargos recurrentes con generación automática mensual (2026-07-09)
Antes, "recurrente" era solo una etiqueta de `tipo_gasto` — cada mes había que ingresar
la compra a mano. Ahora hay una tabla **plantilla** `suscripciones` (nombre, monto,
moneda/tipo_cambio, proveedor, categoría, forma de pago, **día del mes de cobro**,
`fecha_inicio`, `fecha_fin` NULL=indefinido, `activa`, `ultima_generada` YYYY-MM) y un
**barrido diario** que genera sola la `compra` del mes cuando corresponde.
- **Crear (`crear_suscripcion`):** si al crearla el día de hoy YA alcanzó el día de
  cobro de este mes, genera de inmediato la primera compra (no espera al barrido de
  mañana); si no, la genera el barrido cuando llegue el día. Guarda `compras.suscripcion_id`
  para enlazar de vuelta ("🔁 generado automático" en el detalle).
- **Día ajustado a meses cortos (`_dia_ajustado`):** día 31 en un mes de 30/28/29 días
  cobra el último día real de ese mes (usa `calendar.monthrange`).
- **Barrido diario (`generar_recurrentes_pendientes`, thread `_loop_recurrentes` en
  `server.py`, 09:00 hora Chile, independiente de si DentiDesk está habilitado):** para
  cada suscripción `activa=1`, si `ultima_generada` != mes actual y ya llegó el día de
  cobro (ajustado), genera la compra y marca `ultima_generada`. Anti-duplicado: nunca
  genera dos veces el mismo mes para la misma suscripción. Si `fecha_fin` ya se pasó, se
  auto-desactiva sin generar más.
- **Cortar (`cortar_suscripcion` / botón en la pestaña):** pone `activa=0` y fija
  `fecha_fin` (hoy por defecto, o una fecha elegida) — el barrido deja de generarla desde
  ese momento. El historial de compras ya generadas NO se toca.
- **Editar:** solo mientras está activa (`actualizar_suscripcion` rechaza editar una ya
  cortada — evita reabrir algo que se cortó a propósito; para eso hay que crear una
  suscripción nueva).
- **Frontend:** en «Nueva compra», al elegir tipo de gasto **Recurrente** con productos
  vacíos (gasto sin ítems), aparecen los campos nuevos: nombre del cargo, día del mes,
  e Indefinido/Hasta fecha. Al guardar, llama a `POST /api/compras/suscripciones` (NO al
  endpoint normal de compras). Nueva pestaña **🔁 Recurrentes** (cap `registrar`): lista
  con próximo cobro calculado (`_proxima_cobranza`), botones Editar/Cortar.
- Endpoints: `GET/POST /api/compras/suscripciones`, `POST .../actualizar`, `POST .../cortar`.
- Verificado en vivo end-to-end: creación con cobro inmediato, listado con próxima
  cobranza correcta, corte (desaparece el próximo cobro, queda "cortado" con fecha),
  y en pruebas de unidad: anti-duplicado en el mismo mes, generación al pasar de mes,
  ajuste de mes corto (31→28 feb), bloqueo de edición tras cortar, USD con tipo de cambio.

### Archivos
```
admin/compras.py     ← capa de datos SQLite (esquema, CRUD, transacciones, reportes).
                       Autocontenido, mismo patrón que stats.py/consentimientos.py.
admin/compras.html   ← SPA (login/setup + 6 pestañas), paleta navy/gold, vanilla JS.
admin/compras.js     ← toda la lógica del frontend (buscadores, modales, escaneo).
admin/print_agent.py ← agente de impresión de etiquetas (corre en el PC de la clínica).
admin/server.py      ← 37 rutas /api/compras/* + sirve /compras y /compras.js.
```
Rutas en `server.py`: bloque "COMPRAS / GASTOS / STOCK". NO están en `RUTAS_SOLO_LOCAL`
(funcionan en producción). `/compras` y `/compras.js` se sirven también en Render.

### Modelo de datos (SQLite, WAL, foreign_keys ON)
`usuarios, sesiones, categorias, proveedores, productos, codigos_producto, compras,
compra_items, movimientos_stock, cola_impresion`. El stock se lleva como columna
denormalizada `productos.stock_actual` + libro mayor `movimientos_stock` (entrada/salida/
ajuste). Cada compra suma stock (movimiento 'entrada' por ítem, transaccional).
Hay **migraciones idempotentes** en `_migrar()` (init_db): agregan columnas nuevas a
bases ya creadas sin perder datos (ALTER TABLE si falta la columna). Ya migradas:
`productos.marca`, `compra_items.marca`, y en `compras`: `moneda, tipo_cambio,
costo_despacho, costo_importacion, total_clp` (con backfill `total_clp=total` para filas
CLP viejas). Si se agregan columnas futuras, sumarlas a `_migrar()`.
⚠️ **Orden dentro de `init_db()`: tablas → `_migrar(con)` → índices.** Los `CREATE INDEX`
viven en un `executescript` SEPARADO que corre DESPUÉS de las migraciones, porque un índice
sobre una columna que todavía no existe aborta el `executescript` entero y `_migrar` nunca
llega a correr — la base queda a medio migrar. El síntoma es traicionero: **en una base
NUEVA no se manifiesta** (la columna nace en el CREATE TABLE), solo revienta en las
preexistentes. Pasó de verdad con `ix_compras_sus` sobre `compras.suscripcion_id`
(`[compras] init_db error: no such column: suscripcion_id`, arreglado 2026-07-21). Si se
agrega un índice sobre una columna nueva, va en ese segundo bloque.

### Marca por compra, moneda/USD, despacho e importación (2026-07-09)
- **Marca variable, mismo producto:** un producto (ej. "Guantes M") es ÚNICO (stock e
  historial únicos), pero cada compra guarda con qué **marca** vino (`compra_items.marca`).
  Se prellena la última marca (`productos.marca`) al agregar el ítem. Se ve en el detalle,
  Stock, historial de precios y Excel.
- **Tipo de gasto `recurrente`** (además de fijo/variable): suscripciones mensuales
  (Google Workspace, Render). Su propio color, filtro y tile en Reportes.
- **Compras en dólares:** `moneda` CLP|USD + `tipo_cambio` (CLP por USD, obligatorio si
  USD). Ítems y despacho van en la moneda de la compra; `costo_importacion` SIEMPRE en CLP
  (boleta del courier/aduana). `total` = ítems+despacho (en moneda); `total_clp` =
  total×tipo_cambio + importación. **Los reportes suman `total_clp`** (CASE que cae a
  `total` en filas viejas) para mezclar CLP+USD correcto en un solo informe.
- **Editar compra (`actualizar_compra` / `POST /api/compras/compras/actualizar`, rol
  registro+):** edita la cabecera (NO los ítems) y recalcula total/total_clp desde los
  ítems existentes + costos nuevos. Uso clave: **agregar el costo de importación que llega
  después** (FedEx/DHL). Desde el 2026-10-28 la pantalla usa la edición completa
  (`editar_compra`, ver «Pago en cuotas…»); `actualizar_compra` sigue en uso por la API.
- **Escáner — auto-descuento sin Enter:** la salida de stock detecta un escáner por la
  VELOCIDAD ENTRE TECLAS (ráfaga: 6+ chars con gap máx <35ms → procesa solo). Tipeo manual
  (gaps grandes) NUNCA auto-envía: exige Enter (evita el bug de "envía solo a los 4 dígitos").
  Un lector USB normal manda Enter automático igual, así que basta escanear.

### Funcionalidades (Fase 1 + Fase 2)
- **Nueva compra multi-ítem**: fecha, proveedor (buscador + crear al vuelo), tipo/nro doc,
  forma de pago, tipo (fijo/variable), categoría, foto factura, N productos con buscador
  (crear al vuelo en modal), cantidad y precio → subtotales y total automáticos.
- **Gasto SIN productos** (arriendo/luz/servicios): monto directo, no toca stock. En
  `crear_compra`, si `items` viene vacío usa `cabecera.total` (rama sin ítems).
- **Foto de factura/boleta**: se sube (downscale client-side a ≤1600px/JPEG para no pasar
  el `MAX_CONTENT_LENGTH` de 3MB) y se guarda como respaldo. **OCR = Fase 3** (enchufable:
  la decisión Gemini free-tier vs Claude API quedó PENDIENTE a propósito, no bloquea nada).
- **Productos/Stock**: lista con stock (coloreado), última compra (fecha/proveedor/precio),
  historial de precios (barras), movimientos, alerta bajo mínimo. Sacar del stock (botón ➖).
- **Escaneo (barras + QR)**: usa la **API nativa `BarcodeDetector`** del navegador
  (Chrome/Android, sin librería ni CDN) + lector USB (escribe en el campo + Enter). Un
  código de CUALQUIER origen (barras/QR fabricante o propio) resuelve al producto —
  **mapeo-al-primer-escaneo**: si el código no existe, ofrece asociarlo a un producto (o
  crear uno) y de ahí en adelante lo reconoce solo. Escanear = salida de stock.
- **Códigos propios**: para productos sin código, `generar_codigo_propio` crea `OR-<id>-<hex>`
  y lo encola para imprimir su etiqueta.
- **Reportes**: tiles (total, n° compras, fijos, variables), barras por mes/categoría/
  proveedor, filtro por fechas, **export a Excel** (openpyxl, una fila por ítem).
- **Historial** de compras con filtros; ver detalle (ítems + foto adjunta); eliminar (admin)
  **revierte el stock que la compra sumó** (movimiento 'ajuste'; nada en las del histórico) y desacopla ANTES de borrar tres cosas que
  referencian `compras.id` por FK (si no, el DELETE falla con 500 — bug real encontrado y
  corregido 2026-07-09, reproducido en vivo):
  1. `movimientos_stock.compra_id` → se pone NULL (mantiene el libro mayor).
  2. `pendientes_compra.compra_id` → si esta compra había auto-resuelto una solicitud
     (estado='comprado'), **la solicitud vuelve a 'pendiente'** (ya no está comprada de
     verdad) en vez de dejar una FK huérfana.
  3. `suscripciones.ultima_generada` → si la compra nació de un cargo recurrente, se
     libera ese mes para que el barrido diario la regenere (si no, la suscripción cree
     que ya cobró ese mes y no vuelve a intentarlo).
- **Productos: editar y eliminar** (2026-07-09). Desde el detalle del producto (pestaña
  Stock): botón **✏️ Editar** (rol `registrar`: nombre, categoría, unidad, stock mínimo,
  notas — `actualizar_producto` ya lo permitía, faltaba la UI) y **🗑️ Eliminar** (rol
  `admin`, `eliminar_producto`/`POST /api/compras/productos/eliminar`). El borrado es
  DEFINITIVO y solo se permite si el producto **nunca tuvo compras** (`compra_items`
  vacío) — si tiene historial, la API responde 400 y la UI ofrece **archivar** en su lugar
  (`archivado=true`, ya existía el campo, solo faltaba el botón). Códigos/movimientos/
  pendientes del producto tienen `ON DELETE CASCADE`, se limpian solos.
- **Admin**: categorías (crear/archivar), proveedores (CRUD), usuarios (crear/editar rol/
  estado/password).

### Importación del histórico desde los Excel viejos (2026-08-13)

Se pre-rellenó el sistema con los 2 Excel que llevaba el usuario a mano:
`INVENTARIO 2.0.xlsx` (plantilla indzara: hoja Products + Orders_and_Inventory) y
`2025 COCRL Registro de Compras y Ventas.xlsx` (hoja Expenses, alimentada por un
Google Forms). **Cargado y verificado en local; falta ejecutarlo en producción.**

**Módulo `admin/importar_historico.py`** + endpoint `POST /api/compras/importar-historico`
(multipart `file` con el seed.json, `_require_compras('admin')`, patrón de
`/api/pacientes/importar`). Claves de diseño:
- **NO toca el stock**: inserta `compras` + `compra_items` por SQL directo, SIN
  `movimientos_stock` (a diferencia de `compras.crear_compra`). Verificado: 0
  movimientos nuevos, stock quedó en 0 para todo lo importado.
- **Idempotente por reemplazo**: toda compra importada lleva el prefijo `[hist]` en
  `notas`; al re-importar se borran solo esas y se reinsertan. Nunca toca compras
  hechas a mano por los usuarios.
- **Catálogo por fusión**: productos/proveedores/categorías se dedupean por nombre
  (case-insensitive) y solo completan campos vacíos — no pisan lo que el usuario editó.

**Resultado cargado en local:** 866 productos (con marca, categoría y unidad),
157 proveedores, 9 categorías de gasto y **950 compras entre 2022 y 2026**, con el
historial de precios por producto operativo (ej. Guantes Nitrilo M quedó con 22 compras
de distintos proveedores). Las cifras de gasto NO se documentan acá: este repo es público.

**⚠️ Bug de datos encontrado y corregido — fechas día↔mes invertidas.** El Excel de
inventario se llenaba escribiendo `DD-MM-YYYY`, pero Excel (locale US) interpretaba
`MM/DD/YYYY` cuando el día era ≤ 12, **invirtiendo día y mes** (aparecían compras con
fecha futura, ej. dic-2026). Las filas con día > 12 quedaron como TEXTO porque Excel
no pudo convertirlas — esas son las fechas confiables ("anclas"). La corrección elige,
para cada fecha ambigua, entre la fecha tal cual y la invertida según cuál encaja entre
las anclas vecinas (el archivo está ordenado cronológicamente). **318 fechas corregidas**;
bajó las violaciones de orden de 94→64 y las fechas futuras imposibles de 23→2.
El archivo de Google Forms NO tiene este problema (usa date picker; solo 4/667 anomalías).
Si se vuelve a importar algo de ese Excel, hay que reaplicar esta corrección.

**Doble conteo 2025-2026 (decisión del usuario 2026-08-13):** ambos Excel se llevaban EN
PARALELO esos años y ninguno registra todo. Se optó por **máximo detalle**: se importa
todo, omitiendo las filas del Forms cuyo total por (proveedor, mes) coincide ±15% con lo
que ya viene detallado por producto desde Orders (**63 filas omitidas**). Queda un
posible doble conteo residual de ~1-2% en las categorías de insumos.

Scripts del pipeline (scratchpad, no versionados): `extraer.py` (Excel→JSON crudo con
corrección de fechas), `fusionar.py` (aplica la clasificación de los subagentes → `seed.json`
+ `revision_inventario.xlsx`), `verificar_import.py`. La clasificación de 753 productos,
291 proveedores y 483 ítems de texto libre la hicieron 5 subagentes Sonnet en paralelo.

### Agente de impresión de etiquetas (`print_agent.py`)
Corre en el **PC siempre-encendido de la clínica** (el del bridge de WhatsApp), con la
etiquetadora térmica USB. Mismo patrón cola+polling que la tablet de consentimientos: el
PC pregunta hacia afuera (sin abrir puertos ni IP fija). Flujo: la app encola etiqueta →
`cola_impresion` → el agente hace polling a `/api/compras/impresion/cola` (auth por
`X-Print-Token` = env `PRINT_TOKEN`) → genera la etiqueta (QR con **segno** + nombre +
código con Pillow) → la imprime (pywin32/win32print, respeta el driver de la térmica) →
`marcar` impreso. Dependencias SOLO en el PC de la clínica (`requests segno pillow pywin32`),
NO en Render. Modos: `--test` (etiqueta de ejemplo a archivo), `--guardar` (PNG en vez de
imprimir), sin flags (loop imprimiendo). Verificado: la etiqueta de ejemplo genera QR
escaneable + texto correctos.

### Config en Render (variables de entorno)
- `COMPRAS_SEED_EMAIL` + `COMPRAS_SEED_PASSWORD` (+ `COMPRAS_SEED_NOMBRE`): siembran el
  PRIMER usuario admin al arrancar si no hay usuarios (evita exponer `/setup` público). Si
  no se setean, la primera visita a `/compras` muestra la pantalla "Configuración inicial"
  que crea el primer admin (solo funciona con 0 usuarios).
- `PRINT_TOKEN`: mismo valor en Render y en el agente del PC (auth del agente).
- `COMPRAS_DB_PATH` y `COMPRAS_FOTOS_DIR`: por defecto caen junto a `PATIENT_INDEX_PATH`
  (disco persistente de Render), así que normalmente NO hay que setearlas.
- `segno==1.6.1` agregado a `requirements.txt` (QR en el backend). SQLite/openpyxl ya estaban.

### Estado y pendientes
- **Fases 1 y 2: COMPLETAS y verificadas end-to-end** (setup, login, roles, compra
  multi-ítem, gasto sin productos, stock+alertas, escaneo/salida, historial, reportes+Excel,
  admin, QR, etiqueta). Falta desplegar en Render (setear las env vars de arriba) y probar
  el agente contra la térmica física.
- **Fase 3 (futura)**: foto/PDF/XML → formulario. Decisión OCR PENDIENTE (Gemini free-tier
  gratis con caveat de datos, vs Claude API privado ~$10-20 CLP/factura). Para facturas
  electrónicas conviene priorizar el **XML del SII** (estructurado, gratis, sin OCR).
  Además: gastos fijos recurrentes (plantillas mensuales).
- **Fase 4 (futura)**: alertas de stock bajo por WhatsApp (reusar Cloud API ya montada),
  comparador de precios (avisar si un proveedor subió un ítem), lectura de XML del SII.

---

## Tareas para tiempos muertos del personal (`admin/tareas.py`, 2026-10-14)

Recepción, asistentes y aseo tienen ratos libres. Según el horario (abril 2026), **siempre
sobra al menos una asistente de ortodoncia, y dos los jueves y viernes** (~45 h/semana):
las asistentes de orto rotan, así que se estima el tiempo libre del **grupo**, no de una
persona. La asistente del Dr. Vial es fija con él: libre cuando él no atiende, y el
**martes AM** es su bloque de labores administrativas de Vial.

**Sitio propio: `/tareas`** (`admin/tareas.html` + `admin/tareas-app.js`), separado de
Compras a pedido del usuario (2026-10-14) pero con **los mismos usuarios y la misma sesión**:
usa `/api/compras/login` y la clave `localStorage['compras_token']`, así que quien entra a uno
queda dentro del otro. Pestañas: *Mis tareas* (personal), *Administrar* y *Personas* (admin:
crear gente con rol Equipo, asignar puesto, cambiar clave — con las mismas rutas
`/api/compras/usuarios*`). Un usuario rol `equipo` que abre `/compras` es enviado a `/tareas`;
Compras muestra un enlace "✅ Tareas" a quien tenga puesto o sea admin. Lo que cada una ve lo decide su **`usuarios.puesto`**
(`secretaria` · `asistente_orto` · `asistente_vial` · `aseo`), **no su rol** — una persona
puede ser rol Inventario y puesto asistente. **El acceso a cada sitio se asigna por
separado** (2026-10-14): `usuarios.rol` es el de Compras (`equipo` = **sin acceso a Compras**)
y `usuarios.rol_tareas` el de Tareas (`''` sin acceso · `personal` · `admin`).
`compras.caps_de(u)` junta las dos; `_require_compras` y `_con_caps` la usan. Las rutas de
administración de Tareas piden `tareas_admin`, no `admin`: un admin de Compras sin rol de
Tareas no administra Tareas, y al revés. La migración dejó `admin` a los admin de Compras y
`personal` a quien ya tenía puesto. ⚠️ Quien administra Tareas sin ser admin de Compras
**no puede cambiar la clave de alguien que usa Compras** (`/api/compras/tareas/personas/
actualizar` → 403): si pudiera, se la cambiaría a un admin de Compras y entraría como él.
El catálogo sugerido se carga solo una vez al arrancar (`asegurar_catalogo_inicial`, marca
`catalogo_cargado` en la config: borrar o pausar tareas fijas no las revive). Tablas en la
misma `compras.db` (`tareas`, `tareas_plantillas`, `tareas_propuestas`, `tareas_config`).
🔒 Los nombres del personal viven como **usuarios en la base**, nunca en código ni pruebas.

**Fuentes de tareas:** plantillas que se repiten (diaria / semanal / mensual, con `ref` por
período → nunca se duplican), **encargos** del administrador (se publican al tiro) y
**generadores** (`tareas.GENERADORES`): controles programados atrasados, consentimientos sin
firmar de mañana, consentimientos firmados por subir a DentiDesk, stock bajo mínimo,
etiquetas QR en cola y collages pendientes. Una tarea **agrupada** por lista ("Llamar 6
controles atrasados", con los nombres en el detalle), cada generador en su propio `try`.
⚠️ Nada de esto envía mensajes: es trabajo para una persona. Sin adaptador en
`clinico.ADAPTADORES` (regla 9) a propósito: las tareas no van ligadas a un RUT.
Botón **"📋 Cargar catálogo sugerido"** = `tareas.CATALOGO_SUGERIDO` (~24 tareas por área,
idempotente por título).

**El día (`_loop_tareas`, estado en la base → un reinicio no repite ni pierde nada):**
1. Desde `hora_propuesta` (07:15, días hábiles): `generar_dia()` + `armar_propuesta()`.
   `estimar_libre()` = dotación por día/bloque (`DEFAULT_CONFIG['dotacion']`, tomada del
   horario; el **lunes AM** vienen solo tres personas con labor fija —una asistente en
   recepción, la del Dr. Vial ordenando material, una de aseo— y el **lunes PM** todos) + agenda real del
   día en `clinica.db`: asistentes que sobran × bloque + huecos ≥30 min de los doctores que
   atienden; recepción = % del bloque según citas/hora; aseo = minutos fijos. Se reparte por
   prioridad hasta el **80 %** del libre (**nunca se propone más de lo que cabe**). Sin agenda
   en la base se supone a los tres ortodoncistas atendiendo y se dice.
2. Con `activo` = correo al Dr. (`EMAIL_ALBERTO`, fallback `REPORTE_SEMANAL_EMAIL`) con link a
   **`/tareas/propuesta?token=`** (itsdangerous, 16 h, solo esa fecha): reasignar, quitar,
   aprobar. Opcional WhatsApp (`whatsapp` + env `WA_TELEFONO_ALBERTO`, plantilla
   `conversacion_general`). ⚠️ **Abrir el link nunca aprueba**: los correos pre-abren los
   enlaces solos; aprobar es siempre un botón. Sin `activo` (default) se publica directo.
3. Hasta aprobar, lo generado **no se ve** en la bolsa (`publicada=0`). Si no aprueba antes de
   `hora_publicar` (10:00) se publica igual (`publicar_sin_aprobar`). Al aprobar se publica
   también el resto de lo pendiente ("si sobra tiempo"); lo **quitado** vuelve mañana.
4. El personal: "¿Tienes tiempo libre? 15/30/60 min" → la tarea más prioritaria que cabe →
   Tomar → Hecha (nota opcional). Tomar es `BEGIN IMMEDIATE`: dos personas no toman la misma.
5. **Lunes ≥08:00**: resumen de la semana anterior por persona (hechas, minutos) y por
   puesto (libre estimado vs usado, vencidas). Marca `ultimo_resumen` en la base.

Rutas: `/api/compras/tareas*` (sesión de Compras; admin para gestionar) y públicas con token
`/api/tareas/propuesta` + `/aprobar` (declaradas en `test_seguridad.py`). Pruebas:
`test_tareas.py` (27, cero red, nombres inventados).

La laboratorista **no entra** a las tareas por ahora, y el turno "Banco" del horario ya no
existe (decisiones del usuario 2026-10-14). El horario detallado está en la memoria del
proyecto (no acá: lleva nombres del personal y este repo es público).

**Pendiente:** crear los usuarios
con su puesto; cargar el catálogo y ajustarlo con la clínica; 1-2 semanas con la propuesta
llegando solo al Dr. antes de dar acceso al equipo.

---

## Analytics — registro histórico de atenciones (`ortodonciarichard-analytics/`)

Subproyecto de **análisis de datos** (NO es parte del backend Flask ni del sitio; no toca
`admin/`, no se despliega). Vive en la subcarpeta `ortodonciarichard-analytics/` y tiene su
**propio `CLAUDE.md`** con el detalle completo — léelo antes de trabajar ahí.

- **Qué es:** el registro histórico de atenciones de la clínica (agenda exportada de
  DentiDesk) más el análisis derivado. Marca: ortodonciarichard.cl.
- **Fuente de datos:** `data/atendidos_2021-jul2026.parquet` (usar esta; CSV de respaldo).
  46.692 atenciones · 3.654 pacientes únicos · rango **2021-01-04 a 2026-07-30**. RUT es el
  identificador de paciente (~20 nulos → usar Nombre como fallback).
- **Scripts** (`scripts/`): `analisis_general.py` (estadísticas generales) y
  `analisis_derivaciones.py` (Vial ↔ ortodoncistas). Reproducen el informe.
- **Informes** (`informes/informe_YYYY-MM-DD.md`): el vigente es `informe_2026-07-30.md`.
- ⚠️ **Sesgo de truncamiento a la izquierda:** el archivo parte en enero 2021; los pacientes
  ya en tratamiento antes aparecen con "primera visita" artificial en 2021. Para
  captación/derivaciones, filtrar cohortes por primera cita `>= 2022-01-01`.
- 🔒 **Datos sensibles:** el parquet trae RUT, nombres y teléfonos → **nunca** en los informes
  (solo agregados). Este subproyecto **no debe subirse al repo público** con datos crudos.

**Titulares del informe 2026-07-30:** volumen en plateau/declive suave (~7.700 proyectado
2026); **pipeline de pacientes nuevos cayendo ~50% en 3 años** (métrica más preocupante);
Dr. Octavio en reducción marcada (transición pendiente); Alberto = ortodoncista digital de la
clínica; derivaciones internas asimétricas (ortodoncistas → Vial ≈ 2,5× lo inverso);
reactivaciones creciendo; capacidad de sillón de Alberto subutilizada (~4,3 h/día).

---

## Infraestructura decidida (producción)

| Servicio | Rol | Costo |
|---|---|---|
| GitHub Pages | Sitio web estático | Gratis |
| Cloudflare | DNS + CDN + protección DDoS + HTTPS | Gratis |
| Render (plan Starter $7 USD/mes) | Backend Flask — siempre despierto, credenciales privadas | $7 USD/mes |
| nic.cl | Dominio `ortodonciarichard.cl` | ~$8.500 CLP/año |

Flujo: Paciente → Cloudflare → GitHub Pages → (al agendar) → Render (Flask + DentiDesk)

Render se conecta al repo de GitHub: cada `git push` redespliegue automático del backend.
Las credenciales de DentiDesk van como variables de entorno en el panel de Render (nunca en el código).

## Pendientes

### 🔴 Bloqueantes
1. **Credenciales DentiDesk** — email, password, basic auth, `professional_id` de cada doctor, `id_reason` de cada motivo
2. **Confirmar endpoint búsqueda paciente por RUT** — no está en la doc pública, hay que preguntarle a DentiDesk
3. **Configurar Render** — subir backend Flask, configurar variables de entorno, conectar a GitHub
4. **DNS en nic.cl + Cloudflare** — sin borrar registros MX del correo Gmail

### 🟡 Importantes
5. **GitHub Pages custom domain** — Settings → Pages → Custom domain → `ortodonciarichard.cl`
6. **Rate limiting en backend** — agregar `flask-limiter` antes de publicitar el agendamiento online

### 🟢 Mejoras
7. **Fotos y nombres del staff** — reemplazar placeholders de secretarias, asistentes y laboratorio
8. **Fotos adicionales de la clínica** — recepción, 8 boxes, sala diagnóstico, laboratorio, esterilización, rayos
9. **Casos de Instagram** — usar fotos de casos publicados en @ortodonciarichard para la sección de tratamientos
10. **Bot de WhatsApp** — agendar por WhatsApp usando el mismo backend Flask (infraestructura ya diseñada)

---

## Cómo publicar cambios

```bash
cd "C:\Users\ESTUDIO3D\Claude Code Playground\ortodonciarichard"
git add .
git commit -m "descripción del cambio"
git push
```

GitHub Pages publica automáticamente en 1-2 minutos.

---

## Notas técnicas

- El sitio NO usa frameworks (no React, no Vue, no Node) — es HTML/CSS/JS puro intencionalmente para simplificar el hosting y mantenimiento
- El servidor local usa Python `http.server` (Python 3.11 disponible en la máquina)
- Node.js, Go, y MSYS2/gcc están instalados en la máquina
- Git usuario configurado localmente: `delreal90` / `recepcion@ortodonciarichard.cl`
- El video hero es pesado — el preview interno de Claude Code a veces se traba por esto; verificar siempre en `http://localhost:3000` en el navegador real
- La cuenta de GitHub es `delreal90`
- El correo de la clínica funciona con Gmail (`recepcion@ortodonciarichard.cl`) — al configurar el DNS en nic.cl NO tocar los registros MX existentes

---

## WhatsApp Cloud API oficial (Meta) — migración en curso

> 🔧 **Tras la revisión de 2026-07-28:** la pestaña "WhatsApp" del panel usa las claves
> compartidas `stats_token`/`stats_url` (regla 7) — ya NO `wa_token`/`wa_url` propias, con
> migración automática desde las viejas para navegadores que aún las tenían guardadas.

Objetivo: reemplazar el WhatsApp NO oficial (bridge whatsmeow en `notify.py`, fallback
local que NO corre en Render) por la **Cloud API oficial de Meta**, para enviar
**confirmación al agendar** y **recordatorio previo** desde el backend en producción.

### Datos auditados de la app de Meta (Fase 1, auditada 2026-06-30 vía Claude in Chrome)
| Dato | Valor |
|---|---|
| App | **WA automáticos** · App ID `&lt;META_APP_ID&gt;` |
| Portfolio comercial (business_id) | `&lt;META_BUSINESS_ID&gt;` |
| Número de PRUEBA (de Meta, gratis) | +1 (555) 649-1179 |
| **Phone Number ID** (test) | `&lt;PHONE_NUMBER_ID_PRUEBA&gt;` |
| **WABA ID** (WhatsApp Business Account) | `&lt;WABA_ID_PRUEBA&gt;` |
| Destinatario de prueba registrado | &lt;CELULAR_PACIENTE_PRUEBA&gt; (celular Alberto) ✅ |
| **Verificación del negocio** | ✅ **APROBADA** |
| Token | Solo botón "Generar token" (temporal 24h). Producción → **System User token permanente** |
| App | "Sin publicar" (normal en esta etapa) |

NO hacer: "Conviértete en proveedor de tecnología" (Tech Provider) — es para revendedores, no aplica.

### Estado y plan por fases
- **Fase 1 — Auditar app Meta:** ✅ HECHA. Verificación del negocio aprobada.
- **Fase 2 — Plantillas (templates):** casi completa. Idioma **Spanish (CHL) = `es_CL`**, todas
  categoría **Utilidad**, pie de página fijo "Clínica de Ortodoncia C. Richard", trato
  "Estimado(a) {nombre}".
  - `conversacion_general` ✅ Aprobada — abridora flexible ({{1}}=nombre, {{2}}=motivo libre). Botón [Sí, díganme].
  - `confirmacion_hora` ✅ Aprobada — {{1}}=nombre {{2}}=doctor {{3}}=fecha {{4}}=hora, sin botones.
  - `recordatorio_semana` ✅ Aprobada — botones [Confirmo][Reagendar][Anular].
  - `recordatorio_dia` ✅ Aprobada — botones [Confirmo][Reagendar][Anular].
  - `inasistencia_reagendar` ✅ Aprobada — botón [Reagendar].
  - `primera_consulta` ✅ Aprobada — encabezado VIDEO + botones [Confirmo][Reagendar]. El video de
    encabezado se subió manual (el usuario lo hizo — Chrome MCP no puede subir archivos no
    compartidos con la sesión). **wa_cloud.enviar_primera_consulta() necesita un video_url PUBLICO
    para enviar en runtime** (el archivo subido a Meta fue solo la muestra de aprobación) — pendiente
    alojar el video en el sitio y pasar esa URL.
  - `consentimiento_informado` ⏳ **Enviada a revisión el 2026-07-01** (sin `/loop` de vigilancia —
    revisar el estado a mano en el Administrador de WhatsApp cuando se retome). {{1}}=nombre
    {{2}}=tipo_label (ej. "Consentimiento Informado — Tratamiento de Ortodoncia") {{3}}=link, sin
    botones. Mientras no esté aprobada, `notify._enviar_whatsapp_consentimiento()` cae de vuelta a
    `conversacion_general` automáticamente (fallback ya en producción, sin downtime).
  - Encabezado de ubicación (pin del mapa) PENDIENTE para confirmacion_hora y recordatorio_dia:
    falta el lat/long exacto de la clínica (el sitio usa Maps por dirección, no por coordenadas).
- **Fase 3 — Código (envío): ✅ HECHA y en producción.** `admin/wa_cloud.py` (cliente Cloud API,
  modo mock si `WA_ENABLED != true`) conectado en `_enviar_whatsapp()` de `notify.py`. Probado en
  vivo contra Render con el token de prueba — llegó WhatsApp real al celular de Alberto.
  - `notify.enviar_confirmacion(cita, cfg, canal=None)` — `canal=None` = automático (email con
    WhatsApp de respaldo, usan agendamiento online + barrido); `'email'`/`'whatsapp'` = forzado
    (lo usa el F2, donde la secretaria elige el canal a mano).
  - Endpoint `/api/whatsapp/test` (protegido por ADMIN_TOKEN) para probar envíos sueltos sin
    agendar una cita real — acepta `plantilla` = confirmacion_hora/recordatorio_semana/
    recordatorio_dia/inasistencia_reagendar.
  - `wa_cloud._post()` envuelve SIEMPRE los errores en `WhatsAppCloudError` (red, timeout, JSON
    inválido) — sin esto un error de red se escapaba sin capturar y Flask devolvía su página HTML
    de error 500 en vez de JSON, rompiendo al cliente (F2) que espera parsear la respuesta.
  - Webhook (recibir respuestas/botones del paciente) **PENDIENTE** — no bloquea producción básica,
    pero sin él nadie en el sistema se entera solo cuando el paciente toca Confirmo/Reagendar/Anular.
    Mientras tanto, recepción puede conversar libre con el paciente (dentro de la ventana de 24h)
    desde la **bandeja de Meta Business Suite** (business.facebook.com), sin necesitar código.
- **Fase 4 — Producción (número real):** registrar **+56 9 3355 8189** en la misma WABA (las
  plantillas ya aprobadas quedan disponibles automáticamente, son a nivel de WABA no de número).
  ⚠️ Al registrarlo se DESCONECTA del WhatsApp normal del celular. Generar **token permanente de
  System User** (Configuración empresarial → Usuarios del sistema) — el de 24h usado en pruebas
  cada vez que se regenera invalida el anterior (causó un 401 en una prueba — hay que tener solo
  UN token válido a la vez y que sea el que está en Render). Actualizar `WA_PHONE_NUMBER_ID` y
  `WA_TOKEN` en Render con los valores reales. Vigilar el tier/límite de mensajes (sube con uso+calidad).
- **Fase 5 — Scheduler de recordatorios + pestaña "WhatsApp" en el panel: ✅ HECHA (2026-07-03).**
  Hasta esta fase NO existía ningún disparador automático de `recordatorio_semana`,
  `recordatorio_dia` ni `inasistencia_reagendar` — solo la confirmación al agendar estaba
  automatizada. Ahora:
  - `admin/recordatorios_wa.py` (módulo nuevo, mismo patrón que `confirmaciones.py`): escanea
    DentiDesk y envía cada tipo, con registro anti-duplicados propio.
  - `scheduling.siguiente_dia_habil()` (próximo día L-V) y `scheduling.sumar_dias_habiles(d, n)`
    (d + n días hábiles). **Deliberadamente separados** de `es_habil()` (que rige la disponibilidad
    de agendamiento online). **Los recordatorios ignoran feriados** (2026-07-07, decisión del
    usuario): se envían siempre L-V aunque sea feriado — el usuario ya bloquea feriados en DentiDesk.
    El manejo de feriados (y su sección en el panel) se ELIMINÓ.
  - `wa_cloud.verificar_estado()` — chequeo en vivo contra Meta (sin enviar mensajes) para el
    indicador de estado del panel; detecta tokens vencidos como el 401 de la Fase 4.
  - **`recordatorio_semana` = 4 días hábiles antes** de la cita (2026-07-07, cambiado desde
    "exactamente 7 días"): hoy (L-V) escanea las citas de `hoy + 4 días hábiles`. Ej: martes 7-jul
    avisa las citas del lunes 13-jul; lunes 13-jul avisa las del viernes 17-jul. `recordatorio_dia`
    = próximo día hábil (salta fin de semana). Ambos SOLO envían en día hábil (si el loop cae
    sábado/domingo, no mandan — con guardia `hoy.isoweekday() >= 6`).
  - Config (`activo`/`hora` por tipo) y registro anti-duplicados viven en
    **`admin/wa_recordatorios_config.json`** / **`admin/wa_recordatorios_enviados.json`**
    (gitignored, disco persistente de Render vía `PATIENT_INDEX_PATH` — mismo mecanismo que
    `confirmaciones_enviadas.json`/`patient_index.json`). Toman efecto sin deploy.
  - `_loop_recordatorios()` en `server.py`, mismo esqueleto que `_loop_confirmaciones` (poll 40s).
  - Panel admin → pestaña **"WhatsApp"**: sigue el patrón de Estadísticas/Consentimientos (tarjeta
    "Conexión" con Backend URL + Admin Token en `localStorage`, habla DIRECTO a Render) — no el de
    "Agenda online" (que viaja por git y necesitaría push por cada cambio). Endpoints:
    `GET/POST /api/whatsapp/config`, `GET /api/whatsapp/estado`,
    `POST /api/whatsapp/recordatorios/run` (prueba manual, ignora el toggle `activo` pero respeta
    el registro anti-duplicados).
  - Probado end-to-end contra `admin/server.py` local con Flask test client + preview de
    navegador (carga, guarda, persiste, indicador de estado). Falta probar contra Render real.
- **Fase 6 — Webhook: Confirmo/Anular actualizan DentiDesk al instante (COMPLETA y verificada
  en vivo el 2026-07-06).** Antes de esta fase, tocar un botón de WhatsApp no hacía nada del
  lado del sistema. Probado dos veces end-to-end con la cita de prueba real (IdAgenda
  `13389698`, RUT &lt;RUT_PACIENTE_PRUEBA&gt;): tocar "Anular" en WhatsApp pasó el `IdStatus` de `2120`
  (No confirmado) a `2122` (Hora Cancelada) automáticamente en DentiDesk, con respuesta al
  paciente y aviso a recepción.
  - `admin/dentidesk.py`: `actualizar_estado_cita(id_agenda, id_status, cfg)` — primer uso de
    `updateAgenda.php` en el proyecto (antes solo existían `createAgenda`/`getAgendaDay`/
    `getAvailableHours`). Requiere Basic Auth además del Token JWT (mismo email/password del
    login) — sin eso da 401.
  - **Tres causas reales encontradas y resueltas para que el webhook entregara eventos:**
    1. Plantillas recién creadas en la WABA quedan en "calidad pendiente" — el envío devuelve
       `message_status:"accepted"` (retenido para evaluación) en vez de entrega inmediata;
       se resuelve solo con el uso (minutos/horas, no días).
    2. La app de Meta debe estar **publicada** ("Publicar" en la barra lateral del App
       Dashboard) — mientras esté "Sin publicar", los eventos reales de webhook (toques de
       botón) nunca se entregan, solo las pruebas manuales desde el panel. Publicar exige
       Categoría, Ícono y URL de Política de Privacidad (creada en
       `https://www.ortodonciarichard.cl/privacidad.html`, enlazada desde el footer del sitio).
    3. **La causa final y más sutil:** configurar la URL/token/campos del webhook a nivel de
       App **no alcanza** — cada WABA debe tener la app suscrita explícitamente vía el edge
       `/{waba_id}/subscribed_apps` de la Graph API. Se diagnosticó con un GET a ese edge
       (devolvía `"data":[]`, vacío) y se arregló con un POST al mismo edge.
  - **Herramientas de diagnóstico agregadas a `server.py` (protegidas por `ADMIN_TOKEN`,
    se dejan a propósito para el futuro — útiles si se agrega otro número/WABA):**
    - `POST /api/whatsapp/test` — envía cualquiera de las 7 plantillas a un teléfono
      arbitrario (`{telefono, plantilla, nombre, doctor, fecha, hora, id_agenda, motivo,
      tipo_label, link}` según la plantilla).
    - `POST /api/whatsapp/test-texto-libre` — mensaje de texto libre (no plantilla), solo
      funciona dentro de la ventana de 24h; sirve para descartar problemas de plantilla vs.
      conectividad/número.
    - `GET/POST /api/whatsapp/subscribed-apps?waba_id=...` — consulta o corrige la
      suscripción de la app a una WABA (el fix de la causa #3 de arriba). Si en el futuro se
      conecta un número/WABA nuevo y el webhook "no hace nada", **este es el primer lugar a
      revisar**.
  - IDs de estado reales (diccionario oficial DentiDesk 16-06-2026, en `scheduling_config.json`
    → `dentidesk`): `id_status_confirmado_semana=40968` ("1 SEMANA Confirmado por WhatsApp",
    para Confirmo tocado desde `recordatorio_semana`), `id_status_confirmado_whatsapp=32180`
    ("Confirmado por WhatsApp", desde `recordatorio_dia`), `id_status_cancelado=2122`
    ("Hora Cancelada", Anular de cualquier origen).
  - `wa_cloud.py`: los botones quick-reply de `recordatorio_semana/dia` (3 botones) e
    `inasistencia_reagendar` (1 botón) ahora llevan un **payload propio** `"{tipo}:{id_agenda}"`
    (tipo=semana/dia/inasistencia) fijado al ENVIAR — así el webhook sabe a qué cita y de qué
    recordatorio vino el toque, sin depender del orden de los botones (la ACCIÓN se identifica
    por `button.text`, que Meta siempre manda igual al texto aprobado). Nueva función
    `enviar_texto_libre()` — primer mensaje NO-plantilla del proyecto (solo válido en la
    ventana de 24h que abre el propio toque del botón).
  - `admin/webhook_wa.py` (módulo nuevo): `procesar_evento()` despacha Confirmo/Anular/Reagendar.
    Anular avisa a recepción al instante (`notify.avisar_recepcion_anulacion`).
- **Reagendar automático vía agenda online (2026-07-06, opción "reusar la agenda online").**
  Al tocar **"Reagendar"**, el webhook (`_reagendar`) le manda al paciente un link a la agenda
  online con el id de su cita vieja codificado en el hash:
  `https://www.ortodonciarichard.cl/#reagendar=<id_agenda>`. La cita vieja **sigue vigente**
  hasta que confirme la nueva (así no queda sin hora si abandona). En el frontend
  (`js/agenda-dentidesk.js`), `_abrirDesdeHash` lee `#reagendar=<id>` → `agenda.reagendaId`, y
  `confirmarReserva` lo manda como `reagenda_id_agenda` en el POST. En el backend
  (`/api/agenda/reservar`), si viene ese id: (a) marca la cita vieja como **"Re-agendado"**
  (`id_status_reagendada=2132` en `scheduling_config.json`) vía `updateAgenda`, (b) envía la
  confirmación con `reagenda=True` → usa el texto/plantilla de reagenda en vez de la normal.
  `notify.enviar_confirmacion(..., reagenda=True)` cambia el asunto/título del email y usa la
  plantilla WhatsApp **`reagenda_confirmada`** (params: nombre, doctor, fecha nueva, hora) en
  vez de `confirmacion_hora`. **Canal:** el reagendamiento usa `canal='ambos'` (email Y
  WhatsApp, porque el paciente vino desde WhatsApp) — a diferencia de una reserva normal que
  es email-primero / WhatsApp-fallback. Si el update de la cita vieja falla, se loguea pero
  NO rompe la reserva nueva (que sí quedó hecha).
  **Pendiente:** el usuario debe crear y aprobar la plantilla `reagenda_confirmada` en Meta.

- **Pedir reagendar deja rastro en DentiDesk (2026-08-07).** Hasta acá, tocar "Reagendar" no
  cambiaba NADA en la agenda: recepción no se enteraba de que ese paciente quería otra hora.
  Ahora `_reagendar` marca la cita con **`id_status_quiere_reagendar` = 33579
  ("Pidió cambiar su hora")** y manda un correo a recepción
  (`notify.avisar_recepcion_quiere_reagendar`, molde de `avisar_recepcion_anulacion`). Aplica
  a los tres orígenes del botón (recordatorio de semana, del día e inasistencia).
  - **La cita NO se cancela**: sigue vigente y sigue ocupando su bloque. Solo
    `/api/agenda/reservar-reagenda` la pasa a "Re-agendado" (2132) cuando el paciente concreta
    la hora nueva. Si se cancelara acá y abandonara el flujo, quedaría sin hora.
  - ⚠️ **El nombre del estado NO puede contener `cancel`, `no llega`, `no seguir`, `reagend`,
    `re-agend` ni `atendid`.** Cuatro módulos deciden por subcadena del NOMBRE si una cita
    sigue viva: `server.py`
    (`_ESTADOS_NO_REAGENDABLES`), `dentidesk.py` (`_ESTADOS_INACTIVOS`), `control_dental.py`
    (`_ESTADOS_NO_OCURRIO`) y `consentimientos.py` (`_ESTADOS_CITA_NO_CUENTA`). Por eso
    "Quiere reagendar" **no servía**: contiene `reagend` → el paciente marcado no habría podido
    reagendar por el link (justo lo contrario del objetivo). Si algún día se renombra, respetar
    esa restricción; hay una prueba que la fija (`test_reagenda_diagnostico.py`).
    ⚠️ **Corrección 2026-08-21:** hasta esa fecha acá decía que DentiDesk *"solo devuelve
    el NOMBRE del estado (nunca el IdStatus)"*. Es falso — `getAgendaDay` **sí** trae
    `IdStatus` numérico (lo que no trae es `IdReason`). `kpi.py` normaliza por número. Estos
    cuatro módulos siguen usando subcadenas porque están probados en producción y no se
    tocaron, así que **la restricción de arriba sigue vigente para ellos**.
  - **NO agregar 33579 a esas tuplas**: en `_ESTADOS_INACTIVOS` haría que
    `citas_futuras_paciente` deje de ver la hora y la guarda `ya_tiene_hora` de recaptación
    caería del lado permisivo (le mandaría recordatorios a alguien que sí tiene hora).
  - **El correo a recepción ESPERA 5 minutos** (`admin/reagenda_pendientes.py`, 2026-08-07).
    Salía en el mismo instante del toque, pero la mayoría de los pacientes elige su hora nueva
    en el minuto siguiente con el link que acaba de recibir: ese aviso llegaba igual y llenaba
    la bandeja. Ahora `_reagendar` solo **anota un pendiente**; `_procesar_reagenda_pendientes`
    (loop `_loop_reagenda_pendientes`, poll 60 s) lo resuelve pasada la espera preguntándole a
    DentiDesk si el paciente ya tiene otra hora — da lo mismo el canal, online o agendada en el
    mesón, ambas viven en la agenda. Si la tiene, se descarta sin correo.
    - ⚠️ Al comprobar se **excluye la cita original por `id_agenda`**: sigue vigente (en "Pidió
      cambiar su hora"), así que si es futura aparece en `citas_futuras_paciente` y se leería
      como "ya agendó" justo cuando hay que avisar.
    - Los pendientes viven en **disco** (`reagenda_pendientes.json`, jsonstore), no en memoria:
      un reinicio de Render no puede dejar a recepción sin enterarse. Se podan a los 7 días.
    - Nada se resuelve ante un fallo (de red o de SMTP): queda pendiente y se reintenta. Si
      falla *anotar* el pendiente, el correo sale al tiro (mejor uno de más que ninguno).
    - Endpoints (ADMIN_TOKEN): `GET /api/reagenda-pendientes` (los que están en espera, sin
      teléfono ni RUT) y `POST /api/reagenda-pendientes/run` (fuerza el barrido; respeta la
      espera de cada uno).

- **Por qué falla un link de reagendar, y cómo saberlo (2026-08-07).** Un paciente reportó que
  su link mostraba "no disponible". No se pudo diagnosticar: las ~6 ramas de fallo devolvían el
  MISMO mensaje genérico, el frontend tenía un `catch` vacío que descartaba el error del
  servidor, y no había una sola línea de log en la cadena. Se descartaron dos sospechas: ni la
  fecha pasada ni el estado "Paciente no llega" bloquean (ninguna se compara con hoy, y ese
  estado no está en `_ESTADOS_NO_REAGENDABLES` — a propósito: el link de inasistencia existe
  justo para esas citas). Lo que se hizo:
  - **Cada rama devuelve un `codigo`**: `sin_parametros`, `fecha_invalida`, `modo_demo`,
    `cita_no_encontrada` (404), `cita_no_vigente` (409), `doctor_no_resuelto`,
    `motivo_no_resuelto` (409) y `error_dentidesk` (**502 con JSON**, antes un timeout salía
    como página HTML de Flask que el frontend ni podía leer). El JS muestra un mensaje por
    caso — y en el transitorio ofrece **reintentar**, en vez de cerrarle la puerta al paciente
    por un blip de red. Ninguna rama abre el wizard libre (ver el bug de "Imp essix").
  - **`id_reason_por_label` y `doc_key_por_nombre` normalizan** (`_norm_motivo`: tildes,
    mayúsculas, espacios de más). Antes el match era byte-a-byte: `'control fijo'` NO resolvía.
    Si dos motivos normalizan igual con IdReason distintos, devuelve `None` y loguea en vez de
    adivinar.
  - **`_get_agenda_day` ya no cachea los fallos** — antes una respuesta ≠200 dejaba la lista
    vacía en el caché por 10 minutos, convirtiendo un blip en 10 min de "no encontramos esa
    cita" para todo el sistema.
  - **Logging en WARNING** (INFO no se ve en Render sin `basicConfig`; se agregó uno con
    `LOG_LEVEL` para poder subirlo sin deploy).
  - 🔧 **Herramienta operativa:** `GET /api/agenda/diagnostico-reagenda?id_agenda=&fecha=`
    (ADMIN_TOKEN) recorre TODOS los pasos y devuelve la traza (cita/estado/doctor/motivo/
    duración) en vez de cortar en el primero; si el motivo no resuelve, sugiere los nombres
    parecidos de la tabla. **Si un paciente reporta que su link no funciona, correr esto.**
    Y `GET /api/agenda/diagnostico-motivos?dias=N` lista los motivos vistos en la agenda que
    NO resuelven — detecta un motivo nuevo o renombrado en DentiDesk antes de que un paciente
    choque con él. Ninguno de los dos devuelve datos del paciente.
  - `server.py`: `GET/POST /api/whatsapp/webhook` — el GET es el handshake que exige Meta
    (`WA_VERIFY_TOKEN`); el POST valida `X-Hub-Signature-256` (HMAC-SHA256 con `WA_APP_SECRET`,
    **fail-closed**: sin secret configurado se rechaza todo) antes de procesar nada — esto
    puede anular citas reales, así que la firma NO es opcional.
  - `WA_APP_SECRET` y `WA_VERIFY_TOKEN` configurados en Render; webhook configurado en el
    panel de Meta (WhatsApp → Configuración → Webhook → URL
    `https://ortodonciarichard.onrender.com/api/whatsapp/webhook`, campo `messages` suscrito)
    y la app suscrita a la WABA real (ver causa #3 arriba).
  - ⚠️ **Cuidado al probar localmente:** cualquier test que pase por `webhook_wa.procesar_evento`
    o por `server.py` con `scheduling.load_config()` normal usa las credenciales reales de
    DentiDesk si están activas en `scheduling_secrets.json` local — para probar sin tocar
    producción, forzar `cfg['dentidesk']['enabled'] = False` a mano antes de llamar.

- **Reagendar con motivo/doctor PRECARGADOS y bloqueados (2026-07-08).** Antes de este cambio,
  el link de reagendar abría el wizard COMPLETO: el paciente podía terminar eligiendo un doctor
  o motivo distinto al de su cita original (a pedido del usuario, esto ya no debía pasar).
  Además el motivo original de una cita puede NO estar en la lista de motivos agendables online
  (motivos que la clínica escribe directo en DentiDesk, ej. "Instalación de microtornillos", con
  duración propia que puede variar cita a cita) — verificado en vivo: `getAgendaDay` devuelve el
  **nombre** del motivo (`Reason`) y la **duración** (`duration`), pero NUNCA el `IdReason`
  numérico que exige `createAgenda`. DentiDesk tampoco tiene endpoint de "buscar por id" (solo
  `getAgendaDay` por fecha) ni de listar motivos.
  - **Encadenado id_agenda→fecha:** el payload de los botones Confirmo/Reagendar/Anular pasó de
    `"{tipo}:{id_agenda}"` a `"{tipo}:{id_agenda}:{fecha_iso}"` (`wa_cloud.py` → `notify.py` →
    `recordatorios_wa.py`, que ya conocía la fecha al momento de enviar). `webhook_wa.py` parsea
    con `split(':')` (no `partition`) — compatible con botones viejos ya enviados (sin fecha,
    `partes[2]` queda vacío). El link pasó de `#reagendar=<id>` a `#reagendar=<id>&fecha=<fecha>`.
  - **Resolución de motivo (`dentidesk.id_reason_por_label`):** dado el nombre del motivo tal
    como lo devuelve DentiDesk, busca primero en los motivos agendables online (`cfg['motivos']`,
    ya tienen `id_reason` confirmado) y si no hay match cae a `cfg['motivos_id_reason_extra']`
    (`scheduling_config.json`, tabla plana `"Nombre exacto": IdReason`). **La tabla ya está
    COMPLETA** (186 motivos, poblada 2026-07-08 desde `motivos_consulta.txt` que entregó la
    clínica — el .txt tiene IdReason/Nombre/Duración standard; la duración NO se copió al config,
    se replica la real de cada cita). Verificado en vivo: "Control Pasivo" (motivo fuera del menú
    online) ahora resuelve a IdReason 18162. Si algún día la clínica agrega un motivo nuevo en
    DentiDesk, hay que sumarlo a esta tabla. Si no hay match en ninguna, el backend NO inventa un
    motivo — devuelve error y sugiere WhatsApp.
  - **Flujo:** `GET /api/agenda/reagendar-info?id_agenda=&fecha=` (usa `dentidesk.info_cita`,
    un solo `getAgendaDay(fecha)`) devuelve doctor+motivo+duración si se pudo resolver todo.
    El frontend (`agenda.reagendaExacto=true`) precarga doctor y motivo (de solo lectura, sin
    selector) y salta los pasos de especialidad/profesional/motivo — el paciente solo confirma
    RUT/datos y elige hora. La disponibilidad se pide por **duración** (no por motivo_key):
    `GET /api/agenda/disponibilidad-reagendar?doctor=&duracion=`, vía
    `scheduling.horas_disponibles_libre()` (gemela de `horas_disponibles()` pero sin necesitar
    un `motivo_key` de config — confirmado que `cumple_anticipacion()` nunca usó `motivo_cfg`
    igual, la anticipación mínima es global). Al confirmar, `POST /api/agenda/reservar-reagenda`
    **relee la cita vieja en vivo** (no confía en lo que juntó el frontend al abrir el link) y
    llama a `dentidesk.crear_cita(id_reason=..., duracion_min=...)` (nuevo modo, sin `motivo_key`)
    con el motivo/duración EXACTOS de la cita original.
  - **Cita vieja al reagendar (probado en vivo end-to-end 2026-07-08):** se marca "Re-agendado"
    (2132) vía `dentidesk.actualizar_estado_cita()`. Aplica al flujo nuevo (`reservar-reagenda`)
    y al viejo (`/api/agenda/reservar` con `reagenda_id_agenda`, que sigue como FALLBACK cuando
    `/reagendar-info` no logra resolver doctor/motivo → el frontend cae al wizard completo).
  - ⚠️ **LIMITACIÓN de la API descubierta en vivo (importante): `updateAgenda.php` SOLO cambia el
    IdStatus.** Probado exhaustivamente contra la cita real 13403984: NO mueve la hora (`Hour`/
    `Date` ignorados), NO cambia la duración (`Duration`/`duration`/`Minutes` ignorados) — todos
    devuelven 200 OK pero solo el estado muta. Consecuencias:
    - **No se puede "mover" la cita vieja a las 20:00** (la idea original de liberar el bloque).
      Se intentó incluso con un slot de 20:00 abierto a mano en DentiDesk: igual no mueve.
    - **El estado "Re-agendado" (2132) NO libera el bloque** en DentiDesk (verificado: 2132 →
      9:00 sigue ocupada; solo "Hora Cancelada" 2122 la libera). **Decisión del usuario
      (2026-07-08): mantener la etiqueta "Re-agendado" por sobre liberar el horario** — la cita
      vieja queda marcada pero su bloque NO se reabre para otro paciente. Si en el futuro se
      prioriza liberar el espacio, la única vía por API es marcarla "Hora Cancelada" (2122),
      perdiendo la etiqueta de reagenda (el registro del reagendamiento igual vive en la cita
      nueva). Mover/acortar solo es posible arrastrando a mano en la web de DentiDesk.
  - **Reagenda para el día siguiente → "Confirmado por WhatsApp" (2026-07-08):** si el paciente
    reagenda para el próximo día hábil (`scheduling.es_dia_siguiente_habil`, maneja fin de semana:
    viernes → lunes), la cita NUEVA nace directamente en estado "Confirmado por WhatsApp" (32180)
    en vez de "No confirmado" (2120) — viene interactuando por WhatsApp y eligió una hora
    inminente. `dentidesk.crear_cita()` acepta `id_status=` para esto. Aplica a `reservar-reagenda`
    y al fallback `/reservar` con `reagenda_id_agenda` (solo reagenda; una reserva normal para
    mañana sigue naciendo "No confirmado").
  - **Filtro de horario (`scheduling._dentro_horario`):** la agenda online NUNCA ofrece horas en
    o después del cierre (19:30). Si la clínica abre slots "de overflow" en DentiDesk (ej. 20:00
    para arrastrar citas a mano), `getAvailableHours` los devuelve como libres pero este filtro
    los saca de lo ofrecible online (pedido del usuario). Aplica a `horas_disponibles` y
    `horas_disponibles_libre`.
  - **Citas que no se adelantan online (`scheduling.solo_despues_reagenda`, 2026-12-28):** los
    motivos de `motivos_solo_despues` (`scheduling_config.json`: Placa, Instalar Digitrack,
    refinamientos, Explicación Plan…) dependen de un aparato o estudio, así que al reagendar solo
    se ofrecen horas **posteriores a la original**. La regla la hace cumplir `reservar-reagenda`
    (código `solo_despues`); `reagendar-info` avisa y `disponibilidad-reagendar` filtra con
    `despues_de=`. Se edita en el panel → Agenda online (local; hay que publicar). Recepción sí
    puede adelantarlas en DentiDesk.
  - **Regla de almuerzo (`scheduling.restriccion_manana_reagenda`):** una cita de ORTODONCIA de
    60+ min agendada en la mañana (inicio < `corte_pm` 14:00) debe mantenerse en la mañana al
    reagendar (ej. Montaje/Retiro Total/Parcial). Una cita de la tarde SÍ puede pasar a la mañana.
    `reagendar-info` devuelve `solo_manana`; el frontend pasa `solo_am=1` a
    `disponibilidad-reagendar` (filtra horas < corte) y `reservar-reagenda` lo revalida server-side.
  - **Aviso de cita previa en reagenda (fix 2026-07-08):** el aviso "Ya tienes una hora agendada"
    ahora excluye la propia cita que se está reagendando (antes la mostraba, confuso). Requirió
    agregar `id_agenda` a `dentidesk.citas_futuras_paciente()` y filtrar por `reagendaId` en el
    frontend (`irAResumen`).
  - **Duración atípica (createAgenda) — pendiente:** `crear_cita(enviar_duracion=True)` agregaría
    un campo `Duration` al payload de `createAgenda` para replicar una duración atípica en la cita
    NUEVA. Está **DESACTIVADO** (`enviar_duracion=False`) porque el campo no está confirmado en
    `createAgenda` (y en `updateAgenda` se probó que NO existe). Hoy la cita nueva toma la duración
    STANDARD de su IdReason. Verificar el campo en `createAgenda` antes de activar.

### Notas clave
- Ventana de 24h: fuera de ella solo se pueden enviar PLANTILLAS (por eso siempre funcionan,
  incluso para el primer contacto — a diferencia de un mensaje libre).
- El número de prueba solo envía a destinatarios pre-registrados (máx. 5) — el de prueba es
  &lt;CELULAR_PACIENTE_PRUEBA&gt; (celular Alberto).
- El bridge whatsmeow (sección siguiente) queda como herramienta de Claude/MCP, NO como canal de producción.

---

## Llamadas de WhatsApp que nadie puede contestar (`llamadas_perdidas.py`, 2026-09-22)

El número de la clínica (+56 9 3355 8189) vive en la **Cloud API**, no en la app de WhatsApp
Business. Eso es lo que permite automatizar confirmaciones, recordatorios y NPS, pero tiene un
costo que nadie había mirado: **un número en la Cloud API no tiene teléfono donde suene la
llamada**. Contestar de verdad exigiría montar una central por software (SIP/WebRTC) y, sobre
todo, alguien sentado esperando que suene.

Los pacientes igual llamaban. Escuchaban tono, cortaban con un "no contestaron", y **la llamada
no dejaba rastro en ninguna parte**. Esa era la pérdida real: no que no les contestaran, sino
que nadie en la clínica se enteraba de que habían llamado.

### Qué hace ahora, en orden

1. **Rechaza la llamada al tiro** (`wa_cloud.rechazar_llamada` → `POST <PHONE_NUMBER_ID>/calls`
   con `action: reject`). Cortar de inmediato es mejor trato que 30-60 segundos de tono para
   nada, que es lo que pasa si nadie responde el webhook.
2. **Le contesta por escrito** con las dos salidas reales: escribir por el mismo chat, o el
   fijo de la clínica. Saludo por género vía `notify._saludo_nombre`.
3. **Le avisa a recepción por correo**, que es lo único que hace que una persona lo devuelva.

### ⚠️ El botón de llamar NO se puede esconder (verificado contra Meta, 2026-09-22)

La primera versión de esta sección mandaba a WhatsApp Manager → Números → pestaña
**Llamadas** a apagar "Mostrar botones de llamada". **Esa pestaña no existe en esta cuenta**,
y el ajuste tampoco se puede cambiar por API. Lo que se midió preguntando a Meta
(`GET /api/whatsapp/diagnostico-llamadas`):

```
numero:   CONNECTED · quality GREEN · platform CLOUD_API
          messaging_limit_tier: TIER_250
llamadas: status ENABLED · call_icon_visibility NOT_SET
```

**Las llamadas ya vienen ENCENDIDAS** — por eso los pacientes pueden llamar. Pero Meta
documenta que para **configurar** la función hace falta *"un límite de mensajería de 2.000 o
superior"*, y la clínica está en **250**. Por eso:

- La pestaña **Llamadas** no aparece en el Administrador de WhatsApp.
- `POST /<PHONE_NUMBER_ID>/settings` responde **`(#141000) The phone number is not a valid
  Cloud API number`**, que es un error que despista: el número **sí** es válido y está
  conectado; lo que no se puede es tocar esa configuración con este límite.

⚠️ **Ese 141000 ya se persiguió y NO es lo que parece. No volver a gastar despliegues en
estas dos hipótesis, las dos descartadas midiendo:**

1. **No es la versión de Graph.** Se probó v22.0, v23.0 y v24.0: el mismo error en las tres.
   (La separación `VERSION_LLAMADAS` se dejó igual, porque la Calling API sí es más nueva que
   la `v21.0` de los envíos y subir la global tocaría el envío de plantillas.)
2. **No era `messaging_product` en el cuerpo.** Sobraba — `/settings` no lo lleva, a diferencia
   de `/messages` y `/calls` — y se sacó, pero el error es idéntico sin él.

**El límite sube solo** con el uso y la calidad del número (hoy en verde). Cuando la cuenta
llegue a TIER_2000, la pestaña aparece y `POST /api/whatsapp/boton-llamar {"mostrar": false}`
debería funcionar — ya está escrito y probado esperando ese momento.

**Consecuencia para el diseño: la respuesta automática no es un complemento, es TODA la
solución.** No se puede bajar el volumen de llamadas; lo único que se puede hacer es
atenderlas bien. Y la buena noticia es que `calling.status` ya está en `ENABLED`, que es la
condición para que Meta entregue el webhook `calls`.

⚠️ **Hay que suscribir el campo `calls`** en el webhook de la app de Meta (junto a `messages`).
Sin eso el evento nunca llega y este sistema queda mudo sin dar ningún error. Es el mismo tipo
de trampa que la causa #3 de la Fase 6 (la app suscrita a la WABA): todo configurado, nada
pasando.

⚠️ **Si alguna vez se puede apagar, NO apagar la función entera** (`status: DISABLED`): solo
esconder el botón (`call_icon_visibility: DISABLE_ALL`). Meta documenta que esconder el botón
*"no deshabilita la capacidad de un usuario de hacer llamadas no solicitadas"*, así que apagar
la función probablemente corta el webhook y la llamada vuelve a no dejar rastro — el problema
original, pero en silencio. Por eso `mostrar_boton_llamar()` manda **siempre**
`status: ENABLED` junto con la visibilidad, y hay una prueba que lo fija.

### Detalles que tienen su prueba

- **Solo el evento `connect`.** El `terminate` describe la MISMA llamada y llega justo después:
  atenderlo le mandaría el texto dos veces.
- **El que llama sale de `calls[].from`, o de `contacts[].wa_id` si no viene** — y del contacto
  **solo si hay uno**: con varios no se sabe cuál llamó.
- **Ventana anti-repetición de 30 min** (`VENTANA_MINUTOS`). Quien no entiende por qué no le
  contestan llama 2 o 3 veces; se le responde una vez. Las demás **igual se rechazan y se
  registran** — cuánto insistió es la señal de urgencia y no se pierde.
- **`insistio()` es otra cosa que la ventana**: marca que ya había llamado en las últimas 24 h y
  solo cambia el texto del aviso a recepción.
- **Si el rechazo falla, igual contesta y avisa.** Cortar es lo cosmético.
- **Una fecha ilegible en el registro se trata como "hace mucho"**: ante la duda es mejor un
  mensaje de más que dejar a alguien esperando.
- **Texto libre primero, plantilla `conversacion_general` de respaldo.** No está documentado que
  una llamada abra la ventana de 24 h; mismo fallback que `recordatorio_control`.

### `pacientes.buscar_por_telefono()` (nueva)

Una llamada trae **solo el número**: de ahí hay que llegar al nombre (para saludarlo) y al RUT
(para que el evento entre a `clinica.db`). Compara los **últimos 8 dígitos**, porque la base
tiene el teléfono escrito de mil formas (`+56 9 1234 5678`, `912345678`, `12345678`).

⚠️ **Si DOS fichas comparten el teléfono devuelve `None` a propósito** (pasa: madre e hijo,
matrimonios). Saludar con el nombre equivocado es peor que no saludar, y recepción ve el número
igual.

### Por qué NO pasa por `avisos.py` (regla 3)

La regla 3 es para los sistemas que **inician** el contacto. Acá el paciente acaba de llamar a
la clínica: contestarle no es molestarlo, y quedarse mudo con alguien que te está buscando
sería el peor resultado posible. Es el mismo criterio con que ya operan `_confirmar` y
`_agendar_por_whatsapp` en el webhook, que responden libre sin consultar avisos.

### Archivos

```
admin/llamadas_perdidas.py   ← registro (jsonstore), ventana e insistencia. Cero red
admin/test_llamadas.py       ← 20 pruebas, cero red / cero WhatsApp / cero correo
admin/webhook_wa.py          ← rama `calls` + _procesar_llamada()
admin/wa_cloud.py            ← rechazar_llamada() + _post(endpoint=)
admin/notify.py              ← responder_llamada_perdida() + avisar_recepcion_llamada_perdida()
admin/pacientes.py           ← buscar_por_telefono()
admin/clinico.py             ← adaptador `llamada_perdida` (regla 9)
```

Registro en `llamadas_registro.json` (gitignored, disco persistente vía `PATIENT_INDEX_PATH`) —
lleva RUT y teléfono, y este repo es PÚBLICO. **No toca `server.py`**: el endpoint del webhook
ya entrega el payload completo a `webhook_wa.procesar_evento`, así que no hay ruta nueva
(regla 4 no aplica).

**Pendiente:** suscribir el campo `calls` en el webhook de la app de Meta (lo hace el usuario,
no el código) y confirmar en vivo, con una llamada real, que el webhook llega — hasta que eso
ocurra el sistema está probado pero no verificado contra Meta. Esconder el botón de llamar
queda bloqueado por el límite de mensajería (ver arriba); el interruptor ya está escrito. No hay pestaña en el panel para el historial (lo cubre el adaptador de
`clinica.db`).

---

## Mensajes escritos al WhatsApp: aviso a recepción (`mensajes_libres.py`, 2026-10-08)

El webhook descartaba todo lo que no fuera un toque de botón, pero cinco mensajes
automáticos le dicen al paciente "escríbanos por aquí". Lo que escribía no le llegaba a nadie
salvo que alguien mirara la bandeja de Meta Business Suite por iniciativa propia.

- **Correo a recepción** (`notify.avisar_recepcion_mensaje_libre`) con nombre (si el teléfono
  calza con la base; si no, el nombre de perfil marcado "número no registrado"), hora, texto
  y link a la bandeja. Audio/foto/documento salen como "[envió un audio]".
- **El correo espera 5 minutos** (`ESPERA_RESPUESTA_MIN`, pedido del usuario el mismo día:
  avisando al instante llegaba antes de que recepción alcanzara a contestar). Si en ese lapso
  sale un mensaje del número hacia ese paciente que **no mandó este sistema**, el correo no sale.
  Se detecta por el webhook: `statuses` con `status: 'sent'` y `recipient_id` del paciente, o
  ecos (`message_echoes` / `smb_message_echoes`). Lo que manda el propio sistema se reconoce por
  su id (`wa_cloud.es_mensaje_propio`, en memoria). Se usa la hora del aviso de Meta, no la de
  llegada: un `sent` atrasado de una respuesta vieja no despeja mensajes nuevos.
  ⚠️ **Si Meta no avisa de lo que se responde desde la bandeja, el correo sale igual a los 5
  min**: nunca menos aviso que antes. `/api/salud` → `wa_respuestas_detectadas` cuenta las
  detectadas desde el arranque; si recepción contesta y sigue en 0, ese es el caso (y quizás
  falta suscribir `smb_message_echoes` en el webhook de la app de Meta).
- **Anti-inundación:** además, máximo **un correo por teléfono cada 30 min**; lo que llegue
  dentro se acumula y sale junto. `enviar_vencidos()` lo despacha desde
  `_loop_reagenda_pendientes` (cada minuto) y al final de cada evento del webhook. Si el
  correo falla, vuelve a pendientes.
- **Auto-respuesta solo FUERA de horario** (`scheduling_config.json` → `horario`, L-V
  09:00–19:30; feriados cuentan como horario), una por teléfono cada 12 h, texto libre
  (el paciente acaba de abrir la ventana de 24 h). En horario no contesta nada el bot.
- Se ignoran los ecos de la propia clínica y los recibos de entrega/lectura.
- Registro `mensajes_libres.json` (jsonstore, disco persistente, **gitignored**: lleva
  teléfonos y texto), podado a 7 días. Sin adaptador en `clinico.ADAPTADORES` a propósito:
  es un temporizador y metería texto libre de pacientes a la base.
- Pruebas: `test_mensajes_libres.py` (43).

---

## NPS / Encuesta de satisfacción por WhatsApp (2026-07-24)

> 🔧 **Tras la revisión de 2026-07-28:** mismo `admin/avisos.py` compartido que Recaptación
> y Control Dental (regla 3) — `no_molestar` siempre primero, nunca forzable, opt-out
> independiente ("no me manden encuestas" no es "no me avisen de mi control"). Registro en
> `jsonstore.py` (regla 2).

Encuesta de satisfacción automática tras la atención → convierte promotores en **reseñas
de Google que mencionan al doctor tratante** y detecta detractores para seguimiento privado.
Reutiliza toda la infra de WhatsApp Cloud API (misma WABA real, `wa_cloud.py`,
`webhook_wa.py`, webhook con firma). Cerebro sin red en **`admin/nps.py`** (molde
`control_dental.py` + `recaptacion.py`), reutilizable por el futuro bot.

**Flujo:** un barrido (`_procesar_nps` en `server.py`, loop `_loop_nps`) recorre las citas
**atendidas** de ayer/hoy y envía la plantilla **`encuesta_satisfaccion`** unas horas después
(config `horas_despues_atencion`, default 3) dentro de una ventana diurna (`ventana_inicio`/
`ventana_fin`, default 11:00–19:00). Si la atención terminó tarde, el barrido de la mañana
siguiente la toma (mira "ayer") → cumple "al otro día si fue tarde". **Anti-oleada:** la 1ª
corrida solo SIEMBRA (marca como vistas las atendidas de ayer/hoy sin enviar), igual criterio
que `confirmaciones.py` — sin esto, encender el sistema encuestaría a media cartera.

**Elegibilidad del disparo (`nps.clasificar_disparo`, reutiliza `control_dental.clasificar_motivo`):**
- **Hito** (`fin_definitivo`/`fin_fase`: retiro de aparatos, fin de tratamiento) → SIEMPRE.
- **Periódico** (`control`/`inicio_*`: paciente en tratamiento activo de ortodoncia; excluye
  los controles del Dr. Vial, ya excluidos en control_dental) → si `periodico_activo`.

**Guardas (`nps.evaluar`, en orden):** `no_molestar` → `promotor_reciente`
(`silencio_promotor_meses`, default 12) → `enviado_reciente` (`cooldown_meses`, default 6) →
`frecuencia_periodica` (solo disparos no-hito, `frecuencia_meses`, default 6). Decisión del
usuario: promotor 12m / pasivo-detractor 6m (via cooldown).

**Plantilla `encuesta_satisfaccion` (es_CL, Utilidad, PENDIENTE crear/aprobar en la WABA real):**
`{{1}}=nombre {{2}}=cuando ('hoy'/'ayer', lo calcula el server según si el envío cae el mismo
día o al siguiente) {{3}}=doctor` (doctor SIN título: la plantilla ya dice "el Dr."; `wa_cloud.
nombre_doctor_sin_titulo` lo normaliza), 3 botones quick-reply `Excelente` / `Buena` /
`Puede mejorar` (SIN emoji — Meta no los permite en botones de plantilla; sí en el cuerpo). Tono personal, **sin nombrar la clínica en el cuerpo** (WhatsApp ya muestra
de quién es). Cuerpo (~92 crudo, bajo el límite de ~180): *"Hola {{1}} 😊 Gracias por venir
{{2}} a su cita con el Dr. {{3}}. ¿Cómo estuvo su experiencia?"*. ⚠️ Asume doctor HOMBRE (los 4
especialistas lo son); una profesional mujer requeriría resolver "el Dr."/"la Dra." aparte (el
género no se infiere del nombre). Payload de botones
`nps:{id_agenda}:{fecha}` (mismo formato que recordatorios → `webhook_wa` lo parsea con
`split(':')`). Mientras Meta la aprueba, **fallback a `conversacion_general`** (patrón de
`enviar_recordatorio_control`) — el sistema arranca apagado igual.

**Webhook (`webhook_wa._nps`, rama `tipo=='nps'`):** el toque abre la ventana de 24h → todas
las respuestas van como **texto libre** (no plantilla):
- **Excelente → promotor:** agradece + link de reseña (`review_url`) + **frase sugerida con el
  nombre del doctor lista para copiar**. Un GBP = un solo link; Google no separa reseñas por
  profesional → el nombre debe ir en el TEXTO del paciente. Link real:
  `https://g.page/r/CfYPKRCc7nsxEBM/review`.
- **Buena → pasivo:** agradece. SIN reseña.
- **Puede mejorar → detractor:** empatía + `notify.avisar_recepcion_detractor` (email
  inmediato). SIN reseña.

**Control manual desde el F2 (`/api/asistente/nps-override`, sección "🌟 NPS / Satisfacción"
en `dentidesk-assistant/content.js`):** dos botones sobre la cita abierta:
- **👎 No Enviar:** bloquea esa cita (el barrido nunca le manda — override `no_enviar`).
- **👍 Enviar:** fuerza esa cita: se envía tras el tiempo planificado aunque el automático no
  la tomaría (motivo no-hito, cooldown). Respeta `no_molestar` y el timing; salta la
  elegibilidad por tipo y el cooldown. El endpoint resuelve la cita FRESCA de DentiDesk
  (`info_cita`) y guarda telefono/nombre/doctor/hora/duración porque la cita puede caer fuera
  de la ventana ayer/hoy del barrido para cuando llegue la hora real (se procesa en la **Fase 1**
  de `_procesar_nps`, directo del registro, no del scan). El automático sigue activo en paralelo.

**NPS = %promotores − %detractores** con **Buena=pasivo** (estándar de 3 puntos; toggle
`nps_buena_es` por si se quiere contar Buena como detractor). Se muestra igual el reparto crudo.

**Panel → pestaña "Satisfacción"** (patrón remoto, `stats_url`/`stats_token`): estado, config,
estadísticas (NPS, reparto + tasa de respuesta, reseñas/mes vs baseline, rating 90d vs
baseline, mediana atención→respuesta), **entrada manual mensual** de métricas de Google
(no hay API de reviews en el proyecto; baseline = promedio de los 3 meses previos a automatizar)
y las 3 listas de pacientes por categoría. Nota honesta en el panel: el tiempo real hasta que
la reseña *aparece en Google* no es atribuible por paciente (Google no expone la identidad del
reseñador) → se muestra el tiempo hasta que el paciente RESPONDE la encuesta.

**Endpoints** (`server.py`, ADMIN_TOKEN): `GET/POST /api/nps/config`, `GET /api/nps/resumen`
(`{ok, resumen:{...}}`), `GET /api/nps/pacientes?categoria=`, `GET /api/nps/historial`,
`POST /api/nps/run` (prueba manual, respeta el registro, no exige `activo`),
`POST /api/nps/no-molestar`, `POST /api/nps/metrica-mensual`, `POST /api/nps/baseline`,
`POST /api/asistente/nps-override` (F2). Config/registro en `nps_config.json`/`nps_registro.json`
(gitignored, disco persistente vía `PATIENT_INDEX_PATH`).

**Pendientes para encender:** (1) crear y aprobar `encuesta_satisfaccion` en la WABA real con
el tono nuevo; (2) cargar el baseline (reseñas/mes + rating de los 3 meses previos) en el panel;
(3) revisar defaults y poner `activo:true`. Probado end-to-end en mock (clasificación, guardas,
overrides, webhook 3 botones, barrido con siembra + envío periódico + override enviar + bloqueo
no_enviar). ⚠️ La sección del F2 se agregó en este `content.js`; sincronizar con el otro PC donde
se desarrolla la extensión (ver memoria `asistente-f2-dentidesk`).

---

## PSQ — Cuestionario de Sueño Pediátrico (2026-08-17)

Página pública (`/psq`, sin sesión, mismo patrón que `/consentimiento`) donde el
apoderado responde el **PSQ-CL**: la versión chilena validada del Pediatric Sleep
Questionnaire — escala de Trastornos Respiratorios del Sueño (Bertrán K, Deck B,
Vargas MP, et al. *Andes pediatr.* 2024;95(4):415-422, DOI
10.32641/andespediatr.v95i4.5030). Al enviarlo, el backend calcula el puntaje y le
manda el resultado por email al doctor que **atendió por última vez** al paciente.

**El instrumento (22 ítems, 3 secciones, texto exacto en `admin/psq.py` → `PREGUNTAS`):**
- **Noche + día** (9 + 7 = 16 ítems, respuesta Sí/No/No sé): ronquido, pausas
  respiratorias, respiración bucal, somnolencia diurna, dolor de cabeza matutino,
  crecimiento, sobrepeso.
- **Conducta** (6 ítems, respuesta Nunca/Algunas veces/Muchas veces/Casi siempre):
  ítems tipo hiperactividad/inatención (subescala C del PSQ original de Chervin).

**Puntaje (`psq.calcular_riesgo`):** positivas / contestadas. `no_se` NO cuenta en el
denominador (la sección de conducta no tiene esa opción, siempre cuenta). En la
sección de conducta, "muchas veces" y "casi siempre" cuentan como POSITIVO (convención
del PSQ original de Chervin et al. 2000 para la subescala de hiperactividad) — "nunca"
y "algunas veces" no. **Corte: 0,227** — el que determinó el estudio chileno (PSQ-CL)
por curva ROC (sensibilidad 73%, especificidad 78%), más sensible que el 0,33 del
instrumento original en inglés. Un puntaje MAYOR al corte = riesgo alto.

⚠️ **Es una herramienta de screening, no diagnóstica** — el email al doctor lo deja
explícito. Al paciente NO se le muestra el puntaje (solo un "gracias, lo revisaremos");
mostrarle un resultado clínico sin contexto a un apoderado invita a autodiagnóstico.

**A quién le llega el resultado (`psq.resolver_destinatario`):** el doctor que atendió
por última vez al paciente, vía `dentidesk.doctor_de_paciente(rut, hoy, cfg,
dias_atras=120)` — la misma función que usa el auto-envío de seguros (ver
"Seguros Complementarios"). Si no se puede determinar el doctor, o se determina pero no
tiene email configurado, el correo cae a **recepcion@ortodonciarichard.cl** (decisión
explícita del usuario: nunca se adivina un doctor). El email de cada doctor vive en una
variable de entorno **`EMAIL_<DOC_KEY>`** (ej. `EMAIL_ALBERTO`) — nombre genérico
A PROPÓSITO (no `PSQ_EMAIL_*`, decisión del usuario 2026-08-18): así otras funciones
futuras que necesiten el email de un doctor reusan la misma variable en vez de
duplicarla. Nunca en el repo (es público). ⏳ **Pendiente: setear estas env vars en
Render** — mientras no estén, todo cae a recepción (que sigue siendo un resultado útil,
no un fallo silencioso).

**Por qué corre en un hilo aparte:** `doctor_de_paciente` barre `getAgendaDay` día por
día HACIA ATRÁS hasta encontrar una cita del RUT (sin paralelizar, a diferencia de
`citas_futuras_paciente`) — con `dias_atras=120` puede ser lento. El endpoint
`/api/psq/enviar` guarda la respuesta al tiro (estado `pendiente`) y devuelve `200` al
paciente de inmediato; un hilo en segundo plano (`server._procesar_psq`) resuelve el
doctor y manda el correo, actualizando el registro a `enviado`/`error`. El paciente
nunca espera ese barrido.

**Archivos:**
```
admin/psq.py    ← preguntas, scoring, resolución doctor→email, registro (jsonstore)
admin/psq.html  ← página pública del formulario (vanilla JS, sin dependencias)
admin/server.py ← GET /psq (página), POST /api/psq/enviar (público, rate limit 10/min),
                   GET /api/psq/historial (ADMIN_TOKEN)
```
Registro en `psq_registro.json` (gitignored, disco persistente vía `PATIENT_INDEX_PATH`
— RUT + respuestas son datos clínicos de un menor, nunca a git).

**Pruebas:** `admin/test_psq.py` (22, cero red: scoring, validación, corte 0,227,
resolución del destinatario con `dentidesk.doctor_de_paciente` mockeado).

**Pendiente:** setear `EMAIL_<DOCTOR>` en Render para los 4 doctores; no hay pestaña
en el panel para ver el historial (solo el endpoint `/api/psq/historial`); decidir si se
enlaza `/psq` desde algún flujo (F2, confirmación de cita) o queda como link que la
clínica comparte a mano — hoy es standalone, igual que `/consentimiento` antes del F2.

---

## Informe de evaluación — el papel que el paciente se lleva (2026-08-20)

El paciente pagaba $50.000 por su primera consulta y el único producto físico que se
llevaba era el **presupuesto**. Todo el acto profesional —el examen, el análisis facial,
el juicio del especialista— se entregaba hablando, y de lo hablado se retiene cerca de la
mitad. La lectura que quedaba era *"me cobraron para decirme que hay que tomar más
exámenes"*. Este sistema convierte esa conversación en **tres hojas impresas con la firma
del doctor**, que recepción entrega junto con el presupuesto.

El molde es el **After-Visit Summary** de la medicina general (estándar en atención
primaria en EE.UU. desde *Meaningful Use*): mejora comprensión, recuerdo y satisfacción,
con una condición dura — que sea **fiel a esa consulta y sin jerga**. Un formulario
genérico se nota y resta. La otra palanca del mercado estadounidense (consulta gratis +
cobro fuerte en registros) se descartó explícitamente; la tercera (simulación chairside
tipo iTero) existe en el Medit i700w pero **no se imprime por ahora**.

### Las tres hojas

1. **Informe de evaluación** — motivo de consulta *en las palabras del paciente* ·
   "Evaluación realizada" (el bloque que hace visible el trabajo invisible; cero clics) ·
   mediciones del escaneo con percentil y **curva de crecimiento estilo OMS** · hallazgos
   con su relevancia clínica · impresión diagnóstica inicial · plan de acción · qué aporta
   el Estudio Integral (máximo 4 líneas, **sin montos**) · firma y timbre.
2. **Tamizaje de vía aérea y sueño** — siempre, diga lo que diga el resultado.
3. **Orden de exámenes complementarios** — solo imágenes y exámenes dentales.

### Reglas de redacción que no se negocian

- Nunca "diagnóstico" a secas para lo del día 1: es **impresión diagnóstica inicial**.
- El bloque del Estudio va **siempre después** de los hallazgos. Si el documento se siente
  comercial, fracasó completo.
- **Al que se le dice "no requiere tratamiento" NO se le ofrece el Estudio**
  (`que_aporta_estudio` viene vacío). Es el paciente que hoy se va peor —pagó por una buena
  noticia y se fue con las manos vacías—; para él esta hoja es el producto completo.
- ⚠️ **Los textos de `informe_pc.py` se imprimen con la firma del doctor.** No son copy:
  cambiar una frase cambia lo que un profesional afirma por escrito ante un paciente.

### Evaluación transversal — `admin/transversal.py`

Normativa de **Bishara SE et al., *Am J Orthod Dentofacial Orthop.* 1997;111(4):401-9**
(Tablas I y II), transcrita a `transversal_normas.json` (48 filas, verificadas una a una
contra la planilla del usuario). Curva estilo OMS: **P3 y P97 rojas, P15 y P85 amarillas,
P50 central**; percentil = Φ(z) asumiendo normalidad (decisión del usuario 2026-08-20).

⚠️ **Tres cosas que hay que respetar si se toca:**

1. **La curva es UNA sola y atraviesa el recambio.** Bishara mide sobre el diente que el
   paciente *tiene* a cada edad: los molares de 3 y 5 años son los segundos temporales y
   desde los 8 son los primeros permanentes; los caninos de 3, 5 y 8 son temporales y desde
   los 13 permanentes. **Las figuras 4 y 5 del paper trazan una sola línea de 3 a 45 años**
   atravesando ese cambio, y acá se hace igual.
   > 🔧 **Corregido el 2026-08-20 (mismo día).** La primera versión partía la curva en dos
   > tramos y dejaba al niño de 6-7 años **sin referencia de intermolar** — justo el paciente
   > pediátrico más frecuente. Fue un error de lectura de la fuente: el salto de 43,5 a 51,0
   > mm entre los 5 y los 8 **es parte de la curva publicada**, no una discontinuidad que
   > haya que evitar. `transversal.en_recambio()` marca esas edades para poder decir al pie
   > que ahí el ascenso refleja el recambio además del crecimiento, pero **no parte nada**.
   > El campo `tramo` de la tabla quedó solo como registro de qué diente se midió: se sigue
   > aceptando en las llamadas y **no afecta el cálculo**. Por lo mismo, el histórico del
   > paciente **tampoco se filtra** por diente: su trayectoria tiene que cruzar el recambio
   > igual que la referencia.
2. **El punto que se mide en Medit tiene que ser el de Bishara** (cúspide MV). La lámina
   del FAIREST usa la **mesiolingual**, que está ~15 mm más adentro. Medir uno e
   interpretarlo con la escala del otro da un número que se ve razonable y está
   completamente equivocado.
3. **Interpolación monótona (PCHIP), no un spline cualquiera.** Un Catmull-Rom puede hacer
   overshoot y dibujar un valle donde el ancho solo crece. En un gráfico que el paciente se
   lleva a la casa, eso es un error que nadie nota y que igual está mal.

Se declara en la hoja: la cita, el **n de la muestra** (15 hombres y 15 mujeres del Iowa
Facial Growth Study, de 3 a 45 años), el supuesto de normalidad y que los valores entre
edades medidas son interpolados. Los datos de preerupción (6 sem, 1 y 2 años) **se
descartaron**: usan puntos del reborde alveolar, no dientes.

⚠️ **Celda sospechosa:** intermolar mandibular femenino a los 3 años trae **DE = 6,2 mm**
en la Tabla II, tres veces la de sus vecinas. Casi seguro es un error de imprenta del
paper. Se transcribió fiel a la fuente y el módulo la marca (`sospechoso`), pero con esa DE
la banda queda absurdamente ancha.

> 💡 **Oportunidad anotada:** con el escáner y miles de pacientes, aplicando los criterios
> de inclusión de Bishara (Clase I, sin tratamiento previo) se podría construir una
> **normativa chilena propia con n de tres dígitos**. Hoy no existe. Se buscó un reemplazo
> moderno y no lo hay: Riolo/Moyers (Michigan) son estándares *cefalométricos*, no anchos de
> arcada, y lo demás son transversales por población con rango etario angosto. El chileno de
> Contulmo (Harnisch et al., *J Oral Res* 2013, n=48, 6-8 años) coincide con Bishara
> (51,9 ± 3,1 vs 51,0 ± 3,0 mm), lo que respalda usarlo acá.

### Tamizaje de sueño — dónde está la línea

La **AAO** (white paper actualizado en marzo de 2026) y *Progress in Orthodontics*
recomiendan **STOP-BANG en adultos** y el **PSQ en niños** (el PSQ-CL chileno validado ya
vivía en `admin/psq.py`, corte 0,227). El **FAIREST-6 / 6+4** (Oh JS et al., *Pediatr Dent*
2021;43(4):262-272) aporta el examen clínico estructurado y **ya incorpora** la valoración
amigdalina (ítem 3) y la posición lingual de Friedman (ítem 9): por eso **no se agregan
Brodsky ni Mallampati como escalas sueltas** — sería medir lo mismo dos veces.

⚠️ **Lo que NO se puede hacer, y está impedido en el código:**
- **No existe un "STOP-BANG pediátrico".** El instrumento pediátrico es el PSQ.
- **No se suma un puntaje único** de anchos + cuestionario. El white paper 2026 es
  explícito: la imagen craneofacial no tiene valor de tamizaje confiable para trastornos
  del sueño. Cada instrumento informa su propio puntaje.
- **No se recomienda expansión palatina por apnea** (la AAO lo lista entre lo que el
  ortodoncista no debe hacer, por evidencia insuficiente). `fairest.FRASES_PROHIBIDAS` +
  `frases_prohibidas_en()` (comparación **sin tildes**) vigilan todo lo que se imprime, y
  hay una prueba que recorre el documento completo.
- Un ítem **sin registrar no es un ítem negativo**: se informa aparte. En STOP-BANG, un
  puntaje incompleto es un **piso**, y la hoja lo dice.

**El ítem 6 (paladar estrecho) se puntúa distinto a la lámina, a propósito:** positivo bajo
el **percentil 15** de la evaluación transversal de Bishara, no con la guía mesiolingual del
instrumento (decisión del usuario 2026-08-20). Es más reproducible que el ojo del
examinador —el ítem impreso es un sí/no clínico y la tabla de milímetros es solo una ayuda
sugerida—, pero es una **operacionalización propia**: las características operativas
publicadas del FAIREST-6 se midieron con el criterio original. Por eso la hoja lo declara
(`item6_criterio`). Precedencia: intermolar maxilar → intercanino maxilar (para el niño de
6-7 años) → sin registrar.

⚠️ **Dos umbrales que la lámina no imprime** y quedaron como constantes con nombre, con las
convenciones de la literatura: `FTP_POSITIVO_DESDE = 3` (Friedman III-IV) y
`ALETEO_POSITIVO_ES_BANDERA = True`. Confirmados por el usuario 2026-08-20.

La banda de riesgo **siempre sale del FAIREST-6** (0-1 normal · 2-3 leve · 4-5 moderado ·
6 severo). La lámina de adultos no publica bandas para el total de 10, así que los 4 ítems
extra se informan como conteo y no se inventa una escala.

### Formato carta y dónde corta cada hoja (2026-08-20)

**Carta (21,59 × 27,94 cm), no A4** — `@page { size: letter }` y `.hoja` del mismo ancho.
Área útil con márgenes de **1,1 × 1,5 cm: 25,74 cm de alto** (era 1,3 cm hasta el
2026-08-25; ver el arreglo del pie huérfano más abajo).

El documento son **cuatro hojas**, y el corte NO es arbitrario: se midió el alto real de cada
bloque en el navegador. La sección de Mediciones sola ocupaba **25,5 cm** — una página carta
completa —, así que dejarla dentro del informe partía el documento por la mitad de un
gráfico. Va en su propia hoja, con encabezado propio (por si las hojas se separan) y **sin
firma**, porque es el anexo del informe, que ya va firmado.

| Hoja | Contenido | Ocupación (caso típico / peor caso) |
|---|---|---|
| 1 · Informe de evaluación | motivo, evaluación realizada, hallazgos, impresión diagnóstica, plan de acción, qué aporta el Estudio, firma | 94% / se extiende a 2 páginas con muchos hallazgos |
| 2 · Mediciones | tabla clínica, reglas de oclusión, curvas de arcada | 105% → **95%** tras ajustar |
| 3 · Tamizaje | cuestionario + FAIREST | 55% niño · 61% adulto |
| 4 · Orden de exámenes | lo solicitado | 36% · 49% con las 9 órdenes |

Para que la hoja de mediciones cupiera se bajó el alto de las curvas (`curva_svg(alto=198)`)
y de las reglas (`regla_oclusion_svg(alto=84)`), y "Evaluación realizada" pasó a dos columnas.
**Si se tocan esos altos, hay que volver a medir**: la hoja 2 iba al 105% antes del ajuste.

⚠️ **La hoja 1 crece con los hallazgos.** Con los 24 marcados llega al 176% (dos páginas), y
está bien: es un caso complejo y el informe es largo. Lo que no puede pasar es que corte por
la mitad de algo, así que las reglas de impresión son: `.firma`, `.regla`, `figure`, `.hall` y
los `li` **no se parten**, un `h2` **no queda solo al pie**, y la sección de hallazgos **sí**
se puede partir (es una lista: corta limpio entre un hallazgo y otro).

**El logo va en la cabecera de las cuatro hojas** (`admin/logo_informe.png`, 356×190 px,
32 KB: el `images/logo.jpg` del sitio recortado y reducido). Reemplaza a la línea de texto
con el nombre de la clínica, que era su sustituto.
⚠️ Se sirve como **archivo** (`GET /informe-pc/logo.png`, público) y NO como fondo CSS ni
como data URI. Como fondo, **Chrome no lo imprime** salvo que el usuario marque "gráficos de
fondo" en el diálogo, y el logo no puede depender de que alguien se acuerde. Como data URI
repetiría 40 KB en cada una de las cuatro hojas.

**El pie de la hoja 1 ya no lleva la cita de Bishara ni la nota de la muestra** (decisión del
usuario 2026-08-20). `transversal.CITA` y `NOTA_MUESTRA` siguen existiendo y viajando en el
documento por si alguna versión las quiere, pero no se imprimen. Queda una sola mención de la
fuente en el papel: la línea del ítem 6 en la hoja del tamizaje, que explica el criterio.

#### El pie se iba solo a una segunda página (2026-08-25)

Un informe corto —4 hallazgos, sin órdenes— salía **en dos páginas, y la segunda llevaba
únicamente la línea legal del pie**. Medido con las reglas de `@media print` aplicadas y el
ancho real del área imprimible: la hoja 1 daba **25,8 cm contra 25,34 útiles**. Se pasaba
**por 4,6 mm**, y lo único que no cabía era el pie.

Tres cambios, ninguno toca tamaños de letra (el papel lo lee un paciente, muchas veces sin
lentes a mano):

- `@page` de **1,3 → 1,1 cm** de margen vertical: +0,4 cm útiles.
- Menos aire entre secciones al imprimir (`section` 13 → 11 px), y márgenes de firma y pie
  algo más cortos.
- ⚠️ **`.firma { break-after: avoid }`** — el pie **nunca** puede quedar solo en una página:
  una hoja con una sola línea de letra chica se lee como un error de impresión, no como un
  informe largo. Si no cabe, se va junto con la firma; y si tampoco cabe la firma, la página
  siguiente lleva hallazgos + firma + pie, que sí se entiende.

El informe que lo destapó quedó en **25,1 cm (97 %)**. Sigue apretado: **la hoja 1 crece con
los hallazgos y pasarse a dos páginas es parte del diseño** — lo que se arregló es que, al
pasarse, no quede una página huérfana.

⚠️ **Al medir, dos cosas invalidan el resultado:** medir con el `min-height` de pantalla (la
hoja simulada mide 27,94 cm y el pie va `position:absolute`, que en impresión pasa a
`static`), y medir con la ventana angosta — el texto reflowea y la altura se dispara. Hay que
aplicar las reglas de `@media print` y forzar el ancho del área imprimible (**18,59 cm**).

### Impresión: sin agente, sin PDF

Se imprime con el **navegador** (`window.print()` sobre HTML con `@media print`). NO se usa
`print_agent.py`: esa cola está amarrada a productos y a la etiquetadora térmica, y meter un
documento ahí agrega una pieza que puede fallar en la mañana con el paciente esperando.

Flujo físico: el Dr. guarda en el box → aparece en `/informe-pc?modo=recepcion` como
**pendiente de imprimir**, con las órdenes ya resueltas a texto → la secretaria imprime y
entrega junto al presupuesto.

⚠️ **"Imprimir" y "marcar como impreso" son dos botones distintos, a propósito.** El
navegador no distingue "imprimió" de "canceló el diálogo" (`afterprint` dispara en ambos):
marcar automáticamente dejaría a recepción creyendo que entregó un informe que nunca salió
de la impresora. Lo marca una persona, igual que el "Ya lo subí" de consentimientos.

Se guarda el **JSON estructurado**, no el HTML: el documento se re-renderiza cuando sea.

### Archivos y endpoints

```
admin/transversal.py + transversal_normas.json  ← percentiles y curva (reutilizable)
admin/fairest.py                                 ← FAIREST-6 y 6+4 + frases prohibidas
admin/stopbang.py                                ← STOP-BANG adultos
admin/informe_pc.py                              ← catálogos, registro y armado del documento
admin/informe_pc.html                            ← captura (box) + ?modo=recepcion + impresión
admin/logo_informe.png                           ← logo de la cabecera (recorte del logo del sitio)
admin/informe_pc_imagenes/                       ← fotos anexadas (gitignored, disco persistente)
dentidesk-assistant/content.js                   ← botón "📄 Informe de primera consulta"
```

Endpoints (`server.py`, bloque "INFORME DE PRIMERA CONSULTA"), todos con `ADMIN_TOKEN`
salvo `GET /informe-pc`, que sirve la página y pide la clave al cargar (criterio de
`/seguro`): `/api/informe-pc/catalogo|precarga|percentil|guardar|pendientes|documento|
marcar-impreso|buscar|previos|progreso`. `precarga` acepta `&fecha=` (la edad a esa
fecha) y `catalogo` devuelve el `hoy` de Chile.

El botón del F2 **solo aparece cuando el motivo de la cita es Primera Consulta**, y abre la
página con el paciente en la query string — **sin token en la URL** (quedan en el
historial), mismo patrón que `abrirSeguro()`.

`psq.ultimo_por_rut()` (nuevo) muestra el PSQ que el apoderado ya respondió en `/psq` en vez
de repetir 22 preguntas en el box. Si nunca lo respondió, **la hoja lo dice** — no se asume
"sin riesgo" a partir de un cuestionario en blanco.

`scheduling_config.json` ganó `registro_prestador` y `titulo_impreso` por doctor (dato
público del Registro Nacional de Prestadores, ya estaba en el schema de `index.html`).

### Privacidad

`informe_pc_registro.json` guarda hallazgos clínicos, mediciones, tamizaje y órdenes con
RUT → disco persistente (`PATIENT_INDEX_PATH`), **gitignored**, nunca al log. La tabla
normativa **sí** va versionada (datos publicados, con su cita).

### Línea base antes de encender (medida el 2026-08-20)

`ortodonciarichard-analytics/scripts/analisis_conversion_pc.py` sobre el parquet histórico:
**39,2 % de las primeras consultas llegan al estudio dentro de 90 días** (535 de 1.365), y
la métrica lleva **cinco años plana** (41,4 · 37,7 · 36,0 · 42,8 · 39,4 %). Mediana de
**14 días** hasta el primer paso de avance; 109 de los 535 avanzaron el mismo día. Por
doctor: Rodrigo 42,7 % · Alberto 41,6 % · Octavio 34,5 % · Vial 8,7 % (n=23).

⚠️ **Es un piso, no un valor exacto:** el 17 % de las atenciones del archivo no tiene motivo
registrado (techo 43,6 %), y 420 pacientes con "Explicación Plan Tratamiento" nunca tienen
una fila de "Primera Consulta" — el denominador subcuenta puntos de entrada.

⚠️ **Los motivos de la API de DentiDesk NO existen en el export histórico.** Usar la lista
literal de `seguimiento_pc.py` daría 1,9 % en vez de 39,2 %. El script mapea los
equivalentes reales y los imprime para auditoría.

### Segunda vuelta de mejoras (mismo día, tras probarlo)

- **Se genera en cualquier cita, no solo en la primera consulta.** El botón del F2 ya no
  filtra por motivo. El documento pasó a llamarse **"Informe de evaluación"**: poner
  "Primera Consulta" en el papel de un control sería falso. Los módulos siguen llamándose
  `informe_pc` (renombrarlos costaba más de lo que aclaraba).
- **Seguimiento en las curvas.** Desde el segundo informe, las mediciones anteriores del
  paciente se dibujan como puntos huecos unidos por una **línea de 1 px** — más delgada que
  los puntos a propósito, para que la vista siga las mediciones y no el trazo. La actual va
  rellena y más grande. Lo resuelve `informe_pc.mediciones_previas()`.
  **No se filtra por el diente medido** (ver la corrección del punto 1 más arriba): la
  trayectoria atraviesa el recambio igual que la referencia. Sí descarta informes sin edad:
  un punto sin eje X no se puede dibujar.
- **El eje X ya no se adapta al punto:** siempre parte en 3. Pediátrico llega a 18, adulto a
  45, y **un paciente que empezó de niño pero ya tiene un control pasados los 18 se grafica
  3-45**, para que toda su historia entre en el mismo gráfico.
- **Las mediciones transversales se ingresan como tabla** — filas Maxilar / Mandíbula,
  columnas Caninos / Molares.
- **La línea media ahora dice hacia qué lado** se desvía. Sin lado no se inventa uno.
- **Relación molar y canina POR LADO, en la escala de cúspides de Angle.** Ver la sección
  siguiente: es lo que más se rehízo.
- **Los anchos transversales ya NO se repiten como números en la tabla impresa**: van solo
  como gráfico. El punto sobre la banda dice más que el milímetro suelto, y tenerlo en los
  dos lados hacía que compitieran por la atención.

### Relación molar y canina: la escala de Angle (investigada 2026-08-20)

La primera versión inventaba una escala de cinco valores. Se investigó cómo se registra de
verdad y se rehízo. Lo que se encontró:

- **La unidad es la CÚSPIDE**, y la desviación desde Clase I se indica en fracciones del
  ancho de una corona de premolar. Los escalones: ¼ · ½ · ¾ · cúspide completa · más de
  completa (esto último ya en mm).
- **El escalón de media cúspide es el único con respaldo formal**, y aparece en los tres
  índices: el **ABO Discrepancy Index** puntúa **por lado** (0 pts Clase I · 2 pts cúspide a
  cúspide · 4 pts clase completa · +1 pt por cada mm que exceda), el **PAR** lo llama
  *"half a unit (cusp to cusp)"* y el **ICON** usa el mismo corte.
  ⚠️ **Los cuartos (¼ y ¾) son vocabulario clínico legítimo pero NO están en ningún índice
  validado y no hay datos de reproducibilidad entre examinadores para ellos.** Por eso la
  regla impresa **solo rotula** Clase I, cúspide a cúspide y clase completa: los cuartos se
  ven como marca y no se nombran, para no aparentar una precisión que no existe.
- **"Subdivisión" es la nomenclatura canónica de Angle** para un lado Clase I y el otro no,
  y nombra el lado que NO es Clase I. Representa cerca de la mitad de las Clase II. Por eso
  `frase_relacion()` la **deriva sola** del registro por lado: *"Clase II completa subdivisión
  derecha"*. Que salga sola es la prueba de que guardar cada lado por separado es lo correcto
  — la asimetría es clasificatoria, no un detalle.
- **"No registrable" (pieza ausente o no erupcionada) es un valor distinto de Clase I.** Se
  imprime como tal y no dibuja marca en la regla.
- **No se ofrece "super Clase I"**: hay desacuerdo publicado sobre si es categoría propia o
  Clase III leve, y la escala ya lo cubre como Clase III ¼.
- **Un solo selector por sitio, no dos campos.** Separar clase y magnitud permite
  combinaciones inválidas (Clase I + media cúspide) y duplica los clics: son 4 sitios.
- **No hay estándar de software que imitar.** El único manual público que se pudo verificar
  (Dentrix Ascend) demuestra que la industria **delega la escala en el usuario**: sus campos
  de diagnóstico son plantillas que cada clínica arma. De Dolphin, Ortho2 Edge, OrthoTrac y
  el formulario de ClinCheck no hay documentación pública accesible. La referencia
  reconocible viene del ABO y del vocabulario de Angle, no de un software.

Se guarda en **cuartos de cúspide como entero** (`RELACIONES`, −5 a +5; 0 = Clase I,
±4 = clase completa), que es justo lo que la regla gráfica necesita y hace trivial derivar la
frase canónica.

**Fuentes:** [ABO Discrepancy Index (04/2016)](https://americanboardortho.com/media/ktwbnndr/discrepancy_index_scoring_system.pdf) ·
[ABO Class II Molar Relationships](https://www.americanboardortho.com/orthodontists/become-certified/clinical-exam/mail-in-cre-submission-procedure/case-record-preparation/class-ii-molar-relationships/) ·
[PAR, componente antero-posterior (Acta Medica 2006;49(4):203-207)](https://actamedica.lfhk.cuni.cz/media/pdf/18059694.2017.133.pdf) ·
[Modified Angle's Classification for Primary Dentition (PMC5754984)](https://pmc.ncbi.nlm.nih.gov/articles/PMC5754984/) ·
[Dentrix Ascend — Ortho Tab](https://learn.dentrixascend.com/ortho-tab/) El informe imprime **la frase y la regla**: la frase es la que el ortodoncista
reconoce al instante, la regla es la que muestra la magnitud sin leer.

### El tamizaje se llena como la lámina (2026-08-20)

Los ítems del FAIREST estaban repartidos entre casillas sueltas y desplegables. Ahora es una
**tabla numerada 1-6 (y 7-10 en adultos)** en el mismo orden de la lámina oficial, cada ítem
con su control a la derecha, y el **ítem 6 se muestra calculado** (no se marca).

⚠️ **Tres estados, no dos.** Cada ítem se responde *No* / *Sí* / **nada**, y "nada" significa
no evaluado. Con casillas era imposible: una casilla sin marcar se guardaba como "No", así
que el `sin_registrar` que los módulos distinguen con cuidado **nunca podía ocurrir desde el
formulario** — el papel afirmaba que se evaluaron ítems que nadie miró. El botón
**"Marcar los no evaluados como normales"** da la velocidad sin sacrificar eso, y no pisa lo
que ya se respondió.

El **puntaje se muestra en vivo** y lo calcula el backend
(`POST /api/informe-pc/tamizaje` → `informe_pc.puntuar_tamizaje`), no el JavaScript: repetir
los umbrales del FAIREST en el navegador es exactamente cómo el formulario y el papel firmado
terminan mostrando números distintos.

> 🐛 **Los botones Sí/No del STOP-BANG no respondían al clic (arreglado el 2026-09-15).**
> Se dibujaban perfectos y no pasaba nada: `pintarTamizaje()` enganchaba los listeners con
> `$('#fairestBox').querySelectorAll('.tri button')`, pero los cuatro ítems del cuestionario
> los pinta `pintarCuestionario()` dentro de **`#cuestBox`**, que es otro contenedor — y
> además corría *después* del enganche. `aplicarTri()` tenía el mismo alcance, así que una
> respuesta llegada por el QR tampoco se pintaba. Ahora `cajasTamizaje()` recorre los dos y
> `pintarCuestionario()` va antes. **Si se agrega una tercera caja con controles `.tri`, va
> en esa lista.**
>
> De paso: la carga de un informe guardado copiaba a `FAI` **todas** las claves de `stopbang`
> salvo una lista de exclusiones, así que cada clave nueva del registro se colaba como si
> fuera una respuesta. Ahora hay una lista blanca, `SB_PREGUNTAS`, con las cuatro que de
> verdad se preguntan.

⚠️ **El formulario crece:** con los campos nuevos quedó en ~2 pantallas de alto. La regla
original ("una pantalla sin scroll") no se cumple; se prefirió eso antes que esconder
secciones detrás de desplegables, porque en un flujo de dos minutos un clic cuesta más que
una rodada de scroll.

### Editar, imágenes y firma automática (2026-08-21)

**Editar.** `/informe-pc?id=<id>` reabre un informe guardado con el formulario ya poblado, y
en recepción hay un botón **Editar** junto a Ver e Imprimir. `GET /api/informe-pc/obtener`
devuelve el informe CRUDO — distinto de `/documento`, que lo entrega ya armado para imprimir
y con eso no se puede repoblar un formulario de casillas.

⚠️ **Editar algo YA impreso lo marca `editado_tras_imprimir`** y recepción lo ve en rojo
("editado después: reimprimir"). El papel que tiene el paciente quedó desactualizado y
alguien tiene que enterarse sin depender de acordarse. La marca de `impreso` **no se borra**:
que pasó por la impresora es un hecho.

⚠️ **El contexto de la cita vive en `CTX`, no en la query string.** El `doctor` y el
`id_agenda` llegan por URL cuando el informe nace desde el F2, pero al REABRIRLO esa query no
existe. La primera versión los tomaba de la URL en `recolectar()`, así que **editar un informe
le borraba el doctor y con él la firma**. Ahora `cargarEnFormulario()` los recupera del propio
informe. Si se agrega otro dato de contexto, va en `CTX`.

**Imágenes** (`informe_pc.agregar_imagen` / `borrar_imagen` / `imagenes_de`). Se cargan con
el botón, **pegando con Ctrl+V** (lo más rápido para una captura del escáner) o arrastrando.
Se anexan en una **hoja propia entre Mediciones y Tamizaje**, hasta 8, con título opcional.

- **Los archivos van al disco, NO al JSON del registro.** Un informe con cuatro fotos en
  base64 haría que cada lectura del registro arrastre megabytes, y ese registro se lee entero
  en cada guardado. Viven en `informe_pc_imagenes/` (disco persistente, **gitignored**).
- **El navegador manda las dos versiones ya reducidas** (1400 px para imprimir, 220 px de
  miniatura): en Render no hay Pillow —solo está en el PC de la clínica, para la
  etiquetadora— y así el request cabe en el `MAX_CONTENT_LENGTH` de 3 MB.
- **Se embeben como data URI en el documento**, no se sirven por URL: un `<img>` no manda el
  header del token, y son fotos clínicas de un paciente.
- ⚠️ **El formulario manda los TÍTULOS, no las imágenes.** `guardar()` reconstruye la lista
  desde lo que ya estaba en disco. Si la tomara del formulario, un guardado normal borraría
  todas las fotos del informe. Hay una prueba que fija exactamente eso.
- `_dentro_de_imagenes()` es la guarda de traversal: ningún nombre llegado de afuera puede
  leer o borrar un archivo fuera de ese directorio.

**Firma y timbre.** Salen de donde el doctor YA los cargó: la pestaña Seguros del panel
(`seguros.firma_de_doctor`).

> ⚠️ **El título rompía el match (arreglado el 2026-08-25).** El informe salía **sin firma**
> aunque el doctor la tuviera cargada: `scheduling_config.json` guarda `professional_name`
> como *"Alberto Del Real"* —así lo devuelve la API de DentiDesk— pero el **modal de la cita**,
> que es de donde lee el F2, lo muestra *"Dr. Alberto Del Real"*. `doc_key_por_nombre()` ahora
> compara **sin título de los dos lados** (`dentidesk.sin_titulo_doctor`, que absorbió la copia
> que vivía en `wa_cloud.nombre_doctor_sin_titulo` — el dueño del `ProfessionalName` es
> `dentidesk.py`). Sin llave de doctor no solo faltaba la firma: también la especialidad y el
> N° de registro. No hay una segunda carga ni un segundo lugar que mantener. Lo
que el doctor escribió ahí **manda sobre el config**: `nombre_visible` y `especialidad` son
los que él eligió para que salgan junto a su firma. Si el doctor no tiene firma cargada, el
informe aparece en recepción con un aviso **"sin firma cargada"**, para que se sepa antes de
imprimir y no con el papel en la mano.

### Tercera vuelta: elegir qué se hizo, QR del cuestionario y agendar el Estudio (2026-08-25)

**Lo que se evaluó ya no es una lista fija.** "Evaluación realizada" salía siempre completa,
así que afirmaba por escrito cosas que en esa consulta podían no haberse hecho — en un papel
que va firmado, eso es afirmar de más. Ahora se elige de `CATALOGO_EVALUACION` (8 ítems,
`EVALUACION_POR_DEFECTO` marca los seis habituales) más un campo **"otros"** libre.

**Hallazgos propios.** `hallazgos_personalizados` (título + descripción) se imprimen al
final, **después** del catálogo y bajo "Otros hallazgos": son lo que el catálogo no supo
nombrar, no una categoría aparte.

**La orden de exámenes se precisa.** El catálogo ganó un cuarto campo: cuando un examen
necesita concretarse, trae `{'etiqueta', 'opciones', 'libre'}` y el formulario pinta el
control. Hoy lo usan **CBCT** (unimaxilar / bimaxilar / cráneo completo / zona a
especificar) y **periapicales** (qué piezas). Se agregaron **cefalometría** y **bitewing**,
y *Radiografía carpal* pasó a llamarse **Radiografía de mano**, que es como se pide.

**El plan de acción es ahora el bloque destacado** de la hoja 1 (`.plan-dest`, recuadro con
borde dorado): son los pasos que el paciente tiene que dar, y estaban con el mismo peso
visual que el resto. El plazo va separado con punto medio — iba pegado con 6 px y sin
separador, y se leía *"Estudio Integraleste mes"*.

**Agendar el Estudio desde el papel.** Si el plan incluye tomar registros, el bloque trae
**el link escrito y su QR** (`link_agenda.crear` con `MOTIVO_ESTUDIO`), que llevan al flujo
de dos citas con 14 días de separación que ya existía. El link se **reutiliza** si ya se
generó para ese informe: dos QR distintos para la misma indicación son dos citas.

#### El QR del cuestionario de sueño — `admin/tamizaje_link.py` + `admin/tamizaje.html`

El tamizaje se apoya en un cuestionario (PSQ-CL si es menor, STOP-BANG si es adulto) y, si
nadie lo contestó, la hoja lo dice: **no asume "sin riesgo" a partir de un formulario en
blanco**. Pero el apoderado está ahí, con su teléfono, esperando. Ahora el Dr. muestra un
**QR en la pantalla del box**, el apoderado contesta desde su asiento y **el formulario del
box se entera solo** (`arrancarPulso()`, cada 5 s, se corta a los 15 min o al recibir la
respuesta).

- **Token firmado que vence en 2 h** (mismo patrón que los consentimientos). Lleva RUT,
  nombre y edad para no volver a pedírselos, y el id del informe. Vence corto **a propósito**:
  un QR proyectado en una pantalla lo puede fotografiar cualquiera que pase.
- ⚠️ **"Vencido" e "inválido" se distinguen**: al paciente se le dice que pida uno nuevo, no
  que hizo algo malo.
- **Al paciente se le PREGUNTA; la hoja firmada AFIRMA.** `stopbang.ITEMS` está escrito como
  afirmación clínica ("Ronca fuerte (se oye a través de una puerta cerrada)"), que es lo
  correcto en el papel del doctor pero se lee raro con dos botones Sí/No debajo.
  `tamizaje_link.TEXTO_PACIENTE` lo reformula **por la misma clave**: el instrumento y su
  puntaje siguen viviendo en `stopbang.py` / `psq.py`. Un ítem sin reformular cae a su texto
  clínico antes que quedarse sin pregunta, y hay pruebas que fijan las dos cosas.
- **Al adulto solo se le preguntan los 4 ítems que él puede contestar** más peso y talla.
  Cuello, edad, sexo e IMC los resuelve la clínica: pedirle a un paciente su circunferencia
  de cuello es pedirle un dato que no tiene. El puntaje sale **incompleto** y la hoja lo
  declara como piso.
- **El PSQ exige estar completo** (su puntaje es una proporción); el STOP-BANG acepta
  incompleto pero **no vacío**: cero respuestas no aportan nada y dejarían el informe
  diciendo que el paciente contestó.
- La respuesta se guarda **dentro del informe** y además en el registro del PSQ, así aparece
  en su historial y la encuentra `psq.ultimo_por_rut()`, igual que si la hubiera contestado
  por `/psq`.
- Rutas **públicas** (`/tamizaje`, `/api/tamizaje/datos`, `/api/tamizaje/enviar`): las abre
  el paciente sin sesión, la llave es el token firmado. Declaradas con su razón en
  `test_seguridad.py` (regla 4), con rate limit 30/min y 10/min.

#### ⚠️ El borrador: por qué un informe puede guardarse sin impresión diagnóstica

El QR se muestra **apenas empieza la consulta**, cuando todavía no hay nada que concluir. Al
exigir la impresión diagnóstica para guardar, el QR quedaba inalcanzable justo en el momento
en que sirve — y lo mismo pasaba con anexar una imagen y con el link del Estudio.

Ahora el **guardado silencioso** (las tres cosas de arriba) no la exige; solo el guardado
explícito, el Dr. apretando Guardar, pide el informe completo. Lo que impide que ese borrador
termine impreso es `informe_pc.listar(solo_pendientes=True)`, que **filtra por `conclusion`**.
Se deriva del contenido en vez de llevar un flag aparte: en cuanto el Dr. elige la impresión
diagnóstica y guarda, el informe aparece solo en recepción. El borrador **sí** sigue visible
en la lista completa del día — se esconde de "pendiente de imprimir", no del día, porque si
quedó a medias hay que poder volver a él.

⚠️ **El QR y el link del Estudio guardan SIEMPRE, no solo la primera vez.** El backend decide
qué cuestionario toca según la edad, y la edad se acaba de escribir en el formulario:
guardando solo cuando faltaba el id, un informe que ya existía (porque se le colgó una imagen
antes) generaba el QR con los datos viejos.

#### El tamizaje se pregunta en la consulta, no en el formulario de ingreso (2026-08-25)

Se detectó que **el Google Form de la ficha de primera consulta ya traía las 4 preguntas
del STOP-BANG de adultos**, y que se le estaban haciendo **a pacientes pediátricos**: de las
152 respuestas que las contestaron, **96 eran de pacientes de 0 a 17 años**. Para un menor el
instrumento validado es el PSQ, no el STOP-BANG — les preguntaban *"¿ronca tan fuerte que su
pareja le dé codazos?"* y *"¿padece hipertensión?"* a niños de 8 años. Además esas respuestas
nunca llegaban a ningún lado: `fichas.py` importa **solo** contacto y demografía, a propósito.

Decisión del usuario: **el tamizaje se hace en la consulta con el QR**, que ya elige el
instrumento por edad. Las preguntas de sueño del Google Form quedan obsoletas.

✅ **El Dr. Alberto las sacó del formulario el 2026-09-15.** Era una edición del Google Form,
que vive fuera de este repo — no la hacía el código. Desde esa fecha no se generan más
respuestas con la escala equivocada.

⚠️ **Las respuestas viejas siguen en el Sheet y eso está bien:** `fichas.py` identifica cada
columna **por su título** y solo lee diez campos de contacto/demografía más el de seguro, así
que nunca las importó y quitar columnas no puede romperle nada. Ese diseño —mapear por título
y no por posición— es justo lo que permite editar el formulario sin desplegar código.

#### Los 8 ítems del STOP-BANG con solo 6 preguntas

Ninguno de los 8 se le pregunta tal cual al paciente. Cuatro son preguntas directas; los
otros cuatro se resuelven **sin pedirle un dato que no tiene**:

| Ítem | De dónde sale |
|---|---|
| **B** — IMC | de su **peso y talla** (`stopbang.imc`, calculado en el servidor) |
| **A** — edad | de su ficha |
| **N** — cuello | de su **talla de camisa** (`stopbang.cuello_desde_camisa`) |
| **G** — sexo | de su ficha — **no se le pregunta**, y volver a pedirlo sería una pregunta de más que además se puede contestar distinto |

**La talla de camisa ES la medida del cuello en pulgadas**, y es un número que la persona sí
sabe. El umbral del ítem son 40 cm, o sea cae justo entre la **15½ (39,4 cm, negativo)** y la
**16 (40,6 cm, positivo)**; hay una prueba que fija ese corte.

⚠️ **Es un dato REFERIDO, no una medición.** El STOP-BANG publicado toma el cuello con
huincha, y un cuello de camisa se corta con holgura. Por eso:
- Se guarda `cuello_origen` y **la hoja lo declara**: *"Cuello 43,2 cm, referido por el
  paciente a partir de su talla de camisa (17) (no medido con huincha)"*.
- Una medición con huincha hecha en la clínica **siempre le gana**.
- **NO se le aplica ningún factor de corrección por la holgura.** Sería un ajuste sin fuente
  en un ítem que se decide por un umbral, o sea cambiaría el resultado inventando. Hay una
  prueba que lo impide.

Con esto un adulto llega a **8 de 8 ítems registrados** contestando 6 preguntas, así que el
puntaje ya no sale declarado como piso. Si elige *"No sé"* en la talla, ese ítem queda **sin
registrar** — que no es negativo — y vuelve a ser un piso.

**La talla de camisa también está en el formulario del box (2026-09-15).** Estaba solo en el
teléfono del paciente, y el Dr. Alberto **no mide el cuello con huincha**: el campo "Cuello
(cm)" quedaba vacío y ese ítem salía sin registrar en todos los informes de adulto. Ahora al
lado hay un selector de talla y se pregunta en la consulta.

⚠️ **La conversión NO viajó al navegador.** El formulario manda la talla tal cual y
`stopbang.completar()` la resuelve en el servidor — junto con el IMC, que ya se derivaba ahí.
Esa función es nueva y **existe para que la preparación viva en un solo lugar**: la hacían por
separado `armar_documento()` y `clinico._puntaje_stopbang()`, que es exactamente como dos
copias del mismo umbral de 40 cm terminan dando puntajes distintos para el mismo paciente.
La precedencia **huincha > camisa** también vive ahí, y con ella la garantía de que
`cuello_origen` siempre diga cuál de las dos fue.

⚠️ **Un cuello derivado de la talla NO se muestra en el campo de centímetros.** Ahí quedaría
indistinguible de una medición, y al volver a guardar la hoja pasaría a afirmar *"medido en la
clínica"* un número que nadie midió.

#### Pestaña «Tamizaje de sueño» en el panel

Los dos instrumentos viven en registros distintos por buenas razones: el **PSQ tiene registro
propio** (se puede contestar desde `/psq` sin que exista un informe) y el **STOP-BANG vive
DENTRO del informe** (nace de su QR y se imprime en su hoja). `tamizaje_link.historial()` los
junta **en el backend**, no en el navegador — repetir el corte del PSQ o las bandas del
STOP-BANG en JS es exactamente cómo el panel y el papel firmado terminan mostrando números
distintos. Endpoint `GET /api/tamizaje/historial` (ADMIN_TOKEN).

La tabla marca los que quedaron **sobre el corte** (que es para lo que se mira: a quién hay
que llamar), filtra por instrumento, y enlaza al informe. `informe_pc.todos()` es nuevo:
`listar()` filtra por fecha y un STOP-BANG contestado puede estar en el informe de cualquier
día.

#### Ocupación de las hojas tras esta vuelta (medida el 2026-08-25)

Peor caso real —adulto, los 24 hallazgos del catálogo, 2 hallazgos propios, los 9 exámenes,
mediciones completas y tamizaje entero—: **97 % / 88 % / 62 % / 56 %**. Las cuatro hojas
caben. La hoja 1 es la que crece; si se le agregan bloques hay que volver a medir.

### Cuarta vuelta: el historial deja de ser inalcanzable (2026-09-10)

Un informe **solo se podía ver el día que se hizo**. `?modo=recepcion` pedía "los de hoy" y
no había otra puerta: pasado ese día el informe existía en el registro pero solo se llegaba a
él escribiendo la URL a mano con su `id`. El paciente que perdía su informe no podía pedir que
se lo reimprimieran, y el Dr. no veía lo que le había dicho la vez anterior — el F2 **siempre**
abre un informe en blanco, aunque el paciente tenga tres.

**`informe_pc.buscar()`** hace un solo barrido para todos los filtros: rango de fechas
(inclusivo en los dos extremos), nombre **sin tildes**, RUT en cualquier formato y doctor.
`listar()` pasó a ser un envoltorio suyo y **su contrato no cambió** — recepción y el barrido
de pendientes dependen de que "sin argumentos = hoy". **`informe_pc.previos()`** devuelve los
otros informes del mismo paciente.

⚠️ **El texto de búsqueda prueba LOS DOS criterios, nombre y RUT, no elige uno.** Quien
escribe `12345678` quiere el RUT y quien escribe `nunez` quiere el apellido; el buscador no
tiene por qué hacerle adivinar cuál entiende. Con una guarda: el RUT solo se prueba si lo
tecleado **tiene dígitos**, porque `limpiar_rut('ana')` es `''` y `''` es prefijo de cualquier
cosa — sin eso, buscar un nombre inexistente devolvía el registro entero.

**Las tres pantallas:** la pestaña **«Informes»** del panel (filtrado **del servidor**, con
paginación: a diferencia de la de Tamizaje, este conjunto crece para siempre y traerlo entero
para filtrarlo en el navegador deja de funcionar solo) · **recepción** con selector de día y
buscador, que es lo que permite reimprimir · y **`?modo=buscar`**, que es lo que abre el botón
**«🗂 Informes anteriores»** del F2 ya filtrado por el RUT de la cita.

**El bloque de informes previos** aparece en el formulario de captura y se pide en **tres**
momentos: informe nuevo, informe reabierto para editar (ese camino **no pasa por `/precarga`**)
y cuando el Dr. corrige el RUT a mano.
⚠️ Sus botones Ver y Editar abren en **pestaña nueva**, nunca con `location.href`: con
`location.href` el Dr. perdería el informe a medio llenar que tiene en pantalla.

#### La fecha del informe se elige (2026-09-21)

El informe se fechaba **siempre con el día en que se guardaba**, así que la única forma de
que un paciente tuviera puntos en su curva de crecimiento era haberle hecho un informe cada
vez. Los datos de sus visitas anteriores existían en la ficha y no había cómo cargarlos.

Ahora la tarjeta del paciente trae **«Fecha del informe»**, con hoy por defecto. Es la fecha
**clínica** — a qué día corresponden estos datos — y es distinta de `creado`, que registra
cuándo se escribió de verdad y **no se toca nunca**: mezclarlas borraría el rastro de que el
informe se escribió después.

⚠️ **Cambiar la fecha recalcula la edad, y eso es el punto entero.** El percentil sale de la
tabla de Bishara indexada por **edad y sexo**: un informe fechado en 2024 comparado con la
edad de hoy da un número que se ve razonable y está equivocado — la trampa 4 de la lista de
más abajo, ahora alcanzable desde el formulario. `GET /api/informe-pc/precarga` acepta
**`&fecha=`** y devuelve la edad **a esa fecha** (`pacientes.edad_a_fecha`, que siempre supo
recibir una referencia). Se calcula en el servidor, con la misma función que el resto del
proyecto, y de la respuesta el formulario lee **solo la edad**: traer de nuevo el sexo, el
PSQ o el nombre pisaría lo que el Dr. acaba de escribir.
- Sin fecha de nacimiento en la base la edad **no se toca**: ahí el número lo escribió una
  persona a mano.
- Como el tamizaje elige instrumento por edad, un informe atrasado puede pasar de STOP-BANG
  a PSQ. Es correcto: a los 17 el instrumento validado era el PSQ.

⚠️ **`_fecha_informe()` descarta una fecha FUTURA** (no existe el día en que ocurrió, y se
quedaría arriba de todas las listas —incluida la de pendientes de imprimir— hasta llegar a
ella) y una **ilegible** (un informe sin fecha desaparece de la búsqueda por rango: se
conserva la que tenía). El `<input type="date">` además lleva `max` = hoy.

⚠️ **Lo pedido gana sobre lo previo.** Hasta ahora era al revés (`previo.get('fecha') or …`),
lo que con el campo en el formulario significaría que un informe **jamás** podría corregir su
fecha. Un guardado que no manda fecha —el silencioso del QR, anexar una imagen— sigue
conservando la suya.

⚠️ **Un informe atrasado NO aparece en la lista de recepción**, que pide los del día. Es
correcto (no es para imprimir hoy) pero invisible, así que el formulario lo avisa en cuanto
la fecha deja de ser hoy.

**El `hoy` por defecto lo manda el servidor** (`/api/informe-pc/catalogo` devuelve
`hoy: fechas.hoy_chile()`), no el reloj del navegador: es la fecha de un dato clínico y el
reloj de un PC puede estar corrido (regla 1).

Verificado end-to-end con un paciente ficticio de tres visitas: 43,0 mm a los 8 · 44,6 a los
10 · 46,9 a los 11, cada percentil contra su propia edad (p0,4 · p0,2 · p1,5) y la curva
impresa con los tres puntos. El caso vuelve a ilustrar lo de siempre: **+3,9 mm son +1,1
puntos de percentil**.

#### La tabla de progreso — tres cosas que NO puede afirmar

`informe_pc.progreso(rut)`, desplegable desde ese mismo bloque. **Solo en pantalla: no se
imprime** (decisión del usuario 2026-09-10; la hoja 1 ya va al 97 % y una tabla comparativa
crece con el número de visitas, así que no hay presupuesto vertical que reservarle).

Compara anchos transversales, resalte, sobremordida, línea media y las clases por lado. Un
número en una tabla se lee como un hecho, así que:

1. ⚠️ **Un Δ en milímetros NO es mejoría.** El ancho de arcada crece solo. Lo que significa
   algo es el **Δ del percentil**, que ya está ajustado por edad y sexo. Se muestran los dos
   y la nota al pie lo dice. El caso real lo ilustra: un intermolar sube **3,9 mm** y aun así
   solo pasa del **percentil 1 al 12,5**.
2. ⚠️ **El percentil de cada columna se calcula con la edad y el sexo de ESE informe**, no con
   los de hoy: usar la edad actual para un informe de hace dos años da un percentil que ese
   paciente nunca tuvo. Hay una prueba que lo compara contra `transversal.percentil`.
3. ⚠️ **No se informan los cuartos de cúspide.** No están en ningún índice validado ni tienen
   datos de reproducibilidad entre examinadores (ver la sección de la escala de Angle). La
   tabla solo dice si **cambió de clase** o si **cruzó el escalón de media cúspide**, que es
   el único con respaldo — ABO, PAR e ICON coinciden en él.

Además: las columnas que caen en el **recambio** van marcadas con ↻, y la **línea media** solo
da delta numérico si no cambió de lado (de 2 mm a la derecha a 1 mm a la izquierda no es 1 mm
de cambio: cruzó la línea).

Todo eso lo resuelve el **backend**. El JavaScript solo pinta: repetir esas reglas en el
navegador es exactamente cómo el formulario y el papel firmado terminan mostrando cosas
distintas.

#### Los informes se guardan PARA SIEMPRE — se eliminó `podar()`

Existía `informe_pc.podar()`, que borraba los de más de 365 días. **Un tratamiento de
ortodoncia dura dos o tres años**, así que borraba el primer informe del paciente antes de que
terminara, y con él los puntos más antiguos de sus curvas de crecimiento. Su docstring afirmaba
*"Se llama desde el scheduler"* y `grep` confirmó que **no la llamaba nadie**: dejarla
desconectada era dejar un arma cargada con una etiqueta nueva. Ni siquiera borraba las
imágenes, que habrían quedado huérfanas en el disco. Hay una prueba que afirma que el símbolo
no existe.

#### Dos costos de escala que este cambio arregló y uno que queda

- **`armar_documento()` barría el registro completo CUATRO veces por documento** — una
  `mediciones_previas()` por cada ancho transversal, y cada una parseaba el JSON entero. Ahora
  lo carga una vez; hay una prueba que **cuenta las lecturas y exige 1, no 4**.
- **`sin_firma` se resolvía una vez POR FILA**, y resolverlo cuesta leer el config, resolver el
  doctor y base64-ear su firma desde el disco. Se memoiza **por request** — no entre requests:
  un doctor que acaba de subir su firma tiene que verlo al instante.
- ⚠️ **Lo que queda:** el registro es un JSON que `jsonstore` parsea entero en cada lectura
  **y en cada guardado**. A ~2 informes/día son ~500/año; guardando para siempre eso no tiene
  techo. El arreglo de 4→1 compra un margen de 4×; la solución de fondo es proyectar a SQLite
  (ver más abajo).

#### `admin/texto.py` — `sin_tildes()`

Buscar "nunez" y encontrar "Núñez" es requisito del buscador. Quitar tildes estaba
**reimplementado 7 veces** (`control_dental.py`, `cumpleanos.py`, `dentidesk.py`, `fairest.py`,
`fichas.py` ×2, `genero.py`) y escribir la octava dentro de `informe_pc.py` era el error que
documenta el encabezado de este archivo. ⚠️ **Las 7 copias siguen ahí**: migrarlas es un commit
aparte, cada una toca código probado en producción.

#### Dos bugs preexistentes que este flujo destapó

- **`pedirClave()` no ocultaba `#doc`**: un 403 a mitad de flujo dejaba el informe de un
  paciente **a la vista** debajo de la tarjeta de la clave. Ahora hay una sola `mostrarVista()`
  y las vistas son de verdad excluyentes.
- **`verDocumento()` mutaba la barra** (Guardar → Imprimir) y nadie la restituía. Mientras
  recepción → documento era un camino de ida no se notaba; al poder volver a la búsqueda, el
  botón de imprimir quedaba pegado sobre una lista. `restaurarBarra()`.

#### Base de datos clínica — CONSTRUIDA (2026-09-10)

> ⚠️ Esta sección **reemplaza** al diseño que estuvo acá como "DISEÑADA, no construida".
> Tres de sus decisiones cambiaron al construirla (ver abajo). El inventario completo de
> dónde vive cada dato está en [`BASE-DE-DATOS.md`](BASE-DE-DATOS.md).

El Dr. Alberto quiere que estos datos se acumulen para estadística, estudios y referencia
futura, y puso el listón: *"una buena base de datos permitiría después poder cruzar cualquier
dato con cualquier dato"*. Conecta con la oportunidad anotada arriba: una **normativa chilena
de anchos de arcada** con criterios de Bishara y un n de tres dígitos, que hoy no existe.

**`admin/clinico.py` + `admin/basedatos.py`, sobre la MISMA base que la agenda.**

##### El archivo: `kpi.db` → `clinica.db`

`admin/basedatos.py` es el dueño del archivo (`DB_PATH`, `conectar()` y el renombre). Antes
`kpi.py` tenía su `_conn()` privado y cualquier módulo nuevo habría escrito otro igual: dos
módulos que *casualmente* abren el mismo archivo. Ahora es **una base con dos módulos encima**,
que es lo que hace que un `JOIN` cruce un ancho de arcada con el destino de la primera consulta
sin salir de SQL.

El nombre no es cosmético: el archivo guarda el registro clínico, las mediciones y 5 años de
agenda. `kpi.db` se lee como *"métricas, derivado, desechable"*, y eso invita a borrarlo.

```
CLINICA_DB_PATH  →  KPI_DB_PATH (compatibilidad)  →  <disco>/clinica.db
```

Con cualquiera de las dos variables seteada **no se renombra nada** (eso mantiene andando un
Render que ya tenga `KPI_DB_PATH`, y `test_kpi.py`, que la fija antes de importar). Sin
variable, al arrancar se renombra una vez.

- ⚠️ **El `PRAGMA wal_checkpoint(TRUNCATE)` antes de mover NO es opcional.** En modo WAL los
  cambios recientes viven en `kpi.db-wal` y SQLite solo los consolida al cerrar limpio; si
  Render reinició a mitad de una escritura, mover solo el `.db` los deja atrás — y son los
  últimos capturados. Hay una prueba que mata un proceso hijo para reproducirlo.
- ⚠️ **Si el renombre falla se SIGUE USANDO EL ARCHIVO VIEJO.** Insistir con el nombre nuevo
  crearía una base vacía al lado de los datos reales y el sistema arrancaría como si nunca
  hubiera habido nada.
- ⚠️ **`backup.py` lista los archivos por nombre, escrito a mano.** Se agregó `clinica.db*`
  **conservando** `kpi.db*`. Sin eso la base dejaba de respaldarse **en silencio** — y es la
  que tiene `disponibilidad`, la única tabla irrecuperable.
- ⚠️ **`.gitignore`**: los dos nombres. El repo es PÚBLICO y el archivo tiene RUT.

##### Tres decisiones que cambiaron respecto del diseño

1. ⚠️ **No hay seudónimo `pid` ni salt: el RUT es la llave en todas las tablas.** Decisión
   textual del usuario: *"no me molesta que rut esté en varios lados… el anonimizado lo hago
   después, no me interesa que la base de datos sea anónima"*. No cierra la puerta: anonimizar
   es una transformación **de salida**, no requiere guardar el seudónimo.
2. **"El JSON es la fuente de verdad" era verdad a medias.** Es una **proyección** para todo lo
   que tiene un JSON o una API detrás (informes, pacientes, agenda, tamizajes) y el **almacén
   primario** para lo que no (`disponibilidad`, `snapshots`). Decir "es desechable" a secas
   invita a borrarla, y es falso.
3. **El alcance se amplió a todos los sistemas**, no solo al registro clínico (ver `eventos`).

##### Las tres capas

```
pacientes     ← LA ESPINA: una fila por RUT visto en CUALQUIER fuente, aunque no
                esté en patient_index.json (`en_indice=0`). Si solo se proyectara el
                índice, cada cruce perdería en silencio a los pacientes que una
                fuente conoce y la otra no — justo los casos raros que uno va a mirar.

TIPADAS       citas · disponibilidad · ingresos · snapshots   (kpi.py, ya existían)
              informes · mediciones · oclusion · hallazgos · ordenes · tamizajes

ABIERTA       eventos: sistema · ref · rut · fecha · tipo · estado · datos (JSON)
```

**`eventos`** recibe los ocho sistemas que le hablan al paciente (consentimientos, NPS, control
dental, recaptación, seguimiento de primeras consultas, fotos finales, seguros, reactivación),
cada uno con un **adaptador de diez líneas** que reusa su función de listado. Así *"¿los que no
firmaron consentimiento faltan más a sus citas?"* es un `JOIN` con `citas` por RUT, y
`json_extract()` alcanza hasta el contenido de `datos`.

- ⚠️ **Es deliberadamente laxa y tiene un límite honesto:** contesta bien *"¿le pasó esto a este
  paciente, cuándo?"*. **No** es el lugar para analizar un sistema a fondo. Cuando uno lo
  amerite, se le hacen tablas tipadas. Escribirlo evita que alguien construya un análisis serio
  sobre `json_extract`.
- ⚠️ Cada adaptador va en su **propio `try/except`**: un registro corrupto no puede dejar sin
  proyección a los otros siete. Los errores se reportan en el panel, no se tragan.
- ⚠️ **`ref` tiene que ser único por sistema.** Cuando el sistema no trae un id propio se usa un
  correlativo; sin eso, dos avisos al mismo paciente colisionan en la PK y uno **desaparece en
  silencio**. Hay una prueba.

##### Ocho trampas del mapeo (cada una con su prueba)

1. ⚠️ **`sin_tratamiento_previo` ausente ≠ `False`.** Se proyecta `NULL`. El campo se agregó
   cuando ya había informes; proyectar 0 afirmaría que esos pacientes **sí** tuvieron
   tratamiento previo — el criterio de inclusión de Bishara, invertido. **Por eso el formulario
   pasó de casilla a tres opciones** (Sí / No / no consignado): una casilla desmarcada no
   distingue "no tuvo" de "nadie preguntó", y la nota incluso decía *"si no se sabe, dejar sin
   marcar"*.
2. ⚠️ **`evaluacion` ausente ≠ lista vacía**: `informe_pc` la sustituye por
   `EVALUACION_POR_DEFECTO`. Proyectar `[]` afirmaría que no se hizo nada en esa consulta.
3. ⚠️ **Un ítem de tamizaje sin registrar no es negativo.** El puntaje se **traslada** desde
   `stopbang.py`, no se recalcula: repetir el umbral en dos lados es como el panel y el papel
   firmado terminan mostrando números distintos.
4. ⚠️ **El percentil se calcula con la edad y el sexo DE ESE informe.** Usar los de hoy para un
   informe de hace dos años da un percentil que ese paciente nunca tuvo.
5. ⚠️ **La curva de Bishara es una sola y atraviesa el recambio**: `tramo` no filtra.
6. ⚠️ **`imagenes` no viene del formulario**: solo se proyecta el conteo.
7. ⚠️ **El PSQ del informe está congelado a propósito**: se proyecta tal cual, sin resolverlo
   contra el registro vivo.
8. ⚠️ **El informe casi nunca sabe de qué cita vino**: `id_agenda` está en **2 de 16** informes
   reales. **El cruce informe ↔ agenda va por RUT y fecha.** Asumir lo contrario devuelve casi
   nada y hace parecer que la base está vacía sin estarlo.

##### Dos huecos de calidad que se registran, no se tapan

- ⚠️ **El `sexo` puede ser una sugerencia que nadie confirmó**: el formulario lo pre-marca desde
  el nombre (`genero.py`, 94,3 %) y el doctor puede no tocarlo. Como el percentil sale de una
  tabla **distinta según el sexo**, un sexo errado da un número que se ve razonable y está mal.
  El formulario marca `sexo_origen` = `declarado` (venía de la ficha) · `sugerido` (lo adivinó
  la regla y nadie lo tocó) · `confirmado` (una persona eligió en el selector), y el filtro
  «Solo sexo confirmado» acepta los dos primeros.
  > 🔧 **Corregido en la revisión del mismo día.** La primera versión guardaba siempre el mismo
  > valor —o sea la columna no informaba nada— y el filtro solo comprobaba que el campo no
  > estuviera **vacío**. Un sexo sugerido está lleno, así que pasaba el filtro: el rótulo
  > prometía justo la garantía que no daba. Un informe anterior al campo queda en
  > `desconocido`, **nunca en `confirmado`**: suponer que alguien lo revisó es el error que el
  > campo existe para evitar.
- ⚠️ **`medidor` puede venir vacío** (informe abierto sin cita). El medidor **es el doctor de la
  cita**, decisión del usuario: *"el doctor que lo mide es con quien tiene la cita el
  paciente"*. Se proyecta vacío, nunca se adivina.

##### Cómo se alimenta

- **Reconstrucción completa diaria** (`proyectar_todo()`) en `_loop_kpi_cosecha`, a las 03:20,
  ⚠️ **FUERA del `if cfg['dentidesk']['enabled']`**: la proyección se alimenta solo de archivos
  locales y colgarla de esa condición la dejaría sin correr —en silencio— por una razón ajena.
  > 🔧 **Y casi no corre por otra razón.** La bandera `ya_proyecto = None` quedó, por un
  > reemplazo mal apuntado, dentro de **otra función**. Python la trataba como local de
  > `_loop_kpi_cosecha` (se le asigna ahí), así que leerla lanzaba `UnboundLocalError`… que el
  > `except Exception` del loop —correcto, para que un fallo no mate el hilo— se tragaba
  > imprimiendo una línea. La proyección **no habría corrido nunca** y nada se habría visto
  > roto. Por eso existe ahora **`test_loops.py`**: recorre las 16 funciones `_loop_*` con AST
  > y falla si alguna lee una variable local antes de asignarla. Ninguna de las 986 pruebas lo
  > detectaba, porque ninguna ejecuta los hilos del scheduler.
- **Todo el rebuild en UNA transacción**, para que nadie alcance a ver las tablas a medio llenar.
- **Frescura donde se mira**: `/estado` y `/muestra` comparan un sello (cuántos informes y el
  `actualizado` más nuevo) contra `meta`; si el registro cambió, proyectan antes de responder.
- ⚠️ **NO se proyecta desde el endpoint que guarda el informe**: sería meter una escritura a
  SQLite dentro del guardado de datos clínicos, con el paciente en el sillón, para adelantar
  algo que las dos vías de arriba ya cubren.
- ⚠️ **Los `INSERT` nombran sus columnas.** Un `INSERT INTO t VALUES (?,?)` posicional se rompe
  el día que `_migrar()` agregue una columna — y `_migrar()` existe para eso. El error
  ("table has N columns but M values were supplied") **no se manifiesta en una base nueva**,
  solo en la de producción. Es la misma trampa que el orden `CREATE INDEX` / migraciones.

##### El contador de muestra

`clinico.muestra(filtros)` — cuánto hay acumulado para la normativa propia. **No lleva el
criterio de Bishara cableado**: pedido textual del usuario, *"guarda todo, pero para después se
pueda elegir criterios de normalidad con filtros"*. Filtros combinables: tratamiento previo
(4 estados) · clase molar y canina (selección múltiple I/II/III) · sexo · edad · medida ·
arcada · solo sexo confirmado · solo con medidor.

- ⚠️ **La celda se agrupa por MEDICIÓN además de sexo y edad.**
  > 🔧 **Corregido en la revisión del mismo día.** Sin la medición en la llave, un ancho
  > intermolar (45 mm) y un resalte (3 mm) del mismo paciente caían en la misma celda y su
  > promedio daba **24 mm**: un número que se ve como un ancho de arcada plausible y no
  > significa nada. La tabla normativa de Bishara también está indexada por medida × arcada ×
  > sexo × edad. La tabla del panel muestra la columna «Medición» por lo mismo: una media sin
  > decir de qué es, no se puede leer.
- ⚠️ **Dos conteos, no uno: mediciones y pacientes distintos.** Un paciente con tres informes
  aporta tres mediciones de la **misma boca**. Bishara midió a los mismos 30 sujetos
  repetidamente, así que repetir es legítimo — pero un solo total infla la muestra.
- ⚠️ **No se emite media ni DE bajo `MIN_CASOS_CELDA` (5) pacientes por celda.** Una media de
  dos pacientes presentada igual que una de treinta se ve sólida y no lo es.
- ⚠️ **El filtro de clase exige AMBOS lados** (con opción de "algún lado"). Un caso Clase I a la
  derecha y Clase II a la izquierda **no es Clase I**: Angle lo llama subdivisión, y meterlo en
  la muestra la contamina. Verificado en vivo con los datos reales: Clase I "ambos lados" da 0
  y "algún lado" da 5.
- ⚠️ **Los cuartos de cúspide no se informan como medición**: no están en ningún índice validado
  ni tienen datos de reproducibilidad entre examinadores.

##### Endpoints y panel

`GET /api/clinico/estado` · `POST /api/clinico/proyectar` · `GET /api/clinico/muestra` ·
`GET /api/clinico/export.csv` — todos con `ADMIN_TOKEN` (regla 4). Panel: pestaña
**"🔬 Investigación"** (patrón remoto, claves compartidas `stats_url`/`stats_token`, regla 7),
con el estado, la calidad del dato dicha de frente, el contador con filtros y el CSV.

⚠️ **El export NO trae opción "anónimo", y es deliberado.** Cambiar el RUT por un hash dejaría
igual la fecha, la edad, la comuna y el sexo: en una clínica de 4.000 pacientes esa combinación
identifica a una persona. Un botón rotulado "anónimo" que no lo es invita a mandar el archivo
por correo. Anonimizar de verdad es trabajo propio, para cuando haya un estudio concreto.

**Pruebas:** `test_clinico.py` (33) + `test_basedatos.py` (11) + `test_loops.py` (3), cero
red. ⚠️ Entre ellas, una que siembra los **ocho registros con su forma real**: en el
entorno de desarrollo ninguno existe, así que la proyección daba `eventos: 0` con
`errores: {}` y eso parecía correcto sin probar nada — un adaptador que leyera la clave
equivocada habría dado el mismo resultado.

##### Lo que esta base NUNCA va a tener

La ficha clínica real vive en DentiDesk, que solo expone 6 endpoints de agenda. Acá hay agenda,
informes, tamizajes y el rastro de los avisos. **No** el odontograma, **no** las evoluciones,
**no** las radiografías. Decirlo importa: una consulta que asume un dato que no está da un
resultado sesgado sin avisar.

##### Falta, y no es código

- El **protocolo de medición escrito**: Bishara mide sobre la **cúspide mesiovestibular** y la
  lámina del FAIREST usa la mesiolingual, ~15 mm más adentro. Sin protocolo el n no vale para
  nada publicable. Y desde el 2026-09-10 se mide **con pie de metro directo en boca**, no con
  escáner, así que se suma la reproducibilidad entre operadores (ICC).
- ⚠️ **Ley 21.719** (plena vigencia 1-dic-2026): los datos de salud son sensibles y el uso para
  **investigación es otra finalidad** que la asistencial. Hacen falta una línea en el
  consentimiento y declararlo en `privacidad.html`. **Seudonimizado no es anónimo**: para
  publicar hay que agregar, o re-etiquetar sin guardar el mapeo.

### Pendientes

- Revisión visual de la maqueta impresa con datos reales (no se pudo verificar a ojo).
- Validar con el Dr. el catálogo de 24 hallazgos, las 5 impresiones diagnósticas y los 9
  exámenes de la orden.
- **Protocolo de MEDICIÓN escrito** (2026-09-10: el Dr. Alberto **no escanea** en la primera
  consulta — mide los anchos, el resalte y la sobremordida **directo en boca con pie de
  metro**). El punto de referencia sigue siendo el mismo problema: Bishara mide sobre la
  **cúspide mesiovestibular**, y medir otro punto da un número que se ve razonable y está
  equivocado. Por eso `escaneo` se sacó de `EVALUACION_POR_DEFECTO`: venía marcado y cada
  informe afirmaba por escrito un escaneo 3D que no se hacía.
- Copiar la extensión actualizada al PC del box y al de recepción (los cambios de
  `content.js` **no viajan por Render**). Ahora incluye el botón «🗂 Informes anteriores»;
  la funcionalidad está completa sin la extensión (pestaña del panel y `?modo=buscar`), el
  botón es un atajo.
- ~~Aprobar y construir la **base de datos clínica**~~ — **hecha el 2026-09-10**, ver la
  sección *Base de datos clínica — CONSTRUIDA* más arriba.
- Fase 2: fotos intraorales al registro, reverso educativo fijo.
- Fase 3: encuesta NPS para primeras consultas (`nps.clasificar_disparo()` hoy devuelve
  `None` para ese motivo) y comparar contra la línea base a los 3 meses.

---

## Carpeta de fotos del paciente desde el F2 (`admin/carpetas.py`, 2026-09-15/16)

> **Estado:** funcionando. El código y el paquete de instalación están listos; falta
> terminar de repartirlo en los PC de la clínica. Ver *Estado del despliegue* al final de
> esta sección.

Las fotos y registros de cada paciente viven en `\\DIGITAL1\Registros Pacientes`, una
carpeta por paciente. Con la cita abierta en DentiDesk había que salir al Explorador y
buscarla a mano entre **7.745 carpetas**. Ahora el F2 tiene **"📁 Carpeta del paciente"**.

### ⚠️ Por qué hay un programa corriendo en cada PC y no un endpoint en Render

Dos límites duros, no preferencias:

1. **Una extensión de Chrome no puede abrir el Explorador de Windows.** Algo nativo tiene
   que correr en el PC, sí o sí.
2. **La ventana tiene que abrirse en el PC donde alguien apretó F2.** Una cola en Render
   (el patrón de `print_agent.py`) la abriría en el PC equivocado.

Por eso `admin/carpeta_agent.py` escucha en **127.0.0.1:8777** y la extensión le habla
directo. **Este sistema no toca `server.py`**, así que no le aplican la regla 4
(`test_seguridad.py` no ve rutas nuevas) ni la 2/9: **no crea estado en el backend**. Lo
único que persiste es `carpeta_elegidas.json` (`rut → carpeta que una persona eligió`) y
vive **local a cada PC a propósito** — son nombres de pacientes y el repo es público.
*Si algún día se quieren compartir esas elecciones entre los PC* (tendría valor: delatan
las carpetas duplicadas), ahí sí pasa a ser dato del backend y entra por la regla 9.

### Cómo están archivadas las carpetas (medido, no supuesto)

`letra <inicial del APELLIDO PATERNO>`, con **cuatro grupos que no son una sola letra**:
`CH`, `N - Ñ`, `Q - R`, `X - Y`. Dentro, el patrón es
`Apellido1 Apellido2(o inicial) Nombre(s) [ficha] [código]`:

```
Carvallo Mendoza Santiago    Azocar R Alfonso        Solis Maximiliano
Ferrada S. Daniela           Bahamondes Kevin 4110I  Miranda A Isidora 3858 F
Pinto De Lama P Ignacio      Larenas Bravo Ma Angelica
```

> 🔒 **Todos los nombres de esta sección (y los de `test_carpetas.py`) son INVENTADOS.**
> Copian la *forma* real —abreviaturas, fichas, tildes, apellidos compuestos—, que es lo
> único que el código ejercita. Las **mediciones** sí son reales. Este repo es público y que
> alguien sea paciente de esta clínica es un dato personal de salud (Ley 21.719).
> Verificado contra el servidor el 2026-09-21: ninguno de esos nombres corresponde a un
> paciente, ni siquiera coincide el par de apellidos con una familia real.
> ⚠️ Si se agregan ejemplos nuevos, inventarlos también — y **no escribir que son reales**:
> un comentario que decía "recorte real" hizo que una revisión concluyera que había datos
> de pacientes en el repo y frenara un `git push`.

844 carpetas (10,9 %) traen la ficha en el nombre; 387 traen una abreviatura con punto; y
hay tildes de verdad (`Alcántara`, `Peñaloza`), así que se compara con **`texto.sin_tildes()`**.

### ⚠️ Los empates NO son un defecto del algoritmo: son carpetas DUPLICADAS

El caso es este (con nombres inventados, ver el aviso de arriba): `Arrieta R. Ignacia` y
`Arrieta Rosales Ignacia` son **la misma paciente** en dos carpetas, igual que
`Alvear C Vicente` y `Alvear Cuevas Vicente`. Ningún puntaje puede resolver eso. Por eso
`carpetas.rankear()` **devuelve una lista y marca `confiable`** en vez de elegir, y el F2
advierte que pueden ser dos carpetas del mismo paciente. Es también la razón por la que se
descartó el mecanismo sin proceso (un atajo `ortoficha://` no puede responderle al F2).

⚠️ `_MARGEN_CONFIABLE = 2.0` **no se baja a 1.5**: 1.5 es exactamente la distancia entre
esas dos carpetas de Ignacia, y con ese margen el sistema abriría una sin avisar de la otra.

### ⚠️ La trampa del comodín (solo se ve midiendo)

Con un prefijo bidireccional ingenuo, **una inicial suelta calza con cualquier cosa**: la
`A` de `Abarza A Andrea` hacía que esa carpeta saliera como candidata de
`Abundio Aniceto Alexsandra` — **12 candidatas para un paciente**. Tres reglas lo impiden,
y cada una tiene su prueba:

1. `_calza_paterno()` exige **≥3 caracteres por lado** en el apellido paterno.
2. En `_asignar()`, cada token de la carpeta **se consume una sola vez**.
3. Tiene que calzar **al menos un nombre de pila, y entero** (`_CALCE_ENTERO`). Una inicial
   *corrobora*, no *identifica*: el `Ma` de `Miranda C.Ma Veronica` (por María) calza con
   cualquier nombre que empiece en "ma", y buscando a "Matías Miranda Araya" salían cinco
   Verónicas y Teresas de acompañantes.

**Medido sobre las 7.745 carpetas reales** (4.379 consultas simuladas): la correcta sale
primera el **99,9 %**, se abre sola y correcta el **99,1 %**, **0 casos** en que se abra
sola y equivocada, 1,20 candidatas promedio. Una búsqueda cuesta **~200 ms** contra la red.

### ⚠️ Nunca recursivo

La raíz tiene **`.tmp.driveupload` con 272.417 archivos** (resto de la app vieja de Google
Drive, la que reemplazó `respaldo-digital1`). `_subcarpetas()` lee **un solo nivel** con
`os.scandir`: un barrido recursivo deja el ayudante colgado sin que nadie entienda por qué.
Se miran solo la 1-2 carpetas `letra *` que corresponden más el primer nivel de la raíz
(55 entradas — ahí hay algún paciente suelto, como `Peñaloza Manzano Martina`).

### Seguridad del ayudante

- Escucha en **127.0.0.1**, nunca `0.0.0.0`: no se asoma a la red de la clínica.
- **Llave propia** en el header `X-Carpeta-Token`, generada sola por PC. ⚠️ **No es el
  ADMIN_TOKEN de Render**, y por eso `background.js` tiene un handler `CARPETA_API`
  aparte en vez de reusar `ASISTENTE_API`: reusarlo le entregaría el token de Render a un
  programa local.
- **No responde `Access-Control-Allow-Origin`**, a propósito: así ninguna página web puede
  leerlo. La extensión sí puede, porque con `host_permissions` se salta CORS.
- `_dentro_de_raiz()` (molde de `informe_pc._dentro_de_imagenes()`) exige que la ruta quede
  dentro de la raíz. Verificado: Windows **clampea** el `..` dentro de un recurso UNC, y el
  `+ os.sep` de la comparación rechaza un hermano con prefijo (`Registros PacientesEXTRA`).
- `subprocess.Popen(['explorer', ruta])` — **lista de argumentos**, nunca una línea armada
  por texto. (`explorer.exe` devuelve 1 aunque funcione: no se mira su código de salida.)

### ⚠️ La ventana se abría DETRÁS en unos PC y al frente en otros

Mismo código, comportamiento distinto: en unos PC la carpeta saltaba al frente y en otros
solo parpadeaba el botón de la barra de tareas. No es aleatorio y no es un fallo del
código — es el **bloqueo de foco de Windows**: el ayudante arranca con el PC y nunca recibe
un clic, así que Windows lo trata como proceso de fondo y **no le deja robarle el foco** a
lo que la persona está usando. El permiso lo gobierna `ForegroundLockTimeout` (HKCU\Control
Panel\Desktop), que **viene con valores distintos en cada PC** (en el de desarrollo estaba
en 2.147.483.647, o sea "nunca").

Lo resuelve `_al_frente()` con **`AttachThreadInput`**: enganchándose a la cola de entrada
del hilo que sí tiene el foco, Windows trata la petición como si viniera de él. Verificado
en el PC con el bloqueo al máximo, en los dos casos que importan: ventana nueva, y ventana
ya abierta pero **minimizada** (por eso `IsIconic` + `SW_RESTORE`).

⚠️ **No se toca `ForegroundLockTimeout`.** Ponerlo en 0 arreglaría lo mismo en una línea,
pero le sacaría la protección contra robo de foco a **todos** los programas de ese PC para
resolver un problema de uno solo.

⚠️ **Subir la ventana NUNCA puede impedir que la carpeta se abra.** Todo el bloque va en un
hilo aparte (para contestarle al F2 al instante) y dentro de un `try/except` amplio: si
falla, la ventana ya está abierta y lo único que se pierde es que salte al frente.

⚠️ **El Explorador reusa la ventana** si esa carpeta ya estaba abierta, así que no siempre
aparece una ventana nueva que subir. Por eso, si tras ~3 s no hay ninguna nueva, se busca
por el **nombre de la carpeta en el título**.
- En `content.js` los botones se arman con `createElement` + `textContent`, **no**
  `innerHTML`: esos nombres vienen del disco de DIGITAL1, no del backend.

### Archivos

```
admin/carpetas.py                  ← cerebro: recibe una LISTA de nombres, cero red
admin/test_carpetas.py             ← 28 pruebas, cero red (nombres inventados, forma real)
admin/carpeta_agent.py             ← el ayudante local (biblioteca estándar, sin dependencias)
admin/carpeta_agent_instalar.bat   ← instala en un PC que YA tiene Python y el F2
admin/carpeta_agent_instalar.ps1
dentidesk-assistant/               ← botón "📁 Carpeta del paciente" + handler CARPETA_API
```

`python carpeta_agent.py --probar "Apellidos" "Nombres"` busca e imprime sin extensión.

### Cómo llega a los PC de la clínica: `../instalar-carpeta-paciente/`

Varios PC no tienen **ni el F2 ni Python**, así que el reparto va por un **paquete de 22 MB
fuera del repo** (`Claude Code Playground\instalar-carpeta-paciente\`) con un solo
`INSTALAR-EN-ESTE-PC.bat`. Trae **Python 3.12.10 embebido** (el oficial de python.org, que
no se instala: se copia), así que no pide administrador ni toca el sistema. El instalador
de `admin/` de arriba sirve solo para un PC que ya tenga Python.

El instalador copia el ayudante y la extensión a `%LOCALAPPDATA%\OrtodonciaRichard\`,
**genera la llave de ese PC y la escribe solo en `config.js`** (nadie copia llaves a mano),
lo deja en el arranque y abre `chrome://extensions` con la ruta ya en el portapapeles.
Quedan 3 clics manuales — cargar la extensión descomprimida no lo puede hacer un programa
de afuera sin políticas de Chrome.

⚠️ **Tres cosas que no se negocian, cada una por un fallo real medido al probarlo:**

1. **El `config.js` del paquete va con `carpetaToken: ''`.** Si viajara con la llave de un
   PC, el segundo quedaría con la equivocada y el F2 diría "la llave no coincide" sin que
   se entienda por qué. `actualizar-paquete.ps1` la vacía en cada refresco.
2. **La extensión viaja COMPRIMIDA (`extension-f2.zip`) y se instala en
   `%LOCALAPPDATA%`.** Chrome recuerda de qué carpeta cargó una extensión descomprimida y
   la relee de ahí cada vez: si esa carpeta era el pendrive, al sacarlo se rompe. Iba
   suelta y **pasó en el primer PC de la clínica** (ver abajo). Un `.zip` no se puede
   cargar en Chrome, así que el error dejó de ser posible en vez de quedar advertido.
3. **El Python embebido solo se copia si FALTA.** Sus `.dll` quedan **bloqueados** mientras
   el ayudante corre, así que recopiarlos hacía fallar la reinstalación entera con "el
   archivo está siendo utilizado por otro proceso". Los `.py` sí se copian siempre, y
   `carpeta_token.txt` / `carpeta_elegidas.json` **sobreviven** (se copian archivos, no se
   borra la carpeta).

⚠️ **El paquete es una COPIA y no avisa cuando queda viejo.** Tras tocar `admin/carpetas.py`,
`admin/carpeta_agent.py` o cualquier archivo de `dentidesk-assistant/`, correr
**`ACTUALIZAR-PAQUETE.bat`** — si no, los PC de la clínica siguen con la versión anterior.
Y **no versionar esa carpeta**: su `config.js` lleva el ADMIN_TOKEN en texto plano.

### ⚠️ Los tres fallos que solo aparecieron instalando en la clínica (2026-09-16)

Ninguno se veía en desarrollo, y los tres tienen la **misma raíz**: en el PC de desarrollo
el ayudante ya estaba instalado, así que la ruta de *primera instalación* no se ejecutaba
nunca. **Si se toca el instalador, hay que probarlo borrando `carpeta_token.txt`** — es lo
único que reproduce un PC virgen.

1. **La llave llegaba con basura pegada y rompía `config.js` entero.** Al generarla por
   primera vez, el ayudante avisaba `"Llave nueva generada en ..."` por la **misma salida**
   por donde entrega la llave, y el instalador metía ese texto completo en `config.js`.
   Con saltos de línea y barras invertidas adentro, el archivo dejaba de ser JavaScript
   válido y el navegador lo **ignoraba entero**: la extensión se quedaba sin *ninguna*
   configuración, ni siquiera el `adminToken` del backend. O sea, el F2 completo caído, no
   solo el botón de carpetas.
   > 🔧 Arreglado en `carpeta_agent.log(msg, consola=False)` y leyendo la llave **del
   > archivo** `carpeta_token.txt`, no de lo que el programa imprime.

2. **El primer arreglo introdujo otro peor.** Mandar ese aviso a **stderr** hacía que
   PowerShell, con `$ErrorActionPreference = 'Stop'`, convirtiera la salida de error de un
   `.exe` en excepción: el instalador **moría** en la primera instalación. Por eso en modo
   `--token` el ayudante es **mudo por los dos canales** y el aviso queda solo en
   `carpeta_agent.log`.

3. **La extensión se cargó desde la carpeta del paquete**, cuyo `config.js` va sin llave a
   propósito. De ahí el `.zip` (punto 2 de la lista de arriba). Además `content.js` ahora
   distingue los dos casos con **`CFG_ROTO`** (`!window.DDASIS_CONFIG` = el archivo no se
   pudo leer, vs. la llave vacía = se cargó del paquete) y dice qué arreglar en cada uno:
   el mensaje genérico *"falta la llave"* mandaba a buscar algo que ya existía en ese PC.

⚠️ **El instalador exige que la llave tenga forma de llave** (32 dígitos hexadecimales) y
se detiene con un mensaje claro si no la tiene. Escribir basura en `config.js` rompe todo
en silencio, así que vale más caerse ruidosamente.

### Estado del despliegue (al 2026-09-16)

| Dónde | Estado |
|---|---|
| Código, pruebas y paquete | ✅ Listos. 28 pruebas propias; el paquete está regenerado con los arreglos de arriba **y** el del foco de la ventana |
| PC de desarrollo (ESTUDIO3D) | ✅ Andando. Su Chrome carga la extensión desde `Claude Code Playground\dentidesk-assistant` (la copia de trabajo), no desde `%LOCALAPPDATA%` |
| Primer PC de la clínica | ⚠️ **A medias.** Quedó con la extensión cargada desde la carpeta del paquete (sin llave). Se arregla reinstalando con el paquete nuevo y cargándola desde `%LOCALAPPDATA%` |
| Otros PC ya instalados | ✅ Andando. Tuvieron el fallo 1 y se corrigió a mano borrando la basura de `carpetaToken`; la llave que quedó es la correcta |
| PC restantes | ⏳ Pendientes |

⚠️ **Nada de esto se despliega con `git push`**: no corre en Render. Cada PC se actualiza
copiándole el paquete y corriendo `INSTALAR-EN-ESTE-PC.bat` de nuevo.

### El ayudante trae solo las actualizaciones del F2 (2026-09-22)

Al copiar la extensión a cada PC, este sistema **rompió cómo se propagaba el F2**: antes
`dentidesk-assistant` era una carpeta compartida de red del PC de desarrollo y los demás PC
cargaban la extensión **apuntando a ella**, así que editar un archivo acá los actualizaba a
todos. Con copias locales, un arreglo no llegaba a ninguna parte sin ir PC por PC.

No se pudo evitar la copia: **cada PC necesita su propia llave** para hablarle a su ayudante,
y esa llave vive en `config.js`; un `config.js` compartido no puede tener una llave distinta
por PC. Pero el ayudante **ya arranca con Windows en todos los PC**, así que es él quien trae
los cambios: `sincronizar_extension()` compara una huella del contenido de
`\\ESTUDIO3D\dentidesk-assistant` (env `CARPETA_EXT_ORIGEN`) contra la instalada y copia si
cambió. Al arrancar y cada hora.

**Se conserva la copia local a propósito** en vez de que Chrome lea la carpeta compartida
directo: así el F2 sigue funcionando aunque el PC de desarrollo esté apagado o la red falle.
Por la red solo viaja la revisión. Fue la decisión del usuario frente a "volver a la carpeta
de red", que era más simple pero dejaba a **todos** los PC dependiendo de ESTUDIO3D.

⚠️ **Lo que hace que esto ACTUALICE el F2 en vez de ROMPERLO** es
`_config_personalizado()`: el `config.js` del origen trae la llave de otro PC (o ninguna), y
antes de escribirlo se le inyecta **la llave de este PC**. Todo lo demás (`apiBase`,
`adminToken`) sí viaja — ese es el punto. Recibe la llave por parámetro, así que es una
función pura y **tiene pruebas**; el resto (copiar archivos) no se prueba porque toca red.

⚠️ **Si algo no calza, NO se toca la instalación que funciona.** El `config.js` se prepara
en memoria primero: un origen sin `carpetaToken`, o inalcanzable, aborta antes de copiar
nada. Verificado con los tres casos (cambio real, origen caído, `config.js` malo).

⚠️ **Chrome lee los archivos de la extensión al arrancar**, así que una sincronización no
tiene efecto hasta que se reinicie el navegador. Eso ya era así antes y no lo cambia ningún
modelo. Para que no quede **silenciosamente vieja** —que es el fallo que se repitió todo el
despliegue—, el ayudante escribe la huella en `extVersion` del `config.js` que instala y la
reporta en `/estado`; el F2 compara las dos al abrirse y avisa en pantalla si difieren.
`extVersion` **no se edita a mano**: la pone el ayudante.

**Migrar un PC es opcional y nadie se rompe mientras tanto:** los que aún cargan la extensión
desde la carpeta de red también reciben los cambios (la leen directo), solo que sin la
protección de la copia local. Para pasarlos, correr el instalador y cargar la extensión desde
`%LOCALAPPDATA%`.

`python carpeta_agent.py --sincronizar` revisa y reporta sin esperar la hora.

⚠️ **Si un PC tuvo el fallo 1, conviene revisar el resto del F2 ahí** (confirmaciones,
seguros, consentimientos): mientras el `config.js` estuvo roto, esas funciones también se
quedaron sin el `adminToken` y fallaban.

**Medido el 2026-09-16, por si alguien sospecha de lentitud:** buscar la carpeta son ~250 ms
la primera vez y ~6 ms después (caché de 60 s); el botón de abrir responde en ~55 ms, de los
cuales el código que sube la ventana al frente aporta **0,4 ms** y encima corre en otro hilo.
Lo que sí se demora es el **Explorador generando miniaturas** de las fotos por la red, y eso
no lo toca este sistema — antes no se notaba porque la ventana se abría por detrás.

---

## Sexo del paciente sugerido por el nombre (`admin/genero.py`, 2026-09-01)

El sexo tiene **una sola fuente**: el export Excel del panel de DentiDesk. El barrido de la
agenda no lo trae (`getAgendaDay` devuelve nombre, RUT, correo y teléfono) y la ficha de
primera consulta **no lo pregunta**. Así que al paciente nuevo le falta — justo el de primera
consulta, que es cuando el informe lo necesita para el percentil de sus anchos de arcada.

`genero.py` cubre ese hueco **aprendiendo de la propia base**, no de una lista genérica de
nombres: cuenta hombres y mujeres por nombre de pila entre los pacientes que sí tienen el dato
declarado. Es la misma población, así que la evidencia es la que corresponde.

### Los nombres compuestos son el caso que define el diseño

*María José* es mujer y *José María* es hombre: los mismos dos tokens, distinto orden,
distinto sexo. Por eso el orden de búsqueda es:

1. **El compuesto de los dos primeros nombres** (`maria jose`) — la evidencia más precisa, y
   la que resuelve el caso de frente.
2. Si no alcanza, **el primer nombre**. En castellano manda, y por sí solo ya separa los dos.
3. ⚠️ **NUNCA el segundo nombre suelto.** Sería exactamente la trampa: *José María* → *María*
   → mujer. Hay una prueba que lo impide.

Si la evidencia no alcanza el umbral, devuelve **vacío**. Un "no sé" honesto le cuesta al
doctor un clic; una sugerencia equivocada con apariencia de dato le cuesta el percentil
calculado contra la tabla del sexo que no era.

### ⚠️ Es una SUGERENCIA, y no puede tocar el saludo

No se guarda en la base ni pisa el campo `genero`: se calcula al vuelo en
`/api/informe-pc/precarga` y el formulario la muestra marcada como *"Sugerido por el nombre
(N pacientes de la base se llaman así). Confírmalo."*

**`pacientes.saludo()` sigue SIN usarla** y sigue cayendo a "Estimado/a". No es un olvido: el
costo de equivocarse no es el mismo en los dos lados. En el informe, un sexo errado se ve en
pantalla y se corrige en un clic; en un WhatsApp que sale solo, tratar de "Estimado" a una
paciente es una falta que ella lee y que nadie alcanza a corregir. Hay una prueba que fija esa
separación.

### Calibración con datos reales (4.229 pacientes con sexo declarado)

Cada paciente se evalúa con una tabla que **no incluye su propio voto** — si no, un nombre que
aparece una sola vez daría 100 % de acierto por construcción.

| umbral | cobertura | precisión |
|---|---|---|
| 0,75 | 82,5 % | 93,6 % |
| 0,80 | 79,2 % | 93,8 % |
| **0,85** | **73,4 %** | **94,3 %** |
| 0,90 | 62,8 % | 94,5 % |
| 0,95 | 47,1 % | 96,0 % |

**La precisión casi no se mueve mientras la cobertura se duplica.** Eso significa que los
desacuerdos no son nombres genuinamente mixtos sino **ruido del dato declarado**: subir el
umbral no compra precisión, solo deja de responder. Por eso 0,85 (con `MIN_CASOS = 3`), que
acepta a Catalina —89 % mujeres en esta base— y sigue dejando fuera a Paula (77 %).

`GET /api/pacientes/genero/evaluacion` (ADMIN_TOKEN) mide todo esto sobre la base real y
acepta **`?umbral=` y `?min_casos=`** para recalibrar sin desplegar. Devuelve solo agregados y
nombres de pila: **nunca RUT ni fichas**.

### 🔎 Hallazgo aparte: el sexo declarado tiene ~3 % de error

`genero.discordantes()` mide la calidad del dato, no la regla: entre los nombres que la base ve
en un 95 % o más de un solo sexo, **28 de 857 registros lo contradicen (3,3 %)** — tres Nicolás
declarados mujer, tres Sofías declaradas hombre. Lo más probable no es que existan.

Importa por dos razones: ese campo se usa en cosas que el paciente ve, y es la respuesta contra
la que se mide esta regla — o sea **la precisión real es algo mejor que el 94,3 % medido**,
porque parte de los "errores" son casos donde la sugerencia acierta y la ficha está mal.

**Pendiente:** el hueco se cierra de verdad agregando la pregunta de sexo a la ficha de primera
consulta (edición del Google Form, fuera de este repo). Con eso el dato entra declarado y la
sugerencia queda solo como respaldo.

### Agenda online: la ficha nueva nace "masculino" (2026-12-11)

`createAgenda` **no recibe el sexo** y DentiDesk no tiene endpoint para editar fichas, así que
todo paciente **nuevo** que agenda por el sitio queda como **masculino** en DentiDesk. Se pidió
a DentiDesk un campo para el sexo, pero no hay plazo. Mientras tanto, `/api/agenda/reservar`,
cuando el RUT **no está en la base** (`rec is None`) y DentiDesk está activo, llama a
`pacientes.accion_sexo_agenda(nombre)` → `genero.accion_agenda()`:

| El nombre dice | Qué pasa |
|---|---|
| hombre (≥95 %, ≥5 casos) | nada: DentiDesk ya puso lo correcto |
| mujer | correo a recepción: *"cambiar el sexo a Femenino en DentiDesk"* |
| no se sabe | correo a recepción: *"revisar el sexo en DentiDesk"* |

- ⚠️ **El umbral es más exigente que el del informe** (`UMBRAL_AGENDA = 0,95`,
  `MIN_CASOS_AGENDA = 5`, contra 0,85/3) porque solo el lado "hombre" es silencioso: un
  error ahí deja a una paciente como hombre y nadie lo revisa. "Mujer" o "no sé" igual pasan
  por una persona.
- **No se guarda en la base** (mismo principio de arriba: `saludo()` no debe usar una
  adivinanza). El sexo correcto entra cuando recepción corrige la ficha y llega el siguiente
  export del panel.
- Correo: `notify.avisar_recepcion_sexo_paciente_nuevo()`. Best-effort: si falla, la reserva
  sigue. No aplica al Estudio Integral ni al reagendamiento (siempre son pacientes con ficha).
- Si el mismo paciente nuevo agenda dos veces antes del barrido de pacientes (2×/día), el
  aviso sale dos veces. Se aceptó: es raro y el segundo correo no hace daño.
- Pruebas: `test_sexo_agenda.py`.


---

## Observador de fotos de DIGITAL1 — rutas `/api/fotos/*` (2026-10-23)

El sistema vive **fuera de este repo** (`Claude Code Playground\ordenar-fotos\`, corre en
DIGITAL1, no se versiona: maneja fotos de pacientes). Mira cómo las asistentes ordenan las
fotos de `Carpeta 1..4` a la carpeta de cada paciente, predice antes que ellas a quién
corresponde cada sesión y se pone nota. Decisión del Dr. Alberto: **nada automático ni
pantalla nueva** hasta acertar ≥95 % de los nombres sin asignar nunca a otro paciente.

Del backend solo usa dos rutas (ADMIN_TOKEN, regla 4), en el bloque `ORDENAR FOTOS` de
`server.py`:
- `GET /api/fotos/agenda-dia?fecha=` — citas de un día **pasado o de hoy** (hora, doctor sin
  título, motivo, estado, RUT y nombres/apellidos de la base). Con RUT: es dato personal.
- `POST /api/fotos/aviso` `{tipo:'listo'|'detenido', resumen}` — correo al Dr.
  (`notify.avisar_ordenar_fotos`, `_email_layout`, regla 6) a `EMAIL_ALBERTO`. Así DIGITAL1
  no guarda credenciales SMTP.

Sin adaptador en `clinico.ADAPTADORES` (regla 9) a propósito: su estado son fotos clínicas y
vive en DIGITAL1 (`C:\FotosAprende\aprende.db`). Pruebas: `test_fotos_api.py`.

---

## Aviso de collage post-tratamiento (`fotos_finales.py`, 2026-09-04)

Cuando el Dr. Alberto termina un tratamiento, el paciente vuelve unas semanas después —ya
con las **encías sanas**— al control en que se le toman las fotos post tratamiento. Ese es
el momento en que existe el material para el collage antes/después, y nadie avisaba que
había llegado: dependía de que el doctor se acordara caso a caso, así que casos terminados
quedaban sin su collage. Este sistema detecta ese control y le manda **un correo agrupado
al día** sugiriendo armarlo.

### ⚠️ Se detecta un PATRÓN, no un motivo — y esto no se puede "simplificar"

Lo primero que se intentó fue buscar un motivo que dijera "fotos". **No sirve.** Medido
sobre las 46.692 atenciones del histórico (`ortodonciarichard-analytics`, 2021-jul 2026):
el Dr. Alberto usó los motivos que nombran fotos (`Imp Essix + Scanner Final + Fotos + Rx`)
**2 veces en cinco años**. Después de un retiro sus pacientes vuelven con motivos
corrientes: *Control Contención* (69), *Control Removible* (67), *Impresión p/Essix* (43),
*Aligner/Essix* (37), *Control Digitrack* (18).

Por eso el disparador es **la primera cita atendida después de un retiro de aparatos**. El
mismo histórico da los números con que están calibrados los defaults:

| dato medido | valor | qué define |
|---|---|---|
| días entre el retiro y esa cita (Alberto) | mediana **27** (p25 19, p75 34) | `dias_minimos` 10 · `dias_maximos` 180 |
| avisos que habría generado | **~52 al año (~4,3 al mes)** | un solo correo diario alcanza |
| primera cita posterior que fue una urgencia | **15 de 302** | por eso existe `_URGENCIA` |

### ⚠️ NO se reusa `control_dental._FIN_DEFINITIVO`

Parece la misma lista, pero esa incluye `control contencion`, `retenedor fijo` y `retiro
retenedores fijos`, que **acá son la cita de DESTINO**. Si se reusara, el control de las
fotos se leería como un retiro nuevo y el aviso no saldría nunca. `fotos_finales._RETIROS`
es una lista propia (retiro total / digitrack / invisalign / clear correct / alineadores /
total + inicio) y hay una prueba que fija esa diferencia.

`_URGENCIA` (subcadenas `suelto`, `roto`, `perdida`, `perdido`, `desajustado`, `urgencia`,
`dolor`) salta las visitas de reposición **sin consumir el aviso**: el paciente que vuelve
a los 15 días porque se le soltó el retenedor no trae fotos útiles, así que su candidatura
sigue viva para la cita siguiente. Hay prueba de las dos mitades.

### Las dos formas de entrar

1. **Automática** — `barrer()` recorre `getAgendaDay` de **−45 días hábiles a hoy** (solo
   pasado: interesan citas ya atendidas) con el molde exacto de `seguimiento_pc.barrer()`.
   Los −45 días **no son redundancia**: la clínica marca "Atendido" *después* de la visita,
   así que sin re-mirar hacia atrás el barrido no vería nunca el estado final. Eso lo hace
   además idempotente y auto-reparable si Render reinicia.
2. **Manual (`watchlist`)** — "cuando venga tal paciente, recuérdamelo". Se
   inscribe **por nombre** desde el panel (`pacientes.buscar_por_nombre`) y su próxima cita
   atendida dispara el aviso **sin exigir un retiro visto**: su retiro puede ser anterior a
   que el sistema existiera. Al avisar **sale solo de la watchlist** — si se quedara,
   avisaría en cada cita futura. Una cita ANTERIOR a la inscripción no dispara: lo pedido es
   "cuando venga", no "que ya vino".

⚠️ **`pacientes.buscar_por_nombre()` matchea por TOKENS, no por subcadena.** La base guarda
nombres y apellidos separados, pero la agenda muestra al paciente como
*"Pérez Soto 1234A-D Juan"* (apellidos primero, con número de ficha y código de
dispositivo en medio): buscar `"juan pérez"` por subcadena no encontraría nada.

### Envío

`_procesar_fotos_finales()` + `_loop_fotos_finales()` en `server.py`, patrón **VENTANA**
(`hora_envio <= slot < '23:30'`, solo días hábiles) igual que `_loop_control_dental` — con
igualdad exacta de minuto bastaba un reinicio de Render a las 19:46 para perder el día. La
ventana llega hasta las 23:30 y no hasta las 17:00 como las otras justamente porque este
aviso sale **después** de la jornada (19:45 por defecto, decisión del usuario: el caso
todavía está fresco).

`notify.avisar_collage_pendiente()` usa `_email_layout` (regla 6) y manda **un solo correo
agrupado**, nunca uno por paciente. Destinatario: `psq.email_doctor('alberto')` → env
**`EMAIL_ALBERTO`**, con fallback a recepción si no está configurada (nunca falla en
silencio; el panel lo avisa en amarillo). ⚠️ **Un fallo de SMTP NO marca `avisados`**: el
candidato sigue pendiente y se reintenta al día siguiente en vez de perderse.

`backfill(meses=6)` siembra los retiros anteriores al arranque **sin generar un solo
aviso** — la lección de `confirmaciones.py`: sin eso, encender el sistema mandaría de golpe
los controles de medio año.

**Panel:** pestaña "📸 Collages" (patrón remoto, `stats_url`/`stats_token`, regla 7) con
conexión, watchlist con buscador por nombre, pendientes (con "descartar"), configuración
(+ "Ejecutar ahora" y "Sembrar retiros") e historial.

**Endpoints** (`server.py`, bloque `FOTOS POST-TRATAMIENTO / COLLAGE`, **todos con
ADMIN_TOKEN**): `GET/POST /api/fotos-finales/config` · `GET /pendientes` · `POST /run` ·
`POST /backfill` · `GET /historial` · `POST /descartar` · `GET/POST /watchlist` ·
`POST /watchlist/quitar` · `GET /buscar-paciente?q=`.

**Pruebas:** `test_fotos_finales.py` — 38, cero red y cero correo.

**Pendiente para encender:** setear `EMAIL_ALBERTO` en Render; correr el backfill UNA vez
fuera de horario; revisar la lista y recién ahí poner `activo: true` (viene en `false` a
propósito). Fase 2: botón "📸 Recordar collage" en el F2 sobre la cita abierta (⚠️ los
cambios de `content.js` **no viajan por Render**, hay que copiar la extensión a los PC).

---

## Reporte semanal de KPIs por correo (`reporte_semanal.py`)

> Existía desde el 2026-07-30 y **no estaba documentado acá**. Se anota ahora porque es
> el antecesor directo del panel de KPIs y sigue en producción.

Correo de los lunes al Dr. Alberto con 4 áreas — **Comercial** (reservas online, embudo
del sitio, fuga de primeras consultas), **Clínico** (atendidos, no-shows, cancelaciones,
primeras consultas, inicios, altas), **Reputación** (NPS) y **Operación** (seguros,
gastos) — más Reactivación. Lo dispara `_loop_reporte_semanal` en `server.py`; se puede
previsualizar sin enviar con `GET /api/reporte/semanal/preview`.

Cada fuente va en su **propio `try/except`**: `agregar()` NUNCA lanza, y un área que
falla sale como `{'error': True}`. Un reporte con un bloque en error es mejor que un
reporte que no sale.

Desde el 2026-08-21 su bloque Clínico **lee del datamart** (sección siguiente) en vez de
barrer DentiDesk día por día en cada corrida. Si el datamart no tiene el período, cae al
barrido directo de siempre y lo dice en el correo (`Fuente: DentiDesk directo`) — si esa
línea aparece semana tras semana, el loop de cosecha está caído.

---

## Panel de KPIs — datamart de la agenda (2026-08-21)

Los indicadores del proyecto se calculaban siempre **en el momento** contra DentiDesk y no
se guardaba nada, así que no había forma de ver una tendencia ni de comparar contra el año
pasado. El informe de julio midió cosas importantes (pipeline de nuevos cayendo ~11%/año,
conversión plana en 39,2%) y quedaron **congeladas en un .md**. `admin/kpi.py` es el
almacén que faltaba: una copia local de la agenda que se alimenta sola.

**Módulo:** `admin/kpi.py` + **SQLite `clinica.db`** (se llamaba `kpi.db` hasta el
2026-09-10; la ruta la resuelve `admin/basedatos.py` y `KPI_DB_PATH` se sigue
respetando — ver *Base de datos clínica — CONSTRUIDA*. Disco persistente,
**gitignored** — tiene RUT). Es la misma excepción a la regla 2 que `compras.py`: son
~90.000 filas con `GROUP BY` por mes/doctor/motivo, no un documento JSON.
Molde de `compras.py`, incluidos los `CREATE INDEX` **después** de `_migrar()`.

**Tablas:** `citas` (una por `IdAgenda`, con el dato crudo *y* el derivado),
`disponibilidad` (fecha × doctor → minutos libres/ocupados), `ingresos` (fase 2),
`snapshots` (avance del backfill y métricas no reconstruibles).

**Se alimenta con `_loop_kpi_cosecha`** (03:00, patrón de VENTANA): ventana móvil de
**−30 / +45 días hábiles**. Los −30 **no son redundancia**: la clínica marca "Atendido"
*después* de la visita (misma trampa que descubrió `control_dental`), así que sin
re-mirarlos el datamart se queda con estados viejos.

### ⚠️ Tres correcciones a lo que este archivo decía sobre `getAgendaDay`

Verificadas en vivo el 2026-08-21 sondeando la API con datos reales:

1. **`IdStatus` numérico SÍ viene.** Este CLAUDE.md afirmaba que DentiDesk "solo devuelve
   el NOMBRE del estado (nunca el IdStatus)". Es cierto para el **motivo** (`IdReason` no
   viene, y por eso existe `motivos_id_reason_extra`), pero **no para el estado**.
   `kpi.py` normaliza por número, que es exacto. ⚠️ Los otros cuatro módulos siguen
   decidiendo por subcadena del nombre (`_ESTADOS_NO_REAGENDABLES`, `_ESTADOS_INACTIVOS`,
   `_ESTADOS_NO_OCURRIO`, `_ESTADOS_CITA_NO_CUENTA`) — están probados en producción y
   **no se tocaron**; la restricción de no renombrar estados con `cancel`/`reagend`/etc.
   sigue vigente para ellos.
2. **`BookedBy` trae quién agendó**, con el literal `'Agendado via web'` para las reservas
   del sitio → el origen online/mesón sale para toda la historia, sin cruzar con
   `agendamientos.jsonl` (que además solo existe desde julio-2026). Hoy el sitio es el
   **~3%** de las reservas.
3. **`CreateDate` está en el 100% de las citas** → la anticipación con que se agenda es
   medible hacia atrás.

Campos completos: `IdAgenda, IdStatus, Status, Date, time, duration, Reason,
ProfessionalName, ProfessionalSpeciality, PatientDocument, PatientName, PatientEmail,
Phone, Phone2, BookedBy, CreateDate, LocationName`.

### El backfill: 5 años reconstruidos por API

**DentiDesk devuelve la agenda de hace 5 años** (probado en 2021-03-10). El backfill
corrió el 2026-08-21: **61.342 citas, 1.471 días hábiles, 0 errores, 10 minutos**
(`ThreadPool(4)`, pausa entre lotes, reanudable vía `snapshots`). Rango 2021-01-04 →
hoy. **Se corre UNA vez y fuera de horario de atención.**

Esto supera al parquet de `ortodonciarichard-analytics/`: ese es un export de
**atendidos** y no trae estado, así que con él **no existía línea base de inasistencia,
cancelación ni reagenda**. También se verificó que **la clínica no agenda los sábados**,
así que el barrido L-V no pierde nada y ahorra ~29% de las llamadas.

**Validación contra el informe del 2026-07-30** (que se hizo con pandas sobre el parquet):
atenciones por doctor 2023-2025 coinciden **dentro de 0 a 3 citas** sobre ~2.500; pacientes
nuevos 2024 exacto (291); horas/día y días trabajados 2025 exactos; conversión 90 días
38,5% vs 39,2%. Las diferencias en la columna *Total* del informe eran exactamente el
auxiliar de radiología (2023: 565 citas = la diferencia exacta), que el informe sumaba y
acá se separa como `doctor='rx'`.

### ★ Destino de la primera consulta — el KPI que no existía

Pedido explícito del usuario (2026-08-21):

> *"hay pacientes que tienen primera consulta, pero uno no indica el estudio, sino que
> puede indicar controlar u otra cosa, y ese no es un paciente perdido. Pero el que tuvo
> primera consulta y nunca más vino, ese sí es un paciente perdido."*

Ninguna métrica del proyecto medía eso: `analisis_conversion_pc.py` es binaria (convirtió
o no, mezclando al que está en observación con el perdido), y `seguimiento_pc.es_avance()`
hace lo contrario (cuenta **cualquier** control como avance). `destino_primeras_consultas()`
reparte en **cuatro**: `inicio` · `siguio` (volvió sin iniciar — **no es fuga**) ·
`perdido` (cero citas posteriores) · `en_ventana` (demasiado reciente para juzgar,
**excluido del denominador**, si no la fuga baja sola cuando hay consultas nuevas).

⚠️ `perdido` mira **toda** la historia posterior, no los 90 días: "nunca más vino" no tiene
ventana. La ventana solo define `conversion_90d`, que se mantiene para seguir comparable
con la línea base de 39,2%. *Segunda Consulta* queda en `siguio`, no en `inicio` (el script
histórico la contaba como avance) — decisión con prueba que la fija.

#### ⚠️⚠️ El orden de las ramas: daba 100% en cualquier período reciente (2026-09-25)

**Sesgo de supervivencia, y estuvo en producción un mes.** La rama `inicio` se evaluaba
**antes** que la de ventana abierta, así que en un rango reciente:

- el que **ya había iniciado** se clasificaba → entraba al denominador
- el que **todavía no** caía en `en_ventana` → quedaba **fuera**

El denominador se llenaba solo con convertidos: **100% de inicio por construcción**, sin
ningún dato capaz de bajarlo. En producción, últimos 30 días: 24 consultas, 9 iniciadas,
15 en curso → calculaba 9 de 9.

Lo destapó el Dr. Alberto con conocimiento del negocio, no con una prueba: *"un paciente
me acaba de avisar que no iniciará tratamiento, pero en los KPI sale que el 100% de mis
primeras consultas iniciaron"*.

**La ventana se pregunta PRIMERO.** Una tasa de conversión solo significa algo sobre una
cohorte **cerrada**; con la ventana abierta el desenlace no está decidido, ni siquiera el
del que ya inició. Si no hay cohorte cerrada **no se afirma ningún porcentaje** (ni 100 ni
0): el panel muestra "—", explica por qué, e informa aparte `en_ventana_ya_inicio` para no
dar la impresión de que no pasa nada. Los **días hasta iniciar** sí se miden en cuanto
ocurren: eso es un hecho consumado y no depende de que la ventana cierre.

Los históricos casi no se movieron (total 53,3% → 53,0%); el que estaba roto era justo el
período reciente, que es el que uno mira. Hay una prueba con ese escenario exacto.

### «El paciente avisó que no inicia» — el quinto destino (2026-09-25)

Faltaba dónde anotar un desenlace que el doctor **sabe** y el sistema no puede deducir. El
paciente que avisa que no va a tratarse era indistinguible del que simplemente todavía no
ha vuelto, con dos consecuencias: no contaba hasta pasados los 90 días, y
`seguimiento_pc` le seguía escribiendo para invitarlo a retomar una evaluación que ya
descartó.

`seguimiento_pc.descartar(rut, motivo, fecha_pc)` + `deshacer_descarte()` +
`descartados()`. Botones **🚫 Avisó que no inicia** y **🔕 No contactar** en la tarjeta
*«Primeras consultas en curso»* de la pestaña KPIs, que es además la primera vez que esa
lista es accionable desde el panel.

- ⚠️ **`no_inicia` NO se mezcla con `perdido`.** Decidir que no es una venta perdida **con
  motivo**; esfumarse es una fuga que quizá se podía haber evitado. Juntarlos borra justo
  la diferencia que hace accionable el indicador. Entra al denominador (es un desenlace
  decidido) y **cierra la ventana de inmediato**: esperar 90 días para contar algo que ya
  se sabe solo retrasa el dato.
- ⚠️ **Va en un diccionario APARTE de `candidatos`**, no como un estado más de esos: el
  paciente puede avisar antes de que el barrido lo detecte (el toque 1 recién va a los 7
  días), y un estado dentro de `candidatos` obligaría a inventarle una ficha para poder
  marcarlo.
- ⚠️ **El filtro en `pendientes()` mira los descartados, no solo el estado del candidato.**
  El barrido pasa todos los días y puede recrearlo como `pendiente`; con la guarda solo en
  el estado, el paciente terminaba recibiendo el mensaje igual. Hay una prueba.
- ⚠️ **`kpi._descartados_set()` lee el JSON operativo, no la tabla `eventos`**, a pesar de
  la regla 9. Razón: inmediatez. `eventos` se reconstruye una vez al día, y marcar a un
  paciente para que el panel siguiera igual hasta mañana haría parecer que el botón no
  hizo nada. Es un JSON chico, sin red, con import perezoso. Si falla, se loguea y esos
  pacientes vuelven a clasificarse por su agenda — no tumba el panel.
- Los nombres de la lista los resuelve **`server.py` contra `pacientes.lookup`**: la tabla
  `citas` guarda el RUT pero no el nombre, y una lista de RUT pelados no sirve para decidir
  nada. Se hace ahí para no meterle esa dependencia a `kpi.py`.
- Los botones referencian la **posición** en el arreglo, no el RUT interpolado en el
  `onclick` — misma convención que la pestaña Equipo tras el XSS de 2026-07-25.

Endpoint: `POST /api/seguimiento-pc/descartar` `{rut, destino?, motivo?, fecha?, deshacer?}`
(ADMIN_TOKEN). El «no contactar» reusa el `/no-molestar` que ya existía.

### Los CUATRO destinos y qué cuenta como iniciado (2026-09-25, misma tarde)

El criterio del Dr. Alberto, textual: *"cualquier paciente que haya tenido otra sesión, ya
sea instalar un aparato, controlar, ver radiografía, poner barra, etc o que se haya indicado
un control **están OK**. El paciente que le digo venir en 6 meses está **en control
programado**. El que está con una barra palatina está **en tratamiento** y cuenta como
iniciado."*

O sea: **la fuga real es SOLO el que nunca volvió.** Todo lo demás es un desenlace legítimo,
y dentro de lo legítimo hay que distinguir quién ya está en tratamiento.

**`seguimiento_pc.DESTINOS`** — los cuatro que el doctor puede fijar a mano, porque viven en
la evolución (texto libre en DentiDesk, fuera de la API) y el sistema no puede leerlos:

| destino | cómo cuenta |
|---|---|
| `en_tratamiento` | **suma a `inicio`** — es el mismo desenlace, solo que lo afirmó una persona |
| `control_programado` | cajón propio · **no es fuga** |
| `no_requiere` | cajón propio · ni conversión ni fuga |
| `no_inicia` | cajón propio · decisión tomada, distinta de esfumarse |

`marcar_destino(rut, destino, motivo, fecha_pc)` · `quitar_destino(rut)` · `destino_de(rut)`
· `destinos_manuales()`. Los nombres viejos (`descartar`, `deshacer_descarte`,
`esta_descartado`, `descartados`) quedan como envoltorios.

- ⚠️ **`destinos_manuales()` MIGRA `descartados` al vuelo.** Ese era el nombre cuando el único
  destino posible era "no inicia" (unas horas antes, el mismo día). Generalizarlo habría
  dejado afuera a los pacientes ya marcados en producción —y con ellos el trabajo que el
  doctor ya hizo. La migración es de **LECTURA**, no reescribe el archivo: es idempotente y no
  depende de que alguien corra un script. `quitar_destino()` limpia las dos claves.
- ⚠️ **El destino manual MANDA sobre la agenda.** El doctor ve la evolución; el sistema solo
  ve motivos de citas. Si se contradicen, gana el doctor. Hay prueba.
- ⚠️ **`en_tratamiento` también entra en `conversion_90d`.** Si no, la corrección del doctor
  arreglaría el reparto pero dejaría la tasa de conversión igual de mal.
- ⚠️ **La lista del panel incluye a TODOS, no solo a los recientes.** El caso que motivó esto
  es un paciente con control a 6 meses que **a los 90 días se marca PERDIDO**: es justo ahí
  cuando hay que poder corregirlo. Acotada a 300 filas — sobre 5 años son ~1.400 y el panel se
  vuelve ilegible antes de volverse lento. Un paciente ya marcado **sigue en la lista** con su
  marca y un botón «Deshacer»: si desapareciera, una marca equivocada no tendría cómo
  corregirse.

#### Aparatos que ahora cuentan como inicio automáticamente

`kpi._INICIO_APARATOS` — el caso real que lo destapó: primera consulta el 4-ago, separaciones
el 11 y **barra palatina cementada el 20**, y el panel seguía diciendo que no había iniciado
porque esos dos motivos caían en `otro`. Se agregaron separaciones, bandas, barra palatina,
barra lingual, nance, quad helix, disyuntor, placa, las impresiones para bandas, cementar
bracket, retenedor fijo, máscara de Laire y reinicio.

⚠️ **Los AMBIGUOS quedan fuera a propósito** — `aligner / essix` (¿alineador o contención?),
`plano relajacion` (bruxismo, no ortodoncia), `instalar microtornillos` e `impresion p / essix`
suelen ser a mitad de camino o el final. Meterlos contaría **contenciones como conversiones**.
Se resuelven con datos reales desde el panel (Control dental → «Motivos sin clasificar»
escribe `cfg['motivos_extra']` sin deploy, y `reclasificar()` lo aplica a los 5 años). Hay
prueba que fija que no se adivinen.

⚠️ **`cfg['motivos_extra']` se consulta DENTRO de `control_dental`, o sea DESPUÉS de las listas
de `kpi.py`.** Si alguna vez hay que poder corregir uno de estos desde el panel, hay que mover
esa consulta al principio de `categoria_motivo()`.

#### «Control programado» con mes: ¿volvió de verdad? (2026-09-25)

Hasta acá, «control programado» era un cajón sin fondo: se marcaba "vuelve en 6 meses" y
nada comprobaba después si el paciente volvió. El que no volvía quedaba contado como
desenlace OK para siempre — la fuga que el panel existe para mostrar, solo que escondida.

**¿Se puede sacar el mes solo, del historial?** No de forma confiable, y por eso se pide:
- La indicación ("control en 6 meses") vive en la **evolución**, texto libre de DentiDesk que
  la API no expone. Solo se alcanza raspando la ficha (runbook `revision-evoluciones`).
- Una **hora ya agendada** sí se ve, pero la cosecha diaria mira ~45 días hábiles hacia
  adelante: una hora a 6 meses todavía no está en el datamart.

Así que al marcar «📅 Control programado» el panel **pregunta el mes** (sugiere consulta +
6 meses; vacío = no lo sabe, la marca se guarda igual). `seguimiento_pc.marcar_destino(...,
mes_control=)` lo guarda (solo para ese destino) y `fijar_mes_control()` lo cambia después
conservando la nota. `kpi.controles_programados()` lo compara contra la agenda **al vuelo**:

| estado | cuándo |
|---|---|
| `cumplido` | tuvo una cita que OCURRIÓ desde 15 días antes del mes indicado (`CONTROL_TOLERANCIA_ANTES_DIAS`) |
| `agendado` | no ha venido, pero tiene hora futura vigente |
| `esperando` | su mes no ha terminado |
| ★ `pendiente` | el mes terminó, no vino y no tiene hora → a quien hay que llamar |
| `sin_mes` | se marcó sin mes: no hay contra qué comparar |

- ⚠️ **Se calcula, no se guarda.** El paciente que llega tarde pasa solo de pendiente a
  cumplido; nadie tiene que acordarse de desmarcarlo.
- ⚠️ **"El mes terminó" = hoy ya es el mes siguiente.** Al que se le pidió marzo no se le
  llama pendiente el 10 de marzo.
- ⚠️ **La propia primera consulta nunca cuenta como el control** (importa si se marca
  retroactivamente con un mes que coincide con el de la consulta), y una cita cancelada en
  su mes tampoco.
- El reparto de destinos **no cambia**: el pendiente sigue contando en `control_programado`.
  Lo accionable es la tarjeta **📅 Controles programados** de la pestaña KPIs (pendientes
  primero, el más atrasado arriba), que no depende del rango de fechas elegido.

Endpoints: `POST /api/seguimiento-pc/descartar` acepta `mes_control` (un mes mal escrito se
**rechaza con 400**, no se ignora: guardarlo vacío dejaría al doctor creyendo que se va a
revisar) · `POST /api/seguimiento-pc/mes-control` `{rut, mes}` · la respuesta de
`GET /api/kpi/primeras-consultas` trae `controles`.

#### ⚠️ La línea base de 39,2% dejó de ser comparable

Reclasificados los 5 años: **37 primeras consultas pasaron de `siguio` a `inicio`** (749 → 786)
y la conversión a 90 días subió de **38,7% a 41,7%**. El `perdido` no se movió (27,1%) —
correcto: esos pacientes no tienen ninguna cita posterior, así que reclasificar motivos no
los toca.

**El número subió porque mejoró la definición, no la clínica.** El 39,2% de
`analisis_conversion_pc.py` se midió sin contar estos aparatos. El panel lo dice al pie en vez
de seguir mostrando una comparación que ya no significa lo mismo.

### ⚠️⚠️ El cambio de etiquetado de 2023 (mirar `tasa_no_ocurrio`, NO `tasa_inasistencia`)

El backfill dejó ver algo que ningún análisis previo podía: en el **primer semestre de
2023 la clínica cambió cómo etiqueta una cita que no se cumple**.

| semestre | no llega | reagendada | cancelada | suma | % del total |
|---|---|---|---|---|---|
| 2022-S1 | 141 | 538 | 442 | 1.121 | 21,0% |
| 2023-S1 | **14** | **1.050** | **94** | 1.158 | 20,1% |

La inasistencia "cayó" de 2,9% a 0,2% y las cancelaciones se desplomaron, pero **la suma
se quedó clavada en ~21% durante los cinco años**: ahora casi todo se marca *Re-agendado*.
Leer esa caída como una mejora sería un error grave, y muy fácil de cometer, porque
coincide con la época en que se encendieron los recordatorios de WhatsApp. Por eso el
indicador principal es **`tasa_no_ocurrio`** (no llega + cancela + reagenda), que es
robusto al cambio de criterio y el único comparable a través de 2023. Hay una prueba que
fija esa propiedad.

### Otras decisiones que no se negocian

- **La ocupación pasada NO se expresa en porcentaje.** Para un día que ya pasó no existe
  el denominador (`getAvailableHours` solo responde por días futuros) y la jornada del
  config no es la real (Octavio trabaja ~140 días/año, no 250). Se informan **horas de
  sillón por día trabajado**, que se comparan entre doctores y contra el propio historial.
  El % real solo existe hacia adelante, desde la tabla `disponibilidad` que captura el
  barrido diario — **lo que no se guarde hoy no se reconstruye mañana**.
- **La tasa de confirmación no se puede medir hacia atrás.** DentiDesk guarda UN campo de
  estado: al marcar "Atendido" se pisa el "Confirmado por WhatsApp" anterior. Lo medible es
  `tasa_confirmacion_vigente()`, sobre las citas que aún no ocurren.
- **`reclasificar()` es la salida de emergencia.** La base guarda el dato CRUDO además del
  derivado, así que cuando un mapa quede corto se corrige la constante y se reclasifica
  **sin volver a barrer 5 años**. Ya se usó: el backfill destapó los IdStatus 27085/27086
  ("Primera Consulta Ingresada" / "Ficha Primera Consulta") que no estaban en la doc.
- **El 17,6% de las citas no trae motivo** desde DentiDesk (10.771 de 61.342; coincide con
  el ~17% del parquet). Toda métrica que dependa del motivo es un **piso**. El panel lo
  declara en su tarjeta "Cómo leer estos números", junto con el resto de los límites.

### Archivos y endpoints

```
admin/kpi.py        ← esquema, cosecha, backfill, clasificación, consultas (cero red)
admin/test_kpi.py   ← 49 pruebas, SQLite temporal, cero red
admin/panel.html    ← pestaña "📊 KPIs" (patrón remoto, stats_url/stats_token)
```
Endpoints (`server.py`, bloque "PANEL DE KPIs", **todos con ADMIN_TOKEN**):
`GET /api/kpi/resumen|serie|primeras-consultas|ocupacion|fugas|cartera|calidad`,
`POST /api/kpi/cosechar|backfill|reclasificar`. Solo `/primeras-consultas` devuelve RUT
(la lista de perdidos, para poder contactarlos).

En el panel se agregaron `_kpiTile` (con comparación interanual), `_kpiSerie` (barras por
mes) y `_kpiHeatmap` (día × hora) — **sin librería de gráficos**, como el resto del panel.
De paso se cerró un hueco: `_barras()` interpolaba su `label` **sin `_esc()`**, y ahora se
le pasan nombres de motivo que vienen de DentiDesk.

**Pendiente:** fase 2, ingresos desde las boletas DTE (el vigilante de `content.js` ya las
lee para Seguros; falta empujarlas a `POST /api/kpi/ingresos` para tener margen e ingreso
por hora de sillón). Correr el backfill en producción una vez desplegado.

---

## Perfil de pacientes — quién llega, quién inicia, de dónde y por quién (2026-10-02)

Pedido del Dr. Alberto: conocer el perfil de los pacientes para saber **cómo llegar mejor
a ellos**, con datos propios y públicos, y que el sistema **mejore con el tiempo**. Pestaña
**«👥 Perfil de pacientes»** del panel (patrón remoto, `stats_url`/`stats_token`).

### De dónde salen los datos

| Fuente | Qué aporta | Módulo |
|---|---|---|
| Agenda de 5 años (`citas`) | el **destino** de cada primera consulta (inicia / no volvió / en ventana) | `kpi.destino_primeras_consultas(incluir_todas=True)` — **una sola** definición de destino |
| Ficha de primera consulta (Google Form) | «¿Quién le recomendó?», dentista habitual, familiar tratado, hobbies, colegio, profesión, motivación | `fichas.py` → `fichas_perfil.json` |
| Índice de pacientes | edad, sexo, previsión, comuna, dirección, teléfono/correo (familias) | `pacientes.py` |
| **Censo 2024 (INE)** + límites de OpenStreetMap | población total y de 5–19 años, escolaridad y % con educación superior **por comuna**; polígonos | `admin/datos_publicos/comunas_rm.json` (versionado, con sus fuentes) |
| Direcciones → coordenadas | mapa de calor | `geocodificar.py` (Nominatim) |

El formulario **ya traía** todas esas preguntas (57 columnas) y `fichas.py` solo leía las de
contacto. Ahora también lee las de perfil, por **substring del título** (como el seguro),
y las guarda **reemplazando** `fichas_perfil.json` en cada sincronización (el Sheet manda).
⚠️ Lo clínico del formulario (antecedentes, apnea) **sigue sin leerse**.

⚠️ **Depende de `FICHA_SHEET_ID`** (ya seteada en Render). Sin ella el perfil funciona con
la agenda, la base y la geografía, pero **canal, recomendadores e intereses quedan vacíos**.
Las preguntas de perfil se leen recién desde el deploy del 2026-10-02: hasta la primera
sincronización posterior (cada 12 h, o «Sincronizar ahora» en Estadísticas),
`fichas_perfil.json` no existe.

### «¿Quién le recomendó?» — `referidos.py`

Medido el 2026-10-02: 663 respuestas, **450 textos distintos**. Se clasifican en canales
(`dentista`, `doctor_clinica`, `medico`, `paciente`, `ya_paciente`, `familia`, `amigo`,
`internet`, `propio`, `colegio`, `persona`, `sin_dato`, `otro`). Con los datos reales, el
**81 % se clasifica solo**; el resto queda «por confirmar» en el panel.

- **El directorio de dentistas no se mantiene a mano**: un nombre que aparece como
  «dentista habitual» en 2+ fichas, o escrito con «Dr./Dra.», es dentista. ⚠️ Una **frase**
  repetida («no tengo», «mamá fue paciente…») no lo es: se filtran las que calzan con
  palabras clave y las de más de 4 palabras.
- **Alias automáticos solo si son inequívocos** («Dra. Ulloa», «Tere Ulloa» → «María Teresa
  Ulloa»: cada palabra es el comienzo de una del nombre completo y un apellido de 4+ letras
  calza entero). Errores de tipeo: ≥ 0,9 de similitud con **un solo** dentista. Un nombre de
  más de 3 palabras nunca es destino de un alias (son dos personas escritas juntas).
- ⚠️ **No se adivina a una persona** (regla de `carpetas.py`): dos pacientes candidatos, o un
  nombre de pila suelto, quedan `por_confirmar`. Nadie se recomienda a sí mismo.
- ⚠️ **Las palabras clave van ANTES que el directorio** salvo que el texto traiga «Dr./Dra.»
  delante de un nombre. Los doctores de la clínica van antes que todo («conozco a Rodrigo
  Oyonarte»); «Del Real» a secas es la clínica, sin elegir doctor.
- **Aprende**: lo que se confirma en el panel se guarda **por texto normalizado** en
  `referidos_config.json` y se aplica para siempre, también a fichas futuras; un dentista
  confirmado entra al directorio. Todo se reclasifica en cada proyección nocturna.

### Geografía — `geocodificar.py`

- **Nominatim (OpenStreetMap)**, aprobado por el usuario el 2026-10-02 y declarado en
  `privacidad.html`. Se envía **solo calle + número + comuna** (`limpiar_direccion` saca el
  depto y el punto de miles). Nunca nombre ni RUT, y la dirección **no se loguea** (tampoco
  en el error de red). 1 consulta/segundo con User-Agent identificado (política de Nominatim).
- `geocache.json` va **por dirección normalizada, sin RUT**: cada dirección se consulta una
  vez en la vida; las no encontradas se reintentan a los 90 días.
- ⚠️ **Un punto se valida antes de creerlo**: si no cae (point-in-polygon) en la comuna que el
  paciente declaró, se descarta y el paciente va al centro de su comuna con
  `precision='comuna'`. Excepción: quien escribe «Santiago» casi siempre quiere decir la
  ciudad, así que ahí manda la comuna donde cae el punto; sin punto, no se ubica.
- `_loop_geocodificar` (01:00–03:00, ≤ 800 por noche ≈ 15 min) deja las coordenadas listas
  para la proyección de las 03:20. La primera carga (~4.000 direcciones) toma unas 5 noches;
  el botón «📍 Ubicar direcciones nuevas» del panel adelanta lotes de 300.
- La clínica: `CLINICA = (-33.3859, -70.5308)` (Paul Harris 10.349, geocodificada).

### Base de datos (regla 9)

Dos tablas tipadas nuevas en `clinica.db`, proyectadas por `clinico.proyectar_todo()` desde
los JSON (en su propio `try`: un fallo no tumba la proyección clínica): `fichas_perfil`
(respuestas ya clasificadas) y `ubicaciones` (comuna, lat/lon, precisión, distancia). Están
en `TABLAS_PROYECTADAS` → se reconstruyen enteras cada noche. `perfil.guardar_snapshot()`
deja una foto mensual en `snapshots` (clave `perfil`) para ver tendencias. Los JSON nuevos
están en `.gitignore` y `backup.py` los respalda solos (`*.json`).

### El análisis — `perfil.py` (cero red)

Una fila por primera consulta con todo lo que se sabe del paciente. De ahí: **quién llega**
(edad a la fecha de la consulta, sexo, distancia, comuna, previsión, canal, si un familiar ya
era paciente), **cómo cambia por año**, **quién inicia** (con IC 95 % de Wilson),
**recomendadores**, **dentistas habituales**, **intereses**, **cuánto se quedan** y
**comunas con potencial**.

- ⚠️ **Tasas solo sobre cohortes cerradas** (`en_ventana` fuera, mismo criterio que el arreglo
  del sesgo de supervivencia) y **nunca con menos de 5 casos**.
- ⚠️ **«Hallazgos» solo cuando el IC 95 % no se solapa** con el del resto y hay ≥ 15 casos por
  lado. Primer hallazgo con datos reales: **los de 12–17 años inician más** (65 % vs 50 %).
- **«Familiar ya era paciente»** sale de la base, no de la ficha: pacientes que comparten
  teléfono o correo (los hermanos suelen tener el del apoderado), unidos por componentes.
- **Comunas con potencial**: penetración = pacientes activos (cita en 36 meses) por 10.000
  hab.; un modelo log-lineal con distancia y % de educación superior (comunas a ≤ 30 km) da
  la esperada. ⚠️ Es para **ordenar dónde mirar**, no para pronosticar. Una comuna solo se
  marca si está bajo el 60 % de lo esperado, a ≤ 15 km, con ≥ 10.000 jóvenes de 5–19 y **le
  faltan al menos 10 pacientes** (un 0 % donde se esperaban 2 es ruido).
- **El mapa**: celdas de ~100 m con conteo, **sin RUT**, solo direcciones geocodificadas a
  nivel de calle (las de precisión «comuna» se apilarían en el centro y dibujarían un barrio
  falso). Capa alternativa: coroplético de penetración por comuna (borde dorado = potencial).
  Leaflet + leaflet.heat se cargan desde cdnjs recién al abrir la pestaña.

### ⚠️ Intereses: SOLO lo que el paciente contó

El usuario preguntó por buscar intereses en LinkedIn/Facebook. **Se descartó**: cruzar la
ficha con redes sería tratar datos de salud para marketing sin consentimiento (Ley 21.719) y
violaría los términos de esas plataformas — justo lo que se leería como «la clínica nos
espía». Los intereses salen de **nuestra ficha** (hobbies, colegio, profesión, motivación),
que el paciente llenó para nosotros, y se muestran **agregados**. Lo que las plataformas sí
entregan agregado y con consentimiento (Insights de Instagram/Facebook, Google Analytics)
queda como fase 2: una tarjeta para cargar esas cifras a mano por mes.

### Endpoints (todos `ADMIN_TOKEN`, regla 4)

`GET /api/perfil/resumen?dim=&desde=&hasta=` · `GET /api/perfil/mapa?universo=&destino=&banda_edad=`
· `GET /api/perfil/comunas.geojson` · `GET /api/perfil/referidos/por-confirmar` ·
`POST /api/perfil/referidos/confirmar` `{texto, canal, nombre?}` | `{olvidar, texto}` |
`{alias_origen, alias_destino}` (reproyecta al tiro) · `POST /api/perfil/geocodificar/run`
`{maximo}` (hilo aparte) · `GET /api/perfil/estado`.

### Precisión de la ubicación: «número» vs «solo calle» (2026-10-06)

Cuando OpenStreetMap no conoce el número de la casa, Nominatim devuelve **un mismo punto
para toda la calle** («Quebrada Honda 1200» y «2500» caen en la misma esquina): todos los
pacientes de esa calle se apilaban en un punto. Ahora cada registro de `geocache.json` lleva
`precision` = `numero` | `calle` (pide `addressdetails` y mira `house_number`) y `v`
(`VERSION_CACHE = 2`); los registros sin versión se vuelven a consultar. **El mapa de calor
usa solo `numero`**; la casilla «Incluir aproximadas» suma `calle`. Medido sobre 57
direcciones reales: 35 % con número, 46 % solo calle, 19 % no encontradas. Google daría más
precisión, pero exige tarjeta, borrar coordenadas cada 30 días y mostrarlas solo sobre un mapa
de Google: el usuario decidió seguir con OpenStreetMap.

### Estado de cada paciente — `kpi.estado_pacientes()` (2026-10-06)

Una sola definición por RUT, sobre la tabla `citas` (5 años, todos los pacientes):
`en_tratamiento` · `terminado` · `abandono` · `pc_perdida` · `pc_en_curso` · `otro` (ver el
docstring). El doctor del paciente es el de su última cita de tratamiento.
- ⚠️ **«Control Pasivo» es contención (fin), no tratamiento.** Sin esto, 798 pacientes en
  contención salían como «abandono» por no venir en 6 meses. Mismo criterio que
  `paciente_estado.py`. Va en `kpi._FIN_POR_MOTIVO` junto a «retenedor fijo» (que el embudo
  comercial cuenta como inicio, pero para el estado es el fin del tratamiento).
- ⚠️ **«Control plano relajación» no es ortodoncia** (bruxismo): `kpi._NO_ORTODONCIA`.
- ⚠️ «Control Removible» cuenta como tratamiento activo — **sin confirmar** con el Dr.;
  si en la clínica suele ser contención, se mueve a `_FIN_POR_MOTIVO`.
- `control` cuenta como prueba de tratamiento porque la base parte en 2021: quien inició
  antes solo aparece con sus controles.

**Filtros de la pestaña:** selector global de **doctor** (todo: primeras consultas por el
doctor de la consulta; cartera, mapa y comunas por el doctor del paciente) y **situación del
paciente** en mapa y comunas (con «Perdidos» = abandono + no volvió). Tarjeta **«Cartera
actual»**: pacientes por estado, con edad y comunas. `perfil.pacientes_filtrados()`,
`perfil.cartera()`. El ranking de recomendadores se calcula con TODAS las consultas aunque se
filtre por doctor (para poder decir a qué otros doctores deriva cada uno).

### Direcciones: el «Listado de pacientes» de DentiDesk, cada día, desde la extensión F2

La base de producción se sembró con el Excel de junio y no se había vuelto a cargar: los
pacientes nuevos no tenían dirección. Ahora la **extensión F2** (`tickListadoPacientes`, al
final de `content.js`) lee una vez al día el reporte **Reportes → «Listado de pacientes»**
con la sesión del navegador — un `POST` a `reportes_resultados.php` con solo
`reporte_2=listado_pacientes` trae `#tabla_pacientes` con ~4.800 pacientes en 1,5 s, mismas
columnas que el Excel (verificado 2026-10-06) — y lo manda a `POST /api/pacientes/listado`.
- El backend reusa el núcleo del import del Excel (`pacientes._importar_filas`, extraído de
  `importar_export_excel`): actualiza lo que viene con valor, **nunca borra con un vacío**,
  descarta el RUT-basurero. Devuelve `direcciones_cambiadas` (se ubican esa noche).
- **Una vez al día en toda la clínica:** antes de leer, la extensión pregunta
  `GET /api/pacientes/listado` → `hoy_ya`. Menos de 100 filas = lectura fallida → 400.
  Con varias pestañas abiertas, una sola lee (marca `ddListadoEnCurso` de 2 min).
- ⚠️ **Primer intento a los 30 s, no a los 3 min.** DentiDesk recarga la página con cada
  clic, y con ella el content script y su temporizador: con 3 minutos el plazo no se cumplía
  mientras alguien usara DentiDesk. Primera corrida real (2026-10-06): 4.740 filas, 67
  pacientes nuevos, 246 direcciones nuevas o cambiadas, 288 filas de RUT-basurero descartadas.
- ⚠️ **«Las Condes» / «Las Condes» es el valor POR DEFECTO de DentiDesk, no una dirección.**
  Medido 2026-10-06: de 4.450 pacientes con algo en «Dirección», **2.680** tienen
  exactamente «Las Condes» en dirección y comuna (la comuna de la clínica). Solo 1.770 tienen
  una dirección real (1.728 con número, ~1.410 lugares distintos). Tomarlo como dato inflaba
  a Las Condes en la penetración por comuna (1.664 «pacientes activos») y, por ser «un valor»,
  el import pisaba la dirección real de la ficha. `pacientes.direccion_es_relleno()` lo
  detecta (dirección == comuna): el import no lo escribe, `merge_fichas` lo trata como vacío
  (la ficha lo reemplaza) y `geocodificar.ubicacion()` devuelve None (comuna desconocida).
  Entre las direcciones reales, la distribución es Las Condes 39 % · Lo Barnechea 26 % ·
  Vitacura 15 %.
- **La previsión NO está en DentiDesk**: el reporte la trae vacía en 4.822 de 4.828 pacientes
  (la clínica no la registra). Por eso se sacó de la pestaña; el seguro complementario de la
  ficha es el mejor indicio disponible.
- ⚠️ **No se hace desde el runbook de evoluciones** (era el plan): la página de DentiDesk no
  puede mandarle datos al backend (CORS no admite `app.dentidesk.cl`, y abrirlo pondría el
  ADMIN_TOKEN en el contexto de una página ajena), y la salida de `javascript_tool` corta a
  ~1.500 caracteres. La extensión ya tiene el patrón (`ASISTENTE_API` desde background.js).
- La dirección también vive en la ficha (`ficha.php?id_paciente=` → `#direccion`,
  `#comuna` select), por si algún día hace falta paciente por paciente.
- Además, la noche agrega las direcciones que recepción escribió en formularios de seguro
  (`pacientes.direcciones_desde_seguros()`, solo si a la base le falta).
- 🐛 De paso: el envío diario de **ingresos** (`tickIngresosKpi`) leía `window.DD_CONFIG`,
  que no existe (es `DDASIS_CONFIG`): en un PC sin nada escrito en el panel ⚙ no mandaba
  nunca. Ahora usa `DEFAULT_API`/`DEFAULT_TOKEN` como el resto de la extensión.

### Pruebas

`test_perfil.py` — 53, cero red (Nominatim interceptado). 🔒 **Todos los nombres son
inventados** (repo público): copian la forma de las respuestas reales.

### Pendiente

1. ~~Setear `FICHA_SHEET_ID` en Render~~ — ya estaba. ~~Desplegar~~ — hecho 2026-10-02.
2. Dejar correr las primeras noches de geocodificación (o apretar el botón).
3. Revisar la cola «por confirmar» (~120 textos al partir) y unir alias de dentistas que el
   sistema no unió solo.
4. Fase 2: cifras de Instagram/Google Analytics cargadas a mano, y comparar «quién nos
   sigue» con «quién se atiende».

---

## Buscador de casos tratados (`admin/casos.py`, 2026-12-10)

Pedido del Dr. Alberto: buscar pacientes por doctor, aparato (p. ej. distalizador tipo
Carriere), edad al inicio, fase, y ver cuánto duraron sus tratamientos. Es la fase 1 de un
plan de 4 (2: guardar las evoluciones completas desde el F2; 3: mostrar casos parecidos a un
paciente, solo con su autorización; 4: "pacientes como este" automático y explicable).

**De dónde sale:** SOLO de `citas` (5 años de agenda) + `pacientes` de `clinica.db`. Cero
red. `armar_episodios()` recorre las citas **que ocurrieron** de cada paciente con los tres
ortodoncistas (Vial y Rx no cuentan) y arma "episodios": se abre con una **instalación**
(si hubo impresión/separaciones ≤60 días antes, el inicio es esa fecha), se cierra con un
**retiro total** o la primera cita de **contención** (`terminado`), con un **retiro de fase**
si no hay brackets ni alineadores (`fase_terminada`), o tras **9 meses sin citas**
(`sin_cierre`, fin = última cita). Lo abierto es `en_curso`.

⚠️ **Tiene su propio diccionario de motivos, NO reusa las listas de kpi/control_dental**:
esas contestan "¿inició?" o "¿mando el correo?". Ej.: `retenedor fijo` es INICIO para el
embudo comercial y acá es el FIN (contención). Familias de aparato en `casos.FAMILIAS`
(brackets, alineadores, distalizador, expansor, clase II funcional, clase III, barra/Nance,
placa, 2x4, microtornillos, reinicio). Refinamientos, cadenetas y arcos son control y
**nunca abren** un episodio; un microtornillo solo suma su familia al episodio abierto; una
placa dentro del año siguiente a un cierre es contención.

**Fase (`_fase`) es una REGLA, no un dato:** sin brackets ni alineadores = `fase_1`
(interceptivo); integral después de un interceptivo = `fase_2`; integral sin previo =
`unica`; integral después de otro integral = `retratamiento`. ⏳ Falta que el Dr. confirme
si así reconoce él una segunda fase.

**Estadística honesta:** la duración (mediana, p25-p75, promedio, controles y urgencias)
usa solo episodios **terminados** con inicio conocido. `inicio_confiable=0` marca al que ya
venía en tratamiento cuando parte la base (controles en los 120 días previos al primer
"inicio", o inicio antes de feb-2021). Nada con menos de `MIN_CASOS` (5).
**La edad es a la fecha del inicio** (con `pacientes.fecha_nacimiento`), no la de hoy.

**Base (regla 9):** tablas `episodios` y `episodio_aparatos` en `clinica.db`, que
`casos.proyectar()` borra y rehace. Corre al final de `clinico.proyectar_todo()` (nocturna,
en su propio try) y al consultar si la última pasó hace >6 h. Medido: 0,6 s.

**Endpoints** (ADMIN_TOKEN, devuelven RUT y nombre): `GET /api/casos/buscar` (filtros
`doctor, familias=a,b, tipo, fase, estado, sexo, edad_min, edad_max, desde, hasta,
solo_confiables, solo_terminados, offset`), `GET /api/casos/paciente?rut=` (cada cita con
cómo la leyó el sistema + sus episodios), `GET /api/casos/motivos-sin-clasificar`.
**Panel:** pestaña "🔎 Casos tratados" (id `tratados` — `casos` ya era la de las fotos del
sitio). Pruebas: `test_casos.py` (20).

**Límites:** el ~17 % de las citas no trae motivo (un aparato instalado ahí no se ve); el
inicio de los que empezaron antes de 2021 no se conoce; sin evoluciones (fase 2).

### Estudios de ortodoncia de DentiDesk (`admin/estudios.py`, 2026-12-10)

La ficha **Examen odontológico → Ortodoncia** (5 pestañas: examen clínico, estudio
radiográfico con 21 medidas cefalométricas T1/T2, análisis de modelos, problemas, resumen y
plan) se lee con dos consultas internas de DentiDesk, verificadas en vivo (~80 ms c/u):
`ajax/ajaxFichaEspecial.php?accion=get_historial_ortodoncia&id_ficha_medica=F` →
`[{id_ortodoncia, fecha_creacion_ortodoncia}]` y `accion=get_ortodoncia&id_ortodoncia=O&
id_ficha_medica=F` → 165 campos en MAYÚSCULAS. Un paciente puede tener varios estudios.
⚠️ **`id_ficha_medica` NO es el id de paciente**: solo aparece en `ficha.php` (~940 KB,
medio segundo; `0` = paciente sin ficha médica). El backend lo recuerda.

**Quién lee:** la extensión F2 (`tickEstudiosOrto` en `content.js`), con la sesión del
navegador — el login tiene captcha. Pide a `GET /api/estudios/pendientes` (nunca revisados
primero, por su cita de estudio/inicio más reciente; después los que tuvieron una cita de
estudio o inicio desde la última revisión, o hace >180 días) y manda lotes de 20 a
`POST /api/estudios/lote`. Hasta 200 pacientes por día y navegador. La lista de estudios
de cada paciente llega COMPLETA (lo que ya no está en DentiDesk se borra), así que un
paciente que falló a medias NO se manda. Solo lee: nunca escribe en DentiDesk.

**Dónde vive:** tablas `estudios_orto` (crudo + columnas interpretadas) y
`estudios_pacientes` en `clinica.db`, **fuera de `TABLAS_PROYECTADAS`** (no se reconstruyen
sin volver a leer DentiDesk). Excepción a la regla 2 a propósito: decenas de MB en un JSON
que se parsea entero en cada guardado no caben en los 512 MB de Render.

**Interpretación (decisiones del Dr. Alberto):** una clase de Angle con dos valores,
`"I --- II 1/2"`, es **OC --- RC**; para clasificar manda la **RC**. En muchos estudios las
listas (tipo esqueletal, biotipo, clases) quedan sin elegir y **manda el texto** del
diagnóstico: entonces se extraen de ahí ("Clase II esqueletal", "dólicofacial", "Clase
molar: I") y cada dato guarda su origen (`lista` | `texto`). Códigos de DentiDesk:
esqueletal 1=I, 2=II mandíbula, 3=II maxilar, 4=III mandíbula, 5=III maxilar; biotipo
1=meso, 2=braqui, 3=dólico; 0 = sin elegir.

**En el buscador:** a cada tratamiento se le une el último estudio hecho antes del inicio
(o hasta 60 días después; no más de 3 años antes). Filtros nuevos: tipo esqueletal,
biotipo, clase molar/canina por lado (ambos o alguno), "solo con estudio" y palabras en
diagnóstico/plan/aparatos. La línea de tiempo muestra cada estudio. Un lote nuevo invalida
la proyección de casos, así la siguiente búsqueda ya lo incluye. `GET /api/estudios/estado`
da el avance. Pruebas: `test_estudios.py` (16). ⚠️ Dato clínico: nunca al log ni al repo.

---

## Tele de la sala de espera (`admin/sala_espera.py`, 2026-12-11)

La tele de la sala de espera muestra videos arriba (humor sin sonido, con un educativo de
la AAO cada N) y una franja abajo con mensajes rotativos, la hora y 2 QR (reseña Google y
agendar online). Pestaña **📺 Sala de espera** del panel.

**Dos mitades, a propósito en lugares distintos:**
- **Videos: NO pasan por Render.** Viven en Google Drive de `recepcion@` (carpeta `Sala de
  espera` en Mi unidad, subcarpetas `Humor` y `Educativos`). El mini PC de la tele los
  copia cada 15 min con rclone (solo lectura) y los reproduce desde su disco. Por qué:
  Render cobra por GB y gastaría ancho de banda todo el día; leer de Drive directo falla
  con archivos grandes; y sin internet la tele sigue andando. Los videos AAO son material
  licenciado a socios: **nunca a este repo (es público)**.
- **Mensajes, ajustes y videos pausados: acá**, en `sala_espera.json` (jsonstore, disco
  persistente, gitignored; `backup.py` lo toma solo por el patrón `*.json`).

**Rutas:** `/api/sala/admin`, `/mensaje`, `/mensaje/borrar`, `/mensaje/mover`, `/config`,
`/video/pausar` con ADMIN_TOKEN. **`/api/sala/pantalla` y `/api/sala/latido` son públicas**
(declaradas en `test_seguridad.PUBLICAS`): la primera devuelve solo lo que se ve en una
tele pública; la segunda guarda nombres de archivo saneados (solo `Humor/` o
`Educativos/`, extensión de video, sin `..`, con tope). Así el mini PC no carga secretos.

**Sin adaptador en `clinico.ADAPTADORES`** (regla 9): no toca pacientes, no hay nada que cruzar.

**Mensajes:** con `desde`/`hasta` opcionales (inclusive, hora Chile) y encendido/apagado.
Los 5 iniciales se siembran **y se guardan** la primera vez (si solo se devolvieran, cada
lectura inventaba ids nuevos y no se podían borrar: lo pilló `test_sala_espera`).

**Vimeo (videos AAO):** `vimeo` en el JSON, rutas `/api/sala/vimeo` y `/vimeo/borrar`.
`leer_vimeo()` acepta vimeo.com/ID, /ID/HASH (no listado), player.vimeo.com/video/ID?h=,
canales y showcase (en `/showcase/1/video/2` el video es el 2). La tele informa los que
no pudo mostrar en el latido (`vimeo_fallidos`) y el panel los marca.

**Dónde corre la tele (2026-12-11):** ESTUDIO3D sirve la pantalla a la red local
(`http://192.168.86.34:8797`, `D:\SalaEspera`, copia los videos desde `G:\Mi unidad\Sala de
espera`). La opción del mini PC sigue disponible.

**El programa de la tele:** código en `Claude Code Playground/sala-espera-tv/` (fuera de este repo;
leer su `LEEME.md`). `servidor_tv.py` (solo biblioteca estándar, Python embebido) sirve
la pantalla en `127.0.0.1:8797`, guarda la última copia de `/pantalla` y manda el latido
cada 5 min; Edge en modo kiosco la muestra.

## WhatsApp MCP — Configuración

El MCP de WhatsApp está **instalado y funcionando**. Permite a Claude leer y enviar mensajes de WhatsApp.

### Archivos relevantes
```
C:\Users\ESTUDIO3D\Claude Code Playground\whatsapp-mcp-vgp\   ← repositorio (fork verygoodplugins)
  whatsapp-bridge\        ← bridge Go (whatsmeow)
    whatsapp-bridge.exe   ← ejecutable compilado
    store\
      whatsapp.db         ← sesión autenticada (QR ya escaneado)
      messages.db         ← historial de mensajes
      .bridge-token       ← token de auth para la API HTTP
  whatsapp-mcp-server\    ← servidor MCP Python (FastMCP)
    main.py
C:\Users\ESTUDIO3D\Claude Code Playground\Iniciar WhatsApp Bridge.bat  ← atajar para iniciar bridge
C:\Users\ESTUDIO3D\.claude\settings.json   ← config global MCP
C:\Users\ESTUDIO3D\Claude Code Playground\.mcp.json  ← config MCP nivel proyecto
```

### Cómo usar
1. **Iniciar el bridge**: ejecutar `Iniciar WhatsApp Bridge.bat` (dejar ventana abierta)
2. **Abrir sesión Code** en `Claude Code Playground`
3. Claude ya tiene acceso a las herramientas de WhatsApp automáticamente

### Herramientas disponibles
`list_chats`, `list_messages`, `search_contacts`, `get_contact`, `send_message`, `send_file`, `send_audio_message`, `get_last_interaction`, `get_message_context`

### Notas
- El bridge corre en `http://localhost:8080/api` y requiere token de autenticación
- Solo funciona en sesiones **Code** (no en Cowork ni Chat — esos corren en la nube)
- Si el bridge no está corriendo, los tools de WhatsApp darán error al ejecutarse (pero igual aparecen disponibles)
